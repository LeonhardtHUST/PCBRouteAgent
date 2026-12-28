"""Propose bounded paired detours from a saved native PCB and independent readback."""

import argparse
import hashlib
import json
from pathlib import Path

from shapely import LineString, MultiLineString, Point, box

from route_agent.integrations.lceda.pair import plan_pair
from route_agent.integrations.lceda.reference import _ticks
from route_agent.integrations.lceda.repair import _check_width, _default, _spacing

from . import lceda_board_sweep_geometry as geometry
from .lceda_coupon_sim import require
from .lceda_native_repair import chain
from .lceda_native_short_routes import MIL, pad, polygon
from .lceda_reference_repair import obstacles, pad_library, reference_island, track_segments


def propose(saved, snapshot, net, mate, reference, **options):
    return _propose(plan_pair, saved, snapshot, net, mate, reference, **options)


def _propose(planner, saved, snapshot, net, mate, reference, **options):
    """Bind a joint planner to the same native source checks and final request."""
    root = json.loads(snapshot)
    state = root["state"]
    data, _, order, pours, proof = geometry.extract(saved.decode(), root)
    require(not proof["ratlines"] and not proof["drcCategories"], "expected a clean baseline")
    names = (net, mate)
    require(len({net, mate, reference}) == 3 and {net, mate, reference} <= data.keys(), "invalid pair or reference")
    layer, = {r["layer"] for name in names for r in data[name]["lines"]}
    require(layer in (1, 2) and len(order) >= 5, "expected outer traces with an adjacent inner reference")
    ref_layer = order[2 if layer == 1 else -3]
    _, docs = geometry.documents(saved.decode())
    pcb = proof["pcb"]
    disk, config = docs[pcb], root["rules"]["config"]
    signal_layer = geometry.keyed(disk, "LAYER")[layer]
    require(signal_layer["use"] is True and signal_layer["locked"] is False
            and signal_layer["layerType"] in ("TOP", "BOTTOM", "SIGNAL"), "inactive or locked layer")
    require(all(p["Layer"] in (1, 2, 12) for p in state["Pad"]), "unsupported pad layer")
    outline, = state["Polyline"]
    (key, original), = [(key, row) for (kind, key), row in disk.items() if kind == "POLY"]
    board = polygon(original["path"])
    require(key == outline["PrimitiveId"] and original["layerId"] == outline["Layer"] == 11
            and outline["LineWidth"] == original["width"]
            and board.hausdorff_distance(polygon(outline["Polygon"]["polygon"])) < .001, "changed board outline")
    rules = {"RULE": {key: row for (kind, key), row in disk.items() if kind == "RULE"}}
    _, safe, saved_spacing = _default(config, rules, "Spacing", "Safe Spacing", "SAFE")
    spacing, _ = _spacing(safe, saved_spacing, layer)
    indexed = geometry.index(state, "Line")
    legs, paths = [], []
    for name in names:
        signal = data[name]
        require(len(signal["pads"]) == 2 and not signal["vias"] and not signal["pours"] and
                all(p["Layer"] == layer and not p["diskHole"] for p in signal["pads"]), "expected two surface terminals")
        rows = signal["lines"]
        require(rows and {r["id"] for r in rows} == {k for k, v in indexed.items() if v["Net"] == name}, "incomplete pair path")
        path = chain(track_segments(signal))
        terminals = [shape.buffer(radius-error) for shape, radius, error in map(pad, signal["pads"])]
        require(board.contains(path) and terminals[0].disjoint(terminals[1]) and
                all(any(land.contains(Point(q)) for q in (path.coords[0], path.coords[-1])) for land in terminals),
                "unconfirmed path endpoints or board outline")
        paths.append(path)
        for row in rows:
            raw = disk["LINE", row["id"]]
            _check_width(config, rules, raw)
            row["locked"] = (raw["locked"] is not False or indexed[row["id"]]["PrimitiveLock"] is not False
                             or raw.get("partitionId", "") != "" or raw.get("groupId", 0) != 0 or raw.get("zIndex", -1) != -1
                             or any(raw[k] != round(raw[k], 4) for k in ("width", "startX", "startY", "endX", "endY")))
        legs.append(rows)

    vertices = LineString([xy for path in paths for xy in path.coords])
    island, terminal = reference_island(data[reference], ref_layer, pours, vertices, pad_library(docs, pcb))
    # Clip after establishing common island membership. Keep artificial edges
    # farther away than any candidate's copper radius and reference margin.
    require(_ticks(options["margin"]) >= 0, "invalid reference margin")
    halo = 2*max(row["widthMil"] for rows in legs for row in rows) + options["margin"] + 1
    x, y, u, v = vertices.bounds
    local = island.intersection(box(x-halo, y-halo, u+halo, v+halo))
    if local.geom_type != "Polygon":
        local = island

    def surrounding(i, row):
        # Retain the mate pads. Its tracks are checked in the joint search.
        other = names[1-i]
        view = data | {other: dict(data[other], lines=[])}
        return obstacles(view, state, layer, board, spacing, names[i], row)

    result = planner(legs, local, spacing=spacing["Track"], obstacles=surrounding, **options)
    lines, keys, details, margins = [], [], [], []
    boundary = island.boundary
    for i, change in enumerate(result.pop("changes")):
        name = names[i]
        # Recheck the complete route, including retained copper and every cap,
        # against the original uncut island before reporting zero uncovered length.
        grouped = {}
        for row in legs[i]:
            xy = row["xyMil"]
            if change and row["id"] == change["id"]:
                xy = [xy[0]] + [(r["x2"], r["y2"]) for r in change["segments"]]
            grouped.setdefault(row["widthMil"], []).append(xy)
        margins.append(min(boundary.distance(MultiLineString(parts))-width/2 for width, parts in grouped.items()))
        require(margins[-1] >= 0, "uncovered final track or cap")
        if not change:
            require(island.covers(paths[i]), "uncovered retained path")
            continue
        key = change["id"]
        new = [dict(r, layer=layer, net=name, width=change["widthMil"]) for r in change.pop("segments")]
        replacement = [dict(StartX=r["x1"], StartY=r["y1"], EndX=r["x2"], EndY=r["y2"]) for r in new]
        final = chain([r for r in track_segments(data[name]) if r["PrimitiveId"] != key] + replacement)
        require(board.contains(final) and island.covers(final) and abs(final.length*MIL-result["afterMm"][i]) < 1e-9,
                "unsafe or inconsistent final path")
        keys.append(key)
        lines.extend(new)
        details.append(dict(change, net=name))
    result.update(net=net, mate=mate, repairs=details, reference=reference, referenceLayer=ref_layer,
                  referencePin=terminal, minSpacingMil=spacing["Track"], constraints=options,
                  gapBeforeMm=sum(c["gapMil"] for c in details)*MIL, gapAfterMm=0, minReferenceMarginsMil=margins,
                  applied=False, productSkewBudgetPs=None)
    request = dict(board=hashlib.sha256(saved).hexdigest(), snapshot=hashlib.sha256(snapshot).hexdigest(),
                   pcb=pcb, changes=dict(removeLines=keys, removeVias=[], drills={}, moves={}),
                   plan=dict(unit="mil", lines=lines, vias=[]))
    return request, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    for name in ("net", "mate", "reference"):
        parser.add_argument("--"+name, required=True)
    for name in ("step", "max-offset", "margin", "max-extra"):
        parser.add_argument("--"+name+"-mil", dest=name.replace("-", "_"), type=float, required=True)
    parser.add_argument("--max-skew-mm", type=float, required=True, help="absolute centreline length difference")
    args = vars(parser.parse_args())
    out = args.pop("out")
    request, evidence = propose(args.pop("saved").read_bytes(), args.pop("reopened").read_bytes(), **args)
    with out.open("x") as stream:
        json.dump(request, stream, allow_nan=False, sort_keys=True)
    print(json.dumps(dict(evidence, request=hashlib.sha256(out.read_bytes()).hexdigest()), allow_nan=False, indent=2))
