"""Derive a reviewable native line replacement from one saved and reopened board."""

import argparse
import hashlib
import json
from pathlib import Path

from shapely import LineString, Point, get_parts

from route_agent.integrations.lceda.reference import plan_detour

from . import lceda_board_sweep_geometry as geometry
from .lceda_coupon_sim import require
from .lceda_native_repair import chain
from .lceda_native_short_routes import MIL, limits, pad, polygon, zones


def pad_library(docs, pcb):
    rows = docs[pcb]
    footprints = {v["parentId"]: v["value"] for (k, _), v in rows.items()
                  if k == "ATTR" and v["key"] == "Footprint"}
    return {cid + pin: docs[footprints[cid]]["PAD", pin] for kind, key in rows
            if kind == "PAD_NET" for _, cid, _, pin in [json.loads(key)]}


def track_segments(signal):
    return [dict(StartX=x, StartY=y, EndX=u, EndY=v, PrimitiveId=row["id"])
            for row in signal["lines"] for (x, y), (u, v) in [row["xyMil"]]]


def obstacles(data, state, layer, board, spacing, net_name, target, *, transition=()):
    """Use the complete disk line list, including tracks hidden under other copper."""
    yield board.boundary, spacing["Board Outline"] + state["Polyline"][0]["LineWidth"]/2 + .002
    ends = set(map(tuple, target["xyMil"]))
    for name, net in data.items():
        for line in net["lines"]:
            # The transition planner measures all retained and replacement
            # pair segments together. Keep terminals as contact-only obstacles.
            if name in transition or line["layer"] != layer:
                continue
            if name == net_name:
                if line["id"] == target["id"] or ends.intersection(map(tuple, line["xyMil"])):
                    continue
                # Do not bridge an earlier bend or an unrelated same-net branch.
                yield LineString(line["xyMil"]), line["widthMil"]/2 + .0001
            else:
                yield LineString(line["xyMil"]), spacing["Track"] + line["widthMil"]/2
        for via in net["vias"]:
            centre = Point(via["X"], via["Y"])
            if transition and name == net_name and any(centre.distance(Point(p)) < via["Diameter"]/2 for p in ends):
                yield centre, via["Diameter"]/2, "terminal"
                continue
            drill = via["diskDrillMil"] if transition else via["HoleDiameter"]
            yield centre, max(spacing["Via"] + via["Diameter"]/2, spacing["Hole"] + drill/2)
    for p in state["Pad"]:
        if p["Layer"] in (layer, 12):
            shape, radius, error = pad(p)
            if p["Net"] == net_name and p["Layer"] == layer:
                if any(shape.buffer(radius-error).contains(Point(end)) for end in ends):
                    if transition:
                        yield shape, radius+error, "terminal"
                    continue
            yield shape, spacing["TH Pad" if p["Layer"] == 12 else "SMD Pad"] + radius + error
            if p["Layer"] == 12:
                require(p["Hole"][0] == "ROUND" and p["HoleOffsetX"] == p["HoleOffsetY"] == 0,
                        "unsupported drill")
                yield Point(p["X"], p["Y"]), spacing["Hole"] + p["Hole"][1]/2 + error
    for area in zones(state, expected=None):
        if area.layer == layer:
            yield area.geometry, spacing[area.kind] + area.radius + area.uncertainty


def reference_island(ref, layer, pours, path, library):
    keys = [key for key, lid in ref["pours"] if lid == layer]
    require(keys, "no reference fill on the adjacent layer")
    plane = geometry.ground(dict(POUR={k: dict(netName="GND", layerId=15) for k in keys}, POURED=pours))
    islands = [a for a in get_parts(plane) if all(a.contains(Point(p)) for p in path.coords)]
    require(len(islands) == 1, "path vertices do not share a reference island")
    island, = islands
    for p in ref["pads"]:
        if (p["Layer"] != 12 or not p["Metallization"] or p["SpecialPad"] or p["HoleOffsetX"]
                or p["HoleOffsetY"] or not p["diskHole"] or p["diskHole"]["holeType"] != "ROUND"):
            continue
        shape, radius, error = pad(p)
        if not isinstance(shape, Point) or layer in library[p["PrimitiveId"]].get("unusedInnerLayers", []):
            continue
        # Inscribe the outer land and circumscribe the drill, allowing for rounded pad positions.
        land = shape.buffer(radius-error).difference(shape.buffer((p["diskHole"]["width"]/2+error)*1.002))
        if island.intersection(land).area > 0:
            return island, p["pin"]
    raise ValueError("reference island lacks a proven plated terminal")


def propose(saved, snapshot, net, reference, *, mate=None, **options):
    root = json.loads(snapshot)
    state = root["state"]
    data, _, order, pours, proof = geometry.extract(saved.decode(), root)
    require(not proof["ratlines"] and not proof["drcCategories"], "expected a clean baseline")
    require(reference in data and net in data and net != reference, "invalid signal or reference")
    signal = data[net]
    require(len(signal["pads"]) == 2 and not signal["vias"] and not signal["pours"], "expected two terminals")
    layer, = {row["layer"] for row in signal["lines"]}
    require(layer in (1, 2) and all(p["Layer"] == layer for p in signal["pads"]), "expected outer-layer route")
    lines = track_segments(signal)
    require({r["PrimitiveId"] for r in lines} == {row["PrimitiveId"] for row in state["Line"] if row["Net"] == net},
            "incomplete path")
    path = chain(lines)
    terminals = [shape.buffer(r-error) for shape, r, error in map(pad, signal["pads"])]
    require(terminals[0].disjoint(terminals[1]) and
            all(any(land.contains(Point(q)) for q in (path.coords[0], path.coords[-1])) for land in terminals),
            "unconfirmed path endpoints")
    ref_layer = order[2 if layer == 1 else -3]
    _, docs = geometry.documents(saved.decode())
    library = pad_library(docs, proof["pcb"])
    island, terminal = reference_island(data[reference], ref_layer, pours, path, library)
    bad = []
    for row in signal["lines"]:
        axis = LineString(row["xyMil"])
        if not island.covers(axis) or island.boundary.distance(axis) < row["widthMil"]/2:
            bad.append(row)
    require(len(bad) == 1, f"expected exactly one track with gaps, found {len(bad)}")
    target, = bad
    key, width = target["id"], target["widthMil"]
    require(not geometry.index(state, "Line")[key]["PrimitiveLock"], "locked target")
    outline, = state["Polyline"]
    require(outline["Layer"] == 11, "expected a board outline")
    board = polygon(outline["Polygon"]["polygon"])
    require(board.contains(path), "outside outline")
    minimum, maximum, spacing = limits(root["rules"]["config"])
    require(minimum <= width <= maximum, "width outside rules")
    nearby = obstacles(data, state, layer, board, spacing[layer], net, target)
    result = plan_detour(*target["xyMil"], width, island, obstacles=nearby, **options)
    new = [dict(r, layer=layer, net=net, width=width) for r in result.pop("segments")]
    replacement = [dict(StartX=r["x1"], StartY=r["y1"], EndX=r["x2"], EndY=r["y2"]) for r in new]
    final = chain([r for r in lines if r["PrimitiveId"] != key] + replacement)
    require(island.covers(final) and board.contains(final),
            "uncovered or unsafe result")
    result.update(net=net, reference=reference, referenceLayer=ref_layer, referencePin=terminal,
                  beforeMm=path.length*MIL, afterMm=final.length*MIL, constraints=options)
    if mate:
        require(mate in data and all(r["layer"] == layer for r in data[mate]["lines"]), "invalid mate layer")
        peer = chain(track_segments(data[mate]))
        require(mate not in (net, reference) and not data[mate]["vias"] and len(data[mate]["pads"]) == 2
                and len(data[mate]["lines"]) == len(peer.coords)-1, "invalid mate")
        result.update(mate=mate, mateMm=peer.length*MIL, skewBeforeMm=abs(path.length-peer.length)*MIL,
                      skewAfterMm=abs(final.length-peer.length)*MIL)
    request = dict(board=hashlib.sha256(saved).hexdigest(), snapshot=hashlib.sha256(snapshot).hexdigest(),
                   pcb=proof["pcb"], changes=dict(removeLines=[key], removeVias=[], drills={}, moves={}),
                   plan=dict(unit="mil", lines=new, vias=[]))
    return request, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    for name in ("net", "reference", "mate"):
        parser.add_argument("--"+name, required=name != "mate")
    for name in ("step", "max-offset", "margin", "max-extra"):
        parser.add_argument("--"+name+"-mil", dest=name.replace("-", "_"), type=float, required=True)
    args = vars(parser.parse_args())
    out = args.pop("out")
    request, evidence = propose(args.pop("saved").read_bytes(), args.pop("reopened").read_bytes(), **args)
    with out.open("x") as stream:
        json.dump(request, stream, allow_nan=False, sort_keys=True)
    print(json.dumps(dict(evidence, request=hashlib.sha256(out.read_bytes()).hexdigest()), allow_nan=False, indent=2))
