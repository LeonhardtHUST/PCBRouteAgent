"""Plan a bounded rework from a previously verified native editor copy. All distances in mil."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from shapely import LineString, MultiLineString, Point, STRtree, line_merge
from shapely.affinity import translate
from shapely.ops import nearest_points

from route_agent.integrations.lceda.antipads import clearance_cuts
from route_agent.integrations.lceda.repair import _records, plan
from scripts.lceda_native_short_routes import MIL, Copper, pad, polygon, require, zones
from scripts.lceda_native_sim_geometry import records
from scripts.lceda_repair_clearance import check_planes


def chain(lines):
    shape = line_merge(MultiLineString([[(r["StartX"], r["StartY"]), (r["EndX"], r["EndY"])] for r in lines]))
    require(isinstance(shape, LineString) and shape.is_simple and not shape.is_closed and
            len(shape.coords) == len(lines)+1, "expected one unbranched path")
    return shape


def rf_path(state, net, inner, footprints, *, repaired=False):
    """Only cut an open chain rooted at the sole via under a surface launch pad."""
    require(net and inner >= 15, "invalid RF selection")

    def on_net(kind):
        return [r for r in state[kind] if r.get("Net") == net]

    pads, lines, vias = map(on_net, ("Pad", "Line", "Via"))
    require(not any(on_net(k) for k in ("Arc", "Fill", "Region", "Pour", "Polyline")), "other RF copper")
    require(len(pads) == 2 and all(p["Layer"] == 1 and not p["SpecialPad"]
            and p["Pad"][0] in ("ELLIPSE", "POLYGON") for p in pads), "expected two top SMD terminals")
    lands = []
    for p in pads:
        # Polygon SMD getters may synthesize a round hole. Check the owning library PAD.
        owner, = (c for c in state["Component"] if any(
            c["PrimitiveId"] + t["primitiveId"] == p["PrimitiveId"] for t in c.get("Pads", [])))
        key = p["PrimitiveId"].removeprefix(owner["PrimitiveId"])
        raw = footprints[owner["Footprint"]["uuid"], key]
        require(raw["hole"] is None and raw["layerId"] == p["Layer"] and not raw["specialPad"]
                and (p["Pad"][0] == "POLYGON" or not p["Hole"])
                and raw["defaultPad"]["padType"] == p["Pad"][0], "non-surface pad definition")
        shape, radius, uncertainty = pad(p)
        lands.append(shape.buffer(radius-uncertainty))
    require(lands[0].disjoint(lands[1]), "overlapping terminals")
    top = [r for r in lines if r["Layer"] == 1]
    branch = [r for r in lines if r["Layer"] == inner]
    require(len(lines) == len(top)+len(branch) and len({r["LineWidth"] for r in top}) == 1, "other routing")
    path = chain(top)
    starts = [p for p in lands if p.contains(Point(path.coords[0]))]
    ends = [p for p in lands if p.contains(Point(path.coords[-1]))]
    require(len(starts) == len(ends) == 1 and starts[0] is not ends[0], "missed RF land")
    result = dict(topMm=path.length*MIL, topLines=sorted(r["PrimitiveId"] for r in top))
    if repaired:
        require(not branch and not vias, "residual stub or via")
        return result
    via, = vias
    stub = chain(branch)
    center = Point(via["X"], via["Y"])
    require(via["ViaType"] == 0 and any(p.contains(center) for p in lands)
            and min(center.distance(Point(stub.coords[i])) for i in (0, -1)) < 1e-6
            and all(r["PrimitiveLock"] is False for r in [via, *branch]), "unverified RF branch")
    return dict(**result, removedMm=stub.length*MIL, via=via["PrimitiveId"],
                branch=sorted(r["PrimitiveId"] for r in branch))


def edge_move(snapshot, component_id, max_mil, *, disk=None, drills=None):
    """Move one rectangular SMD footprint away from one straight board edge."""
    state = snapshot["state"]
    component, = [c for c in state["Component"] if c["PrimitiveId"] == component_id]
    require(component["PrimitiveLock"] is False and 0 < max_mil < math.inf, "locked part or bad limit")
    ids = {component_id + p["primitiveId"] for p in component["Pads"]}
    pads = {r["PrimitiveId"]: r for r in state["Pad"] if r["PrimitiveId"] in ids}
    require(ids and ids == pads.keys() and all(p["Pad"][0] == "RECT" and p["Layer"] == 1 and not p["Hole"]
            and not p["SpecialPad"] and p["PrimitiveLock"] is False for p in pads.values()), "unsupported lands")
    outline, = (r for r in state["Polyline"] if r["Layer"] == 11)
    board = polygon(outline["Polygon"]["polygon"])
    rule, = [r for r in snapshot["rules"]["config"]["Spacing"]["Safe Spacing"].values() if r["isSetDefault"]]
    table = rule["tables"]["1"]
    require(rule["status"] == table["status"] == 1 and rule["unit"] == "mm" and
            rule["column"][1] == "SMD Pad", "inactive SMD clearance")
    gaps = {name: row[min(1, i)]/MIL for i, (name, row) in
            enumerate(zip(rule["row"], table["content"], strict=True))}
    distance = gaps["Board Outline"]
    dx = dy = 0
    for group in snapshot["drc"]:
        for category in group["list"]:
            for leaf in category["list"]:
                if leaf["errorObjType"] != "Board Outline to SMD Pad":
                    continue
                data = leaf["explanation"]["errData"]
                key = data["obj2"]
                require(data["obj1"] == outline["PrimitiveId"] and key in ids and data["layerIds"] == [1]
                        and abs(data["clearance"]*10-distance) < 1e-6, "unapproved board edge violation")
                shape = pad(pads[key])[0]
                a, b = nearest_points(board.boundary, shape.centroid)
                gap = shape.distance(board.boundary)
                require(board.contains(shape) and abs(gap-10*data["minDistance"]) < .15 and gap < distance,
                        "stale edge clearance")
                amount = math.ceil(distance-gap+.15)
                direction = (round((b.x-a.x)/a.distance(b)), round((b.y-a.y)/a.distance(b)))
                require(abs(direction[0])+abs(direction[1]) == 1, "oblique board edge")
                if amount > abs(dx)+abs(dy):
                    dx, dy = (d*amount for d in direction)
    require(0 < abs(dx)+abs(dy) <= max_mil, "no permitted move")
    copper = [Copper(r["PrimitiveId"], r["Net"], 1, "Track", LineString([
        (r["StartX"], r["StartY"]), (r["EndX"], r["EndY"])]), r["LineWidth"]/2)
        for r in state["Line"] if r["Layer"] == 1]
    if disk is not None:
        visible = {c.key for c in copper}
        for key, line in disk["LINE"].items():
            if line["layerId"] == 1 and key not in visible:
                axis = LineString([(line["startX"], line["startY"]), (line["endX"], line["endY"])])
                copper.append(Copper(key, line["netName"], 1, "Track", axis, line["width"]/2))
    for r in state["Pad"]:
        if r["PrimitiveId"] not in ids and r["Layer"] in (1, 12):
            kind = "TH Pad" if r["Layer"] == 12 else "SMD Pad"
            copper.append(Copper(r["PrimitiveId"], r["Net"], r["Layer"], kind, *pad(r)))
            if r["Layer"] == 12:
                require(r["Hole"][0] == "ROUND", "non-circular through hole")
                copper.append(Copper(r["PrimitiveId"], r["Net"], 12, "Hole", Point(r["X"], r["Y"]), r["Hole"][1]/2, .15))
    for r in state["Via"]:
        center = Point(r["X"], r["Y"])
        key = r["PrimitiveId"]
        copper.append(Copper(key, r["Net"], 12, "Via", center, r["Diameter"]/2))
        hole = (drills or {}).get(key, r["HoleDiameter"])
        copper.append(Copper(key, r["Net"], 12, "Hole", center, hole/2, .1))
    copper.extend(c for c in zones(state, expected=None) if c.layer == 1)
    tree = STRtree([c.geometry for c in copper])
    search = max(gaps.values()) + max(c.radius+c.uncertainty for c in copper) + max_mil + .15
    for r in pads.values():
        old = pad(r)[0]
        new = translate(old, dx, dy)
        require(board.contains(new) and board.boundary.distance(new) >= distance+.15, "edge still too close")
        for i in tree.query(new, predicate="dwithin", distance=search):
            c = copper[i]
            gap = new.distance(c.geometry)-c.radius
            if not r["Net"] or r["Net"] != c.net:
                require(gap >= gaps[c.kind]+.15+c.uncertainty, "new pad conflict")
            elif old.distance(c.geometry) <= c.radius:
                require(gap < -.15-c.uncertainty or new.intersects(c.geometry), "lost pad contact")
    return [dx, dy]


def request(board, reopened, pairs, layer, move=None, feedback=None):
    snap = json.loads(reopened)
    text = board.decode()
    disk, footprints = _records(text)
    routes = plan(snap, text)
    patches = routes["replacements"]
    changes = dict(drills=routes["drills"], moves={}, removeLines=list(patches), removeVias=[])
    if move:
        component, bound = move
        changes["moves"][component] = edge_move(snap, component, float(bound), disk=disk, drills=changes["drills"])
    rf = {}
    for pair in pairs:
        for net in pair:
            require(net not in rf, "duplicate RF net")
            path = rf_path(snap["state"], net, layer, footprints)
            for kind, selection in (("LINE", path["topLines"]+path["branch"]), ("VIA", [path["via"]])):
                actual = {k for k, r in disk[kind].items() if r.get("netName") == net}
                require(set(selection) == actual, "hidden RF copper")
            changes["removeLines"].extend(path["branch"])
            changes["removeVias"].append(path["via"])
            rf[net] = path
    lines = [line for patch in patches.values() for line in patch]
    require(lines and snap["rats"] == dict(items=[], total=0, hasMore=False), "expected connected baseline and local reroute")
    result = dict(board=hashlib.sha256(board).hexdigest(), snapshot=hashlib.sha256(reopened).hexdigest(),
                pcb=disk["PCB"]["uuid"], changes=changes, plan=dict(unit="mil", lines=lines, vias=[]),
                rf=rf, inner=layer)
    copper = records(text)
    if feedback is not None:
        prior = json.loads(feedback)
        require(records(prior["source"])["PCB"]["uuid"] == result["pcb"] and
                prior["layers"] == snap["layers"] and prior["rules"] == snap["rules"], "wrong preflight")
        changes["antipads"] = clearance_cuts(copper, changes["drills"], prior)
        result["feedback"] = hashlib.sha256(feedback).hexdigest()
    if changes["drills"] and copper["POUR"]:
        check_planes(copper, changes, snap["rules"]["config"])
    return result


def verify_rf(board, reopened, reviewed):
    """Confirm retained terminal paths and the absence of both planar and barrel stubs."""
    snap = json.loads(reopened)
    disk, footprints = _records(board.decode())
    require(disk["PCB"]["uuid"] == reviewed["pcb"], "different saved PCB")
    retained = {}
    for net, old in reviewed["rf"].items():
        path = rf_path(snap["state"], net, reviewed["inner"], footprints, repaired=True)
        require(path["topLines"] == old["topLines"] and abs(path["topMm"]-old["topMm"]) < 1e-8,
                "changed launch path")
        require({key for key, r in disk["LINE"].items() if r["netName"] == net} == set(path["topLines"])
                and not any(r["netName"] == net for r in disk["VIA"].values()), "unexpected saved copper")
        retained[net] = path["topMm"]
    return retained


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("saved", "reopened", "out"):
        parser.add_argument("--"+arg, required=True, type=Path)
    parser.add_argument("--pair", action="append", nargs=2, default=[], metavar=("P", "N"))
    parser.add_argument("--inner", type=int, required=True, help="editor ID of the open branch layer")
    parser.add_argument("--move", nargs=2, metavar=("COMPONENT_ID", "LIMIT_MIL"))
    parser.add_argument("--feedback", type=Path, help="prepared copy snapshot with hole-to-fill violations")
    args = parser.parse_args()
    data = request(args.saved.read_bytes(), args.reopened.read_bytes(), args.pair, args.inner, args.move,
                   args.feedback.read_bytes() if args.feedback else None)
    raw = json.dumps(data, allow_nan=False, indent=2, sort_keys=True).encode()
    with args.out.open("xb") as output:
        output.write(raw)
    print(hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
