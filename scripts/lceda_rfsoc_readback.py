"""Compare the prepared RFSoC PCB with live LCEDA getters and optional DRC reports.

Run on the exact prepared board plus a full snapshot from the editor. The
comparison reports the unmodified disk IDs. It grants no write authority.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path

if __package__:
    from .prepare_lceda_rfsoc import PCB_HASH, PRO_HASH, compact, digest, documents, frozen, nodes, source_board, uid, value
else:
    from prepare_lceda_rfsoc import PCB_HASH, PRO_HASH, compact, digest, documents, frozen, nodes, source_board, uid, value


def covering_land(line, lands):
    """Bound both round caps in one inscribed disk. Convexity covers the span."""
    layer, net = line["layerId"], line["netName"]
    a, b = [(line[k+"X"], line[k+"Y"]) for k in ("start", "end")]
    length, width = math.dist(a, b), line["width"]
    if not net or layer not in (1, 2) or not 0 < length < .1 or not 0 < width < math.inf:
        raise ValueError("missing line outside the measured short-line class")
    for land in lands:
        if land["Net"] != net:
            continue
        if land["PrimitiveType"] == "Via" and land["ViaType"] == 0:
            radius = land["Diameter"] / 2
        elif (land["PrimitiveType"] == "Pad"
              and ((land["Layer"] == layer and land["Hole"] is None)
                   or (land["Layer"] == 12 and land["Metallization"] is True and land["Hole"]))
              and not land["SpecialPad"] and land["Pad"][0] in ("RECT", "ELLIPSE", "OVAL")):
            radius = min(land["Pad"][1:3]) / 2
        else:
            continue
        center = land["X"], land["Y"]
        distance = max(math.dist(center, a), math.dist(center, b))
        margin = radius - distance - width / 2
        if margin > 0:
            return dict(net=net, layer=layer, lengthMil=length, widthMil=width, start=a, end=b,
                        coveringId=land["PrimitiveId"], kind=land["PrimitiveType"], center=center,
                        radiusMil=radius, maxEndpointMil=distance, marginMil=margin)
    raise ValueError("no enclosing same-net pad or via")


def short_lines(rows, state):
    seen = {r["PrimitiveId"] for r in state["Line"]}
    lines = {key: v for (k, key), v in rows.items() if k == "LINE"}
    if len(seen) != len(state["Line"]) or seen - lines.keys():
        raise ValueError("unexpected live line inventory")
    max_error = 0
    for live in state["Line"]:
        src = lines[live["PrimitiveId"]]
        actual = (live["StartX"], live["StartY"], live["EndX"], live["EndY"], live["LineWidth"])
        expected = (src["startX"], src["startY"], src["endX"], src["endY"], src["width"])
        error = math.dist(actual, expected)
        if (not error <= 1e-8 or (live["Net"], live["Layer"], live["PrimitiveLock"]) !=
                (src["netName"], src["layerId"], src["locked"])):
            raise ValueError("live line differs from disk")
        max_error = max(max_error, error)
    lands = state["Pad"] + state["Via"]
    absent = {key: covering_land(lines[key], lands) for key in sorted(lines.keys() - seen)}
    return dict(diskLines=len(lines), getterLines=len(seen), maxLineErrorMil=max_error, absent=len(absent),
                coverage=Counter(p["kind"] for p in absent.values()), lines=absent,
                minMarginMil=min((p["marginMil"] for p in absent.values()), default=None),
                method="Both full-width caps inside the same-net land. Drill voids subtract equally from both layouts.")


def readback(rows, source, state):
    """Check the editor source separately from rounded UI measurements."""
    counts = {}
    for kind in ("COMPONENT", "PAD_NET", "PAD", "VIA", "POUR", "LAYER_PHYS"):
        ids = {k for k in rows if k[0] == kind}
        if ids != {k for k in source if k[0] == kind}:
            raise ValueError(f"{kind} inventory differs from disk")
        counts[kind] = len(ids)
    for key, original in rows.items():
        if key[0] == "PAD_NET" and source[key]["padNet"] != original["padNet"]:
            raise ValueError("changed pad binding")
        if key[0] == "COMPONENT" and (source[key]["angle"] % 360 != original["angle"]
                                      or source[key]["layerId"] != original["layerId"]):
            raise ValueError("changed component side or rotation")
        if key[0] == "POUR" and any(source[key][k] != original[k] for k in ("netName", "layerId", "order")):
            raise ValueError("changed pour binding or priority")
        if key[0] == "LAYER_PHYS":
            for field in ("thickness", "permittivity", "lossTangent"):
                if abs((original.get(field) or 0) - (source[key].get(field) or 0)) > .0005:
                    raise ValueError("changed stack")
    holes = Counter()
    if {v["PrimitiveId"] for v in state["Via"]} != {i for k, i in rows if k == "VIA"} or len(state["Via"]) != counts["VIA"]:
        raise ValueError("via getter inventory differs from disk")
    for via in state["Via"]:
        key = "VIA", via["PrimitiveId"]
        v = rows[key]
        if (any(source[key][k] != v[k] for k in ("holeDiameter", "viaDiameter", "netName", "unusedInnerLayers"))
                or (v["netName"], v["viaDiameter"]) != (via["Net"], via["Diameter"])
                or math.dist((v["centerX"], v["centerY"]), (via["X"], via["Y"])) > 1e-8):
            raise ValueError("changed via")
        holes[v["holeDiameter"], via["HoleDiameter"]] += 1
    drills = [dict(diskAndSource=d, getter=g, count=n) for (d, g), n in sorted(holes.items())]
    return dict(sourceCounts=counts, viaDrillsMil=drills,
                nonemptyPoured=sum(bool(p["PourFills"]) for p in state["Poured"]))


def inspect(board, snapshot, details=None):
    raw, evidence = board.read_bytes(), snapshot.read_bytes()
    rows = documents(raw.decode())[uid(PCB_HASH)]
    snap = json.loads(evidence)
    source = documents(snap["source"])[uid(PCB_HASH)]
    if details is not None and details["rats"] != snap["rats"]:
        raise ValueError("editor diagnostics and snapshot ratlines differ")
    report = short_lines(rows, snap["state"])
    spacing = snap["rules"]["config"]["Spacing"]["Safe Spacing"]["copperThickness1oz"]
    rule = ("RULE", compact(["RULE", "SAFE", "copperThickness1oz"]))
    tables = spacing["tables"]
    if spacing["status"] == 1 and rows[rule]["ruleContext"]["isForAll"] == "LAYERED":
        expected = {str(t["layerId"]): t["content"] for t in rows[rule]["ruleContext"]["safeSpacing"]}
        if tables.keys() != expected.keys() or any(t["status"] != 1 for t in tables.values()):
            raise ValueError("missing or disabled layer spacing matrix")
        report["maxSafeErrorMm"] = max(
            abs(a * .0254 - b) for layer, matrix in expected.items()
            for disk, live in zip(matrix, tables[layer]["content"], strict=True)
            for a, b in zip(disk, live, strict=True))
    report.update(sourceSha256=PCB_HASH, boardSha256=digest(raw), snapshotSha256=digest(evidence),
                  **readback(rows, source, snap["state"]),
                  safeDisk=rows[rule]["ruleContext"]["isForAll"], safeSource=source[rule]["ruleContext"]["isForAll"],
                  safeStatus=spacing["status"], safeTables=len(spacing["tables"]))
    return report


def compare_drc(board, native, details):
    """Compare IDs where portable. The two engines can pair different islands."""
    if native["source"] != "bpm_dfe.kicad_pcb":
        raise ValueError("unexpected KiCad DRC source")
    objects = {}
    zones = set()
    for k in ("zone", "via", "segment", "gr_line"):
        for item in nodes(board, k):
            key = value(item, "uuid")
            if k == "zone":
                zones.add(key)
            ident = uid(key, 0) if k == "segment" else uid("outline") if k == "gr_line" else uid(key)
            objects[key] = (ident, value(item, "net", ""))
    for fp in nodes(board, "footprint"):
        cid = uid(value(fp, "uuid"))
        for i, pad in enumerate(nodes(fp, "pad"), 1):
            objects[value(pad, "uuid")] = (f"{cid}e{i}", value(pad, "net", ""))
    scope = {"drill_out_of_range": "Via Size", "clearance": "Safe Spacing", "copper_edge_clearance": "Safe Spacing"}
    expected, observed = Counter(), Counter()
    for v in native["violations"]:
        if v["type"] in scope:
            expected[scope[v["type"]], tuple(sorted(objects[i["uuid"]][0] for i in v["items"]))] += 1
    drc, rats = details["detail"], details["rats"]
    if (len(drc["violations"]) != drc["totalCount"] or drc["failedItems"] or rats["hasMore"]
            or len(rats["items"]) != rats["total"]):
        raise ValueError("incomplete editor diagnostics")
    for v in drc["violations"]:
        if v["errorType"] in scope.values():
            observed[v["errorType"], tuple(sorted(v[k] for k in ("obj1", "obj2") if v.get(k)))] += 1
    source_nets, endpoints = Counter(), []
    for gap in native["unconnected_items"]:
        refs = [obj["uuid"] for obj in gap["items"]]
        net, = {objects[key][1] for key in refs}
        source_nets[net.upper()] += 1
        pair = {objects[key][0] for key in refs if key not in zones}
        matches = []
        for rat in rats["items"]:
            if rat["net"].upper() == net.upper():
                common = len(pair & {rat["startId"], rat["endId"]})
                if common:
                    matches.append(dict(rat=rat["primitiveId"], sharedEnds=common))
        endpoints.append(dict(net=net, source=refs, zoneIsland=bool(zones.intersection(refs)),
                              matchingEnds=max((r["sharedEnds"] for r in matches), default=0), candidates=matches))
    host_nets = Counter(r["net"].upper() for r in rats["items"])
    aliases = {n for _, n in objects.values() if n}
    if len({n.upper() for n in aliases}) != len(aliases):
        raise ValueError("ambiguous uppercase ratline net names")
    return dict(kicadVersion=native["kicad_version"], sourceDrc=Counter(v["type"] for v in native["violations"]),
                hostDrc=Counter(v["errorType"] for v in drc["violations"]), matchedById=sum((expected & observed).values()),
                missingById=list((expected - observed).elements()), extraById=list((observed - expected).elements()),
                sourceUnconnected=source_nets, hostRatlines=host_nets, netCountIncrease=host_nets-source_nets,
                netCountDecrease=source_nets-host_nets,
                openEndpointMatches=endpoints,
                comparisonScope="Via Size and Safe Spacing by ID. Open counts per net do not establish endpoint identity. "
                                "Only two shared ends identify the same object pair. Zone islands have no portable ID.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--drc", type=Path, nargs=2, metavar=("KICAD_JSON", "EDITOR_DETAILS_JSON"))
    args = parser.parse_args()
    observed = args.drc[1].read_bytes() if args.drc else None
    details = json.loads(observed) if args.drc else None
    report = inspect(args.board, args.snapshot, details)
    if args.drc:
        native = args.drc[0]
        frozen(native.parent / "bpm_dfe.kicad_pcb", PCB_HASH)
        frozen(native.parent / "bpm_dfe.kicad_pro", PRO_HASH)
        raw = native.read_bytes()
        report.update(drcComparison=compare_drc(source_board(), json.loads(raw), details),
                      kicadDrcSha256=digest(raw), editorDetailsSha256=digest(observed))
    print(json.dumps(report, indent=2))
