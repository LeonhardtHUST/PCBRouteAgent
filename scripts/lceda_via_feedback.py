"""Compare reviewed shared return sites by local PEEC and fixed-electrode DC solves."""
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

from shapely import LineString, Point, box, normalize, set_precision

from route_agent.integrations.lceda.coupled import plan_matched
from route_agent.integrations.lceda.feedback import optimize

from . import lceda_native_returns as native
from . import lceda_plane_resistance as dc
from . import lceda_return as peec
from .lceda_coupon_sim import digest, require
from .lceda_return_peec import MIXED


def _reviews(saved, reopened, pair, max_mm, size, select):
    rows = native.review(saved, reopened, pair[0], "GND", max_mm, repour_size=size, mate=pair[1], select=select)
    require(isinstance(rows, list) and rows, "no verified shared return candidates")
    for row in rows:
        require(row["affectedPours"] and all(r["previousDistanceMm"] is not None and
                r["previousDistanceMm"] > max_mm for r in (row, row["mate"])), "missing plane or prior return evidence")
    return rows


def rebind(saved, reopened, spec):
    """Rebuild a standard review at exactly the selected point against a new clean baseline."""
    via = spec["candidate"]
    row, = _reviews(saved, reopened, [spec["net"], spec["mate"]["net"]], spec["trialMaxMm"],
                    (via["diameterMil"], via["drillMil"]), lambda sites: [(via["xMil"], via["yMil"])])
    require(all(row[k] == spec[k] for k in row if k not in ("savedSha256", "reopenedSha256", "protected", "rejectedSites")),
            "changed return via context")
    return row


def _sheet(shape, window):
    sheet = normalize(set_precision(shape.intersection(window), 1e-7))
    require(sheet.geom_type == "Polygon" and sheet.covers(window.boundary), "incomplete window electrodes")
    return sheet


def _pdn(local, window, solve, *, cut=None, baseline=None):
    require(local and (baseline is None or len(local) == len(baseline)), "missing power plane")
    rows = []
    for i, (key, (net, layer, thickness, _, shape)) in enumerate(sorted(local.items())):
        sheet = _sheet(shape, window)
        row = dict(pour=key, net=net, layer=layer, thicknessUm=thickness)
        if cut:
            point, radii = cut
            radius = radii[layer]
            require(sheet.contains(point) and window.boundary.distance(point) > radius + native.FILL_ERROR,
                    "predicted antipad outside supply window")
            row["predictedRadiusMil"] = radius
            sheet = _sheet(sheet.difference(point.buffer(radius, quad_segs=64)), window)
        result = solve(sheet, thickness)
        if baseline is not None:
            prior = baseline[i]
            require(all(prior[k] == row[k] for k in ("pour", "net", "layer", "thicknessUm")), "changed power plane")
            row["deltaMicroOhm"] = dc._delta(dict(before=prior["solve"], after=result))
        rows.append(dict(**row, solve=result))
    return rows


def _si(data, stack, order, pair, planes, wall_um, margin_mm, via=None, *, envelope_mil=None, anchors=()):
    if via:
        proposal = dict(X=via["xMil"], Y=via["yMil"], Diameter=via["diameterMil"], diskDrillMil=via["drillMil"],
                        PrimitiveId="proposed", unused=[])
        ground = data["GND"]
        data = dict(data, GND=dict(ground, vias=[*ground["vias"], proposal]))
    report, arrays = peec.analyze(data, stack, order, pair, "GND", planes, wall_um, margin_mm,
                                 envelope_mil=envelope_mil, reference_anchors_mil=anchors, all_pitches=bool(anchors))
    require(not via or proposal in report["returnVias"], "proposed return outside PEEC window")
    require(report["algebraAgreement"] and report["refinementAgreement"], "unresolved PEEC solve")
    if anchors:
        record_grid(report, arrays, data, pair, planes, margin_mm, envelope_mil)
    return report


def record_grid(report, arrays, data, pair, planes, margin_mm, envelope_mil):
    """Keep every refinement and a witness for the actual clipped GND polygons."""
    _, region, _ = peec.window(data, pair, "GND", planes, margin_mm, envelope_mil=envelope_mil)
    report["referenceCopper"] = {k: hashlib.sha256(normalize(v).wkb).hexdigest() for k, v in region.items()}
    mixed = MIXED @ arrays["meshS"] @ MIXED.T
    report["meshScd21Abs"] = abs(mixed[:, :, 3, 0]).tolist()


def _window(bounds):
    x, y, u, v = bounds
    require(all(math.isfinite(i) for i in bounds) and 0 < u-x < 2*max(dc.WINDOWS) and 0 < v-y < 2*max(dc.WINDOWS),
            "invalid electrode window")
    return ((x+u)/2, (y+v)/2), box((x-u)/2, (y-v)/2, (u-x)/2, (v-y)/2)


def plan_transition(data, stack, order, pair, planes, *, trunks, options, offsets, sites, clearance,
                    local, window_mil, radii, wall_um, margin_mm, weights, limits):
    """Offline joint search on one transitioning pair. Sites must already be reviewed.

    Only L1 signals move. Solve each site's inner-plane cost once, then
    recompute PEEC for each feasible combination, including the hole.
    """
    require(len(pair) == 2 and len(set(pair)) == 2 and len(trunks) == 2 and all(trunks)
            and set(planes) == {order[2], order[-3]} and set(trunks[0]).isdisjoint(trunks[1])
            and all(len(data[name]["vias"]) == 1 for name in pair)
            and math.isfinite(clearance) and clearance > 0, "invalid transition scope")
    legs = [[r for r in data[name]["lines"] if r["id"] in ids] for name, ids in zip(pair, trunks, strict=True)]
    require(all(len(rows) == len(ids) and all(r["layer"] == 1 for r in rows)
                for rows, ids in zip(legs, trunks, strict=True)), "unknown transition trunk")
    origin, window = _window(window_mil)
    baseline = _pdn(local, window, _solve)
    offsets = tuple(offsets)
    plans, costs, rejected = {}, {}, {}
    for site in sites:
        via = site["candidate"]
        centre = Point(via["xMil"], via["yMil"])
        keepout = via["diameterMil"]/2 + clearance
        require([site["net"], site["mate"]["net"]] == pair and site["referenceNet"] == "GND"
                and set(site["affectedPours"]) == local.keys()
                and not via["unusedInnerLayers"] and via["layers"] == [1, 2]
                and all(radii[layer] > via["diameterMil"]/2 for _, layer, *_ in local.values())
                and all(p.covers(centre) and p.boundary.distance(centre) > via["diameterMil"]/2
                        for p in planes.values()), "unverified transition return")
        distances = [centre.distance(Point(v["X"], v["Y"]))*native.MIL
                     for name in pair for v in data[name]["vias"]]
        power = _pdn(local, window, _solve, cut=(Point(centre.x-origin[0], centre.y-origin[1]), radii),
                     baseline=baseline)
        resistance = max(max(row["deltaMicroOhm"].values()) for row in power)

        def nearby(i, row):
            yield from options["obstacles"](i, row)
            yield centre, keepout

        for offset in offsets:
            key = json.dumps([via["xMil"], via["yMil"], offset], allow_nan=False)
            require(key not in costs and key not in rejected, "duplicate transition")
            try:
                plan = plan_matched(legs, planes[order[2]], **dict(options, obstacles=nearby, offset=offset))
            except ValueError as exc:
                rejected[key] = str(exc)
                continue
            changes = {c["id"]: c for c in plan["coupled"]["changes"] + plan["fanout"]}
            updated = data.copy()
            for name in pair:
                lines = []
                for line in data[name]["lines"]:
                    edit = changes.pop(line["id"], None)
                    if edit is None:
                        lines.append(line)
                        continue
                    for j, r in enumerate(edit["segments"]):
                        lines.append(dict(id=line["id"]+"/"+str(j), layer=1, widthMil=line["widthMil"],
                                          xyMil=[(r["x1"], r["y1"]), (r["x2"], r["y2"])]))
                updated[name] = dict(data[name], lines=lines)
            if any(centre.distance(LineString(r["xyMil"])) < keepout + r["widthMil"]/2
                   for name in pair for r in updated[name]["lines"]):
                rejected[key] = "retained trace clearance"
                continue
            if any(LineString(a["xyMil"]).distance(LineString(b["xyMil"])) + 1e-10
                   < options["spacing"] + (a["widthMil"]+b["widthMil"])/2
                   for a in updated[pair[0]]["lines"] for b in updated[pair[1]]["lines"] if a["layer"] == b["layer"]):
                rejected[key] = "pair clearance outside trunk"
                continue
            si = _si(updated, stack, order, pair, planes, wall_um, margin_mm, via)
            lengths = [math.fsum(math.dist(*r["xyMil"]) for r in path["lines"])*native.MIL for path in si["paths"]]
            costs[key] = dict(conversion=max(si["scd21Abs"]), resistanceMicroOhm=resistance,
                              distanceMm=max(distances), skewMm=abs(lengths[0]-lengths[1]))
            plans[key] = dict(plan=plan, via=via, lengthsMm=lengths, si=si, pdn=power)
    budgets = dict(limits, skewMm=min(limits.get("skewMm", math.inf), options["max_skew_mm"]))
    ranking = optimize(costs, weights=weights, limits=budgets)
    return dict(selected=plans[ranking["winner"]], optimization=ranking, rejectedGeometry=rejected,
                applied=False, productAcceptance=None)


def _write(path, report):
    with path.open("x") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def _solve(sheet, thickness):
    return dc.solve(sheet, thickness, dc.RHO, .5)


def _readback_power(changed, window, baseline):
    """Keep a failed electrode visible without assigning it zero resistance."""
    rows = []
    require(len(changed) == len(baseline), "changed power plane count")
    for prior in baseline:
        key = prior["pour"]
        net, layer, thickness, _, shape = changed[key]
        require((net, layer, thickness) == (prior["net"], prior["layer"], prior["thicknessUm"]),
                "changed power plane")
        missing = window.boundary.difference(set_precision(shape, 1e-7))
        if not missing.is_empty:
            rows.append(dict(pour=key, net=net, layer=layer, thicknessUm=thickness, solve=None,
                             deltaMicroOhm=None, incompleteElectrodeMil=missing.length))
        else:
            rows.extend(_pdn({key: changed[key]}, window, _solve, baseline=[prior]))
    return rows


def _confirmed(actual, spec, via_id):
    # The disk geometry must match exactly in repoured(). Getters have roundoff.
    require(actual["status"] == "reuse" and actual["nearestVia"] == actual["mate"]["nearestVia"] == via_id
            and all(abs(actual["candidate"][k]-spec["candidate"][k]) < 1e-8
                    for k in ("xMil", "yMil", "diameterMil", "drillMil", "distanceMm"))
            and abs(actual["mate"]["distanceMm"]-spec["mate"]["distanceMm"]) < 1e-8,
            "unconfirmed shared return")


def verify(before, after, review, window_mil, wall_um, margin_mm, out):
    """Recompute with the reviewed via and actual fills after a checked independent reopen."""
    raw = review.read_bytes()
    spec = json.loads(raw)
    center, window = _window(window_mil)
    old, origin, base = dc._read(before, spec, True, center)
    new, final, changed = dc._read(after, spec, False, center)
    binding = dc.repoured(old, new, origin, final, raw, after/"evidence")
    pair = [spec["net"], spec["mate"]["net"]]
    board, = (after/"project/pcb").glob("*.epcb2")
    saved, reopened = board.read_bytes(), (after/"evidence/reopened.json").read_bytes()
    require(hashlib.sha256(saved).hexdigest() == final["board"] and
            hashlib.sha256(reopened).hexdigest() == final["snapshot"], "changed source")
    actual = native.review(saved, reopened, pair[0], "GND", spec["trialMaxMm"], mate=pair[1])
    _confirmed(actual, spec, binding["viaId"])
    data, stack, order, pours, _ = peec.geometry.extract(saved.decode(), json.loads(reopened))
    planes = peec.planes(data, order, pours, "GND")
    require(changed.keys() == base.keys(), "changed power planes")
    baseline = _pdn(base, window, _solve)
    power = _readback_power(changed, window, baseline)
    si = _si(data, stack, order, pair, planes, wall_um, margin_mm)
    require(any(v["PrimitiveId"] == binding["viaId"] for v in si["returnVias"]), "return outside PEEC window")
    report = dict(before=origin, after=final, binding=binding, actualReview=actual, windowMil=window_mil,
                  baselinePdn=baseline, pdn=power, pdnComplete=all(row["solve"] is not None for row in power),
                  si=si, frequenciesHz=peec.FREQUENCIES, wallUmAssumed=wall_um,
                  rhoOhmMAssumed=dc.RHO, productAcceptance=None, loadCurrentA=None, electricalBudgets=None)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    _write(out/"verified.json", report)
    return report


def evaluate(before, pair, trial_max_mm, repour_via_mil, targets, window_mil, wall_um, margin_mm, out):
    board, = (before/"project/pcb").glob("*.epcb2")
    snapshot = before/"evidence/reopened.json"
    saved, raw = board.read_bytes(), snapshot.read_bytes()
    center, window = _window(window_mil)

    require(targets and all(len(p) == 2 and all(math.isfinite(v) for v in p) for p in targets), "invalid target")

    def select(sites):
        return [min(sites, key=lambda p: math.dist(p, target)) for target in targets]

    specs = _reviews(saved, raw, pair, trial_max_mm, repour_via_mil, select)
    spec = specs[0]
    require(all(s["affectedPours"] == spec["affectedPours"] for s in specs), "incomparable power planes")
    for s in specs:
        p = s["candidate"]
        dc._window_center(Point(p["xMil"], p["yMil"]), p["diameterMil"], center)
    docs, source, local = dc._read(before, spec, True, center)
    disk = docs[spec["pcb"]]
    spacing, _, _ = native._rules(disk, json.loads(raw)["rules"]["config"], spec["copperOrder"])
    via = dict(Diameter=repour_via_mil[0], diskDrillMil=repour_via_mil[1], unused=[])
    radii = {layer: native._spacing_to(via, layer, native.ZONE, spacing) for _, layer, *_ in local.values()}
    data, stack, order, pours, _ = peec.geometry.extract(saved.decode(), json.loads(raw))
    planes = peec.planes(data, order, pours, "GND")
    cache = {}

    def solve(sheet, thickness):
        key = sheet.wkb, thickness
        if key not in cache:
            cache[key] = _solve(sheet, thickness)
        return cache[key]

    base = dict(pdn=_pdn(local, window, solve), pdnWorstDeltaMicroOhm=0.)
    rows = []
    for i, s in enumerate(specs):
        p = s["candidate"]
        point = Point(p["xMil"]-center[0], p["yMil"]-center[1])
        power = _pdn(local, window, solve, cut=(point, radii), baseline=base["pdn"])
        worst = max(v for r in power for v in r["deltaMicroOhm"].values())
        rows.append(dict(id=i, review=f"{i}.json", xMil=p["xMil"], yMil=p["yMil"], distanceMm=p["distanceMm"],
                         mateDistanceMm=s["mate"]["distanceMm"], pdn=power, pdnWorstDeltaMicroOhm=worst))
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for row, spec in zip(rows, specs, strict=True):
        path = out/row["review"]
        _write(path, spec)
        row["reviewSha256"] = digest(path)
        print(path, row["xMil"], row["yMil"], row["pdnWorstDeltaMicroOhm"], flush=True)
    args = data, stack, order, pair, planes, wall_um, margin_mm
    base["si"] = _si(*args)
    print("baseline", base["si"]["scd21Abs"], flush=True)
    for row, spec in zip(rows, specs, strict=True):
        row["si"] = _si(*args, spec["candidate"])
        print(row["review"], row["si"]["scd21Abs"], flush=True)
    require(digest(board) == source["board"] and digest(snapshot) == source["snapshot"], "changed source")
    report = dict(source=source, baseline=base, candidates=rows, frequenciesHz=peec.FREQUENCIES, stack=stack,
                  order=order, windowMil=window_mil, wallUmAssumed=wall_um, rhoOhmMAssumed=dc.RHO,
                  electrodes="Opposite full window edges at 1 V and 0 V, other edges insulated.",
                  scope="predicted circular antipads on independently reopened supply fills", applied=False,
                  productPorts=None, loadCurrentA=None, electricalBudgets=None, productAcceptance=None)
    _write(out/"scores.json", report)
    return report


def _reprice(scores, local, center, window, radii):
    """Only the antipad hypothesis changes. Reuse the same PEEC signal solves."""
    rows, rejected = [], []
    for candidate in scores["candidates"]:
        site = Point(candidate["xMil"]-center[0], candidate["yMil"]-center[1])
        margin = window.boundary.distance(site)-max(radii.values())
        if not window.contains(site) or margin <= native.FILL_ERROR:
            rejected.append(dict(id=candidate["id"], electrodeMarginMil=margin))
            continue
        power = _pdn(local, window, _solve, cut=(site, radii), baseline=scores["baseline"]["pdn"])
        worst = max(v for r in power for v in r["deltaMicroOhm"].values())
        rows.append(dict(candidate, pdn=power, pdnWorstDeltaMicroOhm=worst))
    require(rows, "no return site with complete electrodes")
    return dict(scores, candidates=rows, rejectedElectrodes=rejected)


def replan(before, after, review, scores, decision, out):
    """Reprice a frozen family of same-size sites after an independently verified trial."""
    from .lceda_coupled_field import signature

    report = json.loads(scores.read_bytes())
    selected = json.loads((decision/"selection.json").read_bytes())
    raw = review.read_bytes()
    spec = json.loads(raw)
    first = json.loads((decision/"review.json").read_bytes())
    receipt = json.loads((before/"evidence/repair-verified.json").read_bytes())
    request = json.loads((decision/"request.json").read_bytes())
    require(selected["inputs"]["vias"] == signature(report)
            and request["selectionSha256"] == digest(decision/"selection.json")
            and selected["selected"]["reviewSha256"] == digest(decision/"review.json")
            and receipt["request"] == digest(decision/"request.json")
            and receipt["baseline"] == report["source"]["board"] == first["savedSha256"]
            and receipt["saved"] == spec["savedSha256"] and spec["candidate"] == first["candidate"]
            and report["rhoOhmMAssumed"] == dc.RHO and report["applied"] is False,
            "trial outside decision scope")
    center, window = _window(report["windowMil"])
    a, origin, local = dc._read(before, spec, True, center)
    b, final, changed = dc._read(after, spec, False, center)
    binding = dc.repoured(a, b, origin, final, raw, after/"evidence")
    require(_pdn(local, window, _solve) == report["baseline"]["pdn"], "changed trial electrodes")
    p = spec["candidate"]
    point = Point(p["xMil"]-center[0], p["yMil"]-center[1])
    # Distance to the resolved fill plus its chord tolerance estimates the circular void.
    # It cannot predict host sliver removal. Never shrink the original rule envelope.
    radii = {}
    copies = {}
    for row in report["candidates"]:
        name = str(int(row["id"]))+".json"
        data = (scores.parent/name).read_bytes()
        q = json.loads(data)
        require(hashlib.sha256(data).hexdigest() == row["reviewSha256"]
                and all(q[k] == first[k] for k in ("net", "referenceNet", "affectedPours", "savedSha256",
                                                    "reopenedSha256", "copperOrder", "pcb"))
                and all(q["candidate"][k] == p[k] for k in ("diameterMil", "drillMil", "unusedInnerLayers"))
                and all(q["candidate"][k] == row[k] for k in ("xMil", "yMil")), "different trial geometry")
        copies[name] = data
        for plane in row["pdn"]:
            layer = plane["layer"]
            gap = changed[plane["pour"]][-1].distance(point)
            radii[layer] = max(radii.get(layer, 0.), plane["predictedRadiusMil"], gap+native.FILL_ERROR)
    updated = _reprice(report, local, center, window, radii)
    updated["feedback"] = dict(binding=binding, reopened=final, previousScores=digest(scores), radiusMil=radii)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in copies.items():
        (out/name).write_bytes(data)
    _write(out/"scores.json", updated)
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    retry = commands.add_parser("replan")
    retry.set_defaults(run=replan)
    for name in ("before", "after", "review", "scores", "decision", "out"):
        retry.add_argument("--"+name, required=True, type=Path)
    for run in (evaluate, verify):
        cmd = commands.add_parser(run.__name__)
        cmd.set_defaults(run=run)
        cmd.add_argument("--before", type=Path, required=True)
        cmd.add_argument("--window-mil", type=float, nargs=4, required=True, metavar=("X1", "Y1", "X2", "Y2"))
        cmd.add_argument("--wall-um", type=float, required=True)
        cmd.add_argument("--margin-mm", type=float, default=1.6)
        cmd.add_argument("--out", type=Path, required=True)
        if run is verify:
            cmd.add_argument("--after", type=Path, required=True)
            cmd.add_argument("--review", type=Path, required=True)
        else:
            cmd.add_argument("--pair", nargs=2, required=True)
            cmd.add_argument("--trial-max-mm", type=float, required=True)
            cmd.add_argument("--repour-via-mil", type=float, nargs=2, required=True)
            cmd.add_argument("--target-mil", type=float, nargs=2, action="append", dest="targets", required=True,
                             help="select the nearest verified shared site to each target")
    argv = sys.argv[1:]
    if argv and argv[0].startswith("--") and argv[0] != "--help":
        argv.insert(0, "evaluate")
    args = vars(parser.parse_args(argv))
    run = args.pop("run")
    report = run(**args)
    if run is verify:
        require(report["pdnComplete"], "incomplete window electrodes, partial report only")


if __name__ == "__main__":
    main()
