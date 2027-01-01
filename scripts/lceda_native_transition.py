"""Search one native pair's through-via launches and bind a line-only request."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from itertools import product

from shapely import LineString, Point

from route_agent.integrations.lceda.repair import _check_width, _default, _spacing
from route_agent.integrations.lceda.transition import editor_lines, editor_translation, measure_transition, transition_candidates

from . import lceda_board_sweep_geometry as geometry
from . import lceda_native_returns as returns
from . import lceda_return as peec
from .lceda_coupon_sim import require
from .lceda_native_short_routes import polygon
from .lceda_reference_repair import obstacles


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(root):
    board, = (root / "project/pcb").glob("*.epcb2")
    return board.read_bytes(), (root / "evidence/reopened.json").read_bytes()


def saved_write(root, info, receipt, *, fill_only=False):
    """Bind explicit save, write result and both process identities to this physical copy."""
    def record(key):
        return json.loads((root/"evidence"/(key+".json")).read_bytes())

    first, second = record("save-intent"), record("reopened-intent")
    disk, written = record("disk"), record("write")
    require(receipt["layers"] == 20 and receipt["saved"] == disk["sha256"] == info["board"]
            and receipt["sessions"] == [first, second]
            and first["binding"] == second["binding"] and first["binding"]["pcb"] == info["pcb"]
            and first["binding"]["project"] and all(first[k] and second[k] and first[k] != second[k]
                                                    for k in ("session", "renderer"))
            and first == record("base-intent") == record("write-intent") == record("after-intent")
            and written == record("write-returned")
            and disk["explicit"] is record("save") is record("save-returned") is True
            and receipt["reopened"] == record("reopened-diagnostics")
            and not any(receipt["reopened"][k] for k in ("drc", "ratlines")), "missing independent reopen or save")
    if fill_only:
        require(set(written) == {"parents"} and type(written["parents"]) is list
                and "returnVia" not in receipt and receipt["clean"] is True
                and receipt["reopened"] == record("after-diagnostics"), "unverified fill-only repour")
    elif "ids" in written:
        ids = written["ids"]
        require(receipt["explicitSave"] is True and receipt["after"] == receipt["reopened"] == record("write-diagnostics")
                and type(ids) is list and all(type(k) is str and k for k in ids)
                and len(ids) == len(set(ids)) == receipt["added"], "unverified LINE additions")
    else:
        require(receipt["clean"] is True and receipt["reopened"] == record("after-diagnostics")
                and written["viaId"] == receipt["returnVia"]["id"], "unverified repour")
    return written


def repour_only(root, previous, snapshot, pcb, original_snapshot_sha, receipt_sha, snapshot_sha):
    """Bind a second copy to the exact terminal repair and permit only POURED changes."""
    evidence = root/"evidence"
    raw = (evidence/"repour.json").read_bytes()
    board, reopened = read(root)
    parent = dict(board=sha(previous), snapshot=sha(snapshot), pcb=pcb)
    require(parent["snapshot"] == original_snapshot_sha and sha(raw) == receipt_sha and sha(reopened) == snapshot_sha
            and json.loads((evidence/"request.json").read_bytes()) == parent, "unbound repour inputs")
    report = json.loads(raw)
    current = dict(board=sha(board), snapshot=snapshot_sha, pcb=pcb)
    parents = saved_write(root, current, report, fill_only=True)["parents"]
    require(report["original"] == parent["board"] and len(parents) == len(set(parents))
            == report["rebuilt"] == report["copper"]["pours"] == 89, "incomplete RFSoC repour")
    old_id, old = geometry.documents(previous.decode())
    new_id, new = geometry.documents(board.decode())
    require(old_id == new_id == pcb and old.keys() == new.keys()
            and all(old[k] == new[k] for k in old if k != pcb), "changed repour library")
    before, after = old[pcb], new[pcb]
    def paths(row):
        # IDs regenerate on repour. The measured reference clearance requires identical copper.
        return [{k: v for k, v in part.items() if k != "id"} for part in row["pourFill"]]

    require(before.keys() == after.keys()
            and all(before[k] == after[k] for k in before if k[0] != "POURED")
            and {i for kind, i in after if kind == "POUR"} == set(parents) == geometry.keyed(after, "POURED").keys()
            and sum(before[k] != after[k] for k in before) == report["changedPours"], "unexpected repour changes")
    require(all(paths(before[k]) == paths(after[k]) for k in before if k[0] == "POURED"),
            "repour changed copper geometry")
    return board, reopened, current


def updated(data, pair, plan):
    """Build a virtual replacement. Preserve untouched track IDs and both original vias."""
    changed = data.copy()
    for name, key in zip(pair, plan["removeLines"], strict=True):
        rows = data[name]["lines"]
        kept = [r for r in rows if r["id"] != key]
        added = [dict(id=f"{key}/{i}", layer=r["layer"], widthMil=r["width"],
                      xyMil=[(r["x1"], r["y1"]), (r["x2"], r["y2"])])
                 for i, r in enumerate(plan["lines"]) if r["net"] == name]
        require(len(kept) + 1 == len(rows) and added, "missing replacement")
        changed[name] = dict(data[name], lines=kept + added)
    return changed


def _anchors(legs, layer):
    """Generate equal-width parallel intervals where the shorter leg starts at the via."""
    lengths = [math.fsum(math.dist(*r["xyMil"]) for r in leg) for leg in legs]
    short = int(lengths[0] > lengths[1])
    other = {tuple(x) for r in legs[short] if r["layer"] != layer for x in r["xyMil"]}
    for rows in product(*([r for r in leg if r["layer"] == layer and not r["locked"]] for leg in legs)):
        if rows[0]["widthMil"] != rows[1]["widthMil"] or not other.intersection(map(tuple, rows[short]["xyMil"])):
            continue
        for axis in (0, 1):
            if all(p[1-axis] == q[1-axis] for p, q in (r["xyMil"] for r in rows)):
                (a, b), (c, d) = [sorted(p[axis] for p in r["xyMil"]) for r in rows]
                if max(a, c) < min(b, d):
                    yield dict(line=rows[0]["id"], mate_line=rows[1]["id"], tune_line=rows[short]["id"])


def _outline(state, disk):
    outline, = state["Polyline"]
    original = disk["POLY", outline["PrimitiveId"]]
    board = polygon(original["path"])
    require(original["layerId"] == outline["Layer"] == 11 and outline["LineWidth"] == original["width"]
            and board.hausdorff_distance(polygon(outline["Polygon"]["polygon"])) < .001, "changed board outline")
    return board


class Transition:
    """A frozen, source-checked pair used for planning and replaying the actual additions."""

    def __init__(self, saved, reopened, pair, *, layer, max_offset, max_skew_mm, min_overlap):
        snap = json.loads(reopened)
        data, stack, order, pours, proof = geometry.extract(saved.decode(), snap)
        require(not proof["ratlines"] and not proof["drcCategories"] and len(order[::2]) == 20,
                "expected clean twenty-layer board")
        require(len(pair) == 2 and len(set(pair) | {"GND"}) == 3 and layer in (1, 2)
                and set(pair) <= data.keys() and math.isfinite(min_overlap) and min_overlap > 0, "invalid pair")
        pcb, docs = geometry.documents(saved.decode())
        disk, config, state = docs[pcb], snap["rules"]["config"], snap["state"]
        self.source = dict(board=sha(saved), snapshot=sha(reopened), pcb=pcb)
        self.data, self.stack, self.order, self.pair = data, stack, order, pair
        self.layer, self.planes = layer, peec.planes(data, order, pours, "GND")
        self.clearances, _, _ = returns._rules(disk, config, order[::2])
        meta = geometry.keyed(disk, "LAYER")[layer]
        require(meta["use"] is True and meta["locked"] is False and all(p["Layer"] in (1, 2, 12) for p in state["Pad"]),
                "unsupported layer")
        board = _outline(state, disk)
        rules = {"RULE": {key: row for (kind, key), row in disk.items() if kind == "RULE"}}
        _, safe, source = _default(config, rules, "Spacing", "Safe Spacing", "SAFE")
        spacing, _ = _spacing(safe, source, layer)
        index = geometry.index(state, "Line")
        self.legs = [data[n]["lines"] for n in pair]
        for name, rows in zip(pair, self.legs, strict=True):
            path = peec.route(data[name])
            require({s["id"] for s in path["lines"]} == {r["id"] for r in rows}
                    == {k for k, r in index.items() if r["Net"] == name}, "partial signal path")
            for row in rows:
                key = row["id"]
                raw = disk["LINE", key]
                _check_width(config, rules, raw)
                row["locked"] = (raw["locked"] is not False or index[key]["PrimitiveLock"] is not False
                                 or raw.get("partitionId", "") != "" or raw.get("groupId", 0) != 0
                                 or raw.get("zIndex", -1) != -1)

        def nearby(i, row):
            yield from obstacles(data, state, layer, board, spacing, pair[i], row, transition=pair)

        self.limits = dict(maxOffsetMil=max_offset, maxSkewMm=max_skew_mm, minOverlapMil=min_overlap,
                           clearanceMil=spacing["Track"])
        self.constraints = dict(nets=pair, spacing=spacing["Track"], max_offset=max_offset,
                                max_skew_mm=max_skew_mm, obstacles=nearby)
        self.anchors = list(_anchors(self.legs, layer))
        require(self.anchors, "no parallel via launch")

    def candidates(self, grid):
        """Keep the longest fully referenced span for each anchor pair and gap."""
        frontier, dropped = {}, Counter()
        for anchor in self.anchors:
            try:
                rows = transition_candidates(self.legs, **self.constraints, **anchor, **grid)
            except ValueError as exc:
                if not str(exc).startswith("no safe transition:"):
                    raise
                dropped[str(exc)] += 1
                continue
            for plan in rows:
                span = plan["projectedOverlapMil"]
                if span < self.limits["minOverlapMil"]:
                    dropped["insufficient parallel span"] += 1
                    continue
                key = (*plan["removeLines"], plan["gapMil"])
                frontier.setdefault(key, []).append(plan)
        accepted = []
        for group in frontier.values():
            # Prefer large 45-degree cuts at equal overlap and skew.
            group.sort(key=lambda p: (-p["projectedOverlapMil"], p["skewAfterMm"], -min(p["chamfersMil"])))
            for index, plan in enumerate(group):
                try:
                    self.projection(updated(self.data, self.pair, plan))
                except ValueError as exc:
                    dropped[str(exc)] += 1
                    continue
                accepted.append(plan)
                dropped["other geometric candidates in same gap class"] += len(group)-index-1
                break
        require(accepted, "no referenced transition within constraints")
        return accepted, dict(dropped)

    def projection(self, data):
        sections = {}
        for name in self.pair:
            path = peec.route(data[name])
            sections[name] = []
            for port, (layer, plane) in zip(path["ports"], self.planes.items(), strict=True):
                _, report = returns._project(path, port, layer, plane, self.clearances)
                sections[name].append(report)
        return sections

    def request(self, plan):
        changes = dict(removeLines=plan["removeLines"], removeVias=[], drills={}, moves={})
        return dict(self.source, changes=changes, plan=dict(unit="mil", lines=plan["lines"], vias=[]))

    def compatible(self, data, review):
        via = review["candidate"]
        at = Point(via["xMil"], via["yMil"])
        template = dict(Diameter=via["diameterMil"], diskDrillMil=via["drillMil"], unused=[])
        return all(LineString(r["xyMil"]).distance(at) >= r["widthMil"]/2 +
                   returns._spacing_to(template, r["layer"], "Track", self.clearances)
                   for name in self.pair for r in data[name]["lines"])

    def measure(self, changed, request, gap):
        """Recover the ordered replacement from real added IDs and coordinates."""
        require(all(request[k] == v for k, v in self.source.items()), "changed transition baseline")
        ids = request["changes"]["removeLines"]
        anchor, = [a for a in self.anchors if [a["line"], a["mate_line"]] == ids]
        actual = []
        for name, source in zip(self.pair, ids, strict=True):
            old = {r["id"]: r for r in self.data[name]["lines"]}
            old.pop(source)
            new = {r["id"]: r for r in changed[name]["lines"]}
            require(source not in new and all(new.get(k) and all(new[k][p] == r[p]
                    for p in ("xyMil", "widthMil", "layer")) for k, r in old.items()), "changed retained pair copper")
            for key in new.keys() - old.keys():
                r = new[key]
                (x, y), (u, v) = r["xyMil"]
                actual.append(dict(net=name, layer=r["layer"], width=r["widthMil"], x1=x, y1=y, x2=u, y2=v))
        expected = request["plan"]["lines"]
        coords = ("x1", "y1", "x2", "y2")
        rounded = editor_lines(expected)
        grid = rounded != expected and all(r in actual for r in rounded)
        ordered = []
        for row in rounded if grid else expected:
            match, = [r for r in actual if r == row or (not grid and r["net"] == row["net"]
                      and r["layer"] == row["layer"] and r["width"] == row["width"]
                      and all(abs(r[k]-row[k]) <= 1e-8 for k in coords))]
            actual.remove(match)
            ordered.append(match)
        require(not actual, "unexpected pair additions")
        shift = editor_translation(expected, ordered)
        result = measure_transition(self.legs, ordered, gap=gap, editor_grid=grid, **self.constraints, **anchor)
        result["editorTranslationMil"] = shift
        require(result["projectedOverlapMil"] >= self.limits["minOverlapMil"], "truncated parallel span")
        return result
