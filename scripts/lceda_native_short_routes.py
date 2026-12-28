"""Combine the RFSoC DFE escape with reviewed repairs for the 25 v5 airwires.

Coordinates are LCEDA mil. Only the two outer layers receive new tracks.
No pour, via or existing trace is edited here. The four SSMP connections
retain open inner-layer stubs and require a separate RF redesign.
"""

import argparse
import hashlib
import json
import math
from collections import deque
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from shapely import LineString, Point, Polygon, STRtree, box
from shapely.affinity import rotate

if __package__:
    from .lceda_coupon_sim import require
    from .lceda_native_sim_geometry import MIL, XA, N, P, path_points, records, stackup
else:
    from lceda_coupon_sim import require
    from lceda_native_sim_geometry import MIL, XA, N, P, path_points, records, stackup


def repairs():
    """Reviewed bends from the v5 snapshot. L1, L2 and L18 denote editor layer IDs."""
    yield "U10.11 U10.10", "pmbus_scl", 1, 6, [(-718.108, -2665.16), (-718.108, -2639.57)]
    yield "U1.5 U1.6", "pmbus_scl", 1, 6, [(-652.0048, -4659.2158), (-652.0048, -4633.6253)]
    yield "L1 U9.E26", "mio35_uart_tx", 1, 6, [(-784.998, -319.33), (-766.2191, -300.5511)]

    # Two GND branches meet at C49's existing via. U4.41 already joins U4.65.
    for pins, path in [
        ("C49.2 via", [(-2091.418, -944.69), (-2063.848, -944.69), (-2061.888, -946.65)]),
        ("C53.2 L2", [(-2125.868, -1155.31), (-2100.8729, -1130.3149), (-2099.683, -1130.3149)]),
        ("C60.2 via", [(-2074.688, -1138.58), (-2074.688, -1145.47), (-2052.048, -1168.11)]),
        ("L2 C54.2", [(-2260.3129, -1130.7087), (-2235.7116, -1155.31), (-2229.208, -1155.31)]),
        ("L2 C59.2", [(-2099.683, -969.685), (-2074.688, -994.68), (-2074.688, -1000.79)]),
        ("L2 C51.2", [(-2099.683, -1023.2283), (-2074.688, -1048.2233), (-2074.688, -1059.84)]),
        ("C46.2 L2", [(-2248.898, -944.69), (-2223.9029, -969.6851), (-2206.7696, -969.6851)]),
        ("L2 L2", [(-2206.7696, -1130.315), (-2153.2263, -1130.315)]),
        ("L2 U4.65", [(-2206.7696, -969.685), (-2099.683, -969.685)]),
    ]:
        yield pins, "GND", 2, 12, path
    yield "C51.2 U4.41", "GND", 1, 10, [(-2082, -953), (-2068.238, -953), (-2061.888, -946.65)]

    yield "via U9.C9", "VCC_3.3V", 2, 9, [(21., -419.), (-1., -397.), (-79., -397.), (-97., -379.)]
    for pins, y, bend in [
        ("L11.2 L12.2", 3240., 3159.), ("L4.2 L1.2", 4923., 4843.), ("L7.2 L8.2", 4362., 4281.),
        ("L2.2 L3.2", 5484., 5403.), ("L6.2 L5.2", 3801., 3720.),
    ]:
        yield pins, "VCC_3.3V", 2, 9, [(-2959., y), (-2992., y-33), (-2992., bend), (-3018., bend-26),
                                       (-3018., y-163), (-3036., y-181)]
    yield "L10.2 L9.2", "VCC_3.3V", 2, 9, [(-2955., 2680.), (-2993., 2642.), (-2993., 2606.),
                                            (-3020., 2579.), (-3020., 2528.), (-3046., 2502.)]
    yield "via J1.5", "VCC_PSM_3.3V", 2, 10, [(-825., -5630.), (-810., -5645.), (-782., -5645.),
                                              (-616., -5811.), (-482., -5811.), (-443., -5850.)]

    # The polygonal SSMP lands are SMD. Reach the existing BGA vias on top.
    yield "L18 J13.1", "/fpga___ADCs/SSMP_ADC_CONN_N", 1, 3.1, [
        (418, 1530), (402, 1530), (171, 1299.), (171, 1235), (155, 1219.), (26, 1219.),
        (-74.25, 1118.75), (-74.25, 481), (-57.25, 464.), (83, 464.), (100, 447.)]
    yield "L18 J9.1", "/fpga___ADCs/SSMP_ADC_CONN_P", 1, 3.1, [
        (232, 1530), (244, 1518.), (244, 1511), (190, 1457.), (-64.205, 1457.),
        (-81, 1440.205), (-81, 448), (-64, 431.), (45, 431.), (61, 447.)]
    yield "L18 J15.1", "/fpga___DACs/SSMP_DAC_CONN_N", 1, 3.1, [
        (418, -950), (366.787, -950), (158, -741.213), (158, -20), (140, -2.), (116, -2.), (100, 14.)]
    yield "L18 J14.1", "/fpga___DACs/SSMP_DAC_CONN_P", 1, 3.1, [
        (232, -950), (244, -938.), (244, -932), (106, -794.), (92, -794.), (58, -760.), (58, -566),
        (78, -546.), (78, -334), (62, -318.), (54, -318.), (38, -302.), (38, -294), (22, -278.),
        (14, -278.), (4, -268.), (4, -18), (20, -2.), (44, -2.), (60, 14.)]


def proposed(escape):
    require(escape["unit"] == "mil" and not escape["vias"] and len(escape["lines"]) == 9
            and {r["net"] for r in escape["lines"]} == {P, N, XA}, "wrong PLL/XA escape")
    lines = list(escape["lines"])
    for _, net, layer, width, path in repairs():
        lines.extend(dict(net=net, layer=layer, width=width, x1=x, y1=y, x2=u, y2=v)
                     for (x, y), (u, v) in zip(path, path[1:]))
    return dict(unit="mil", lines=lines, vias=[])


@dataclass(frozen=True)
class Copper:
    key: str
    net: str
    layer: int
    kind: str
    geometry: object
    radius: float = 0
    uncertainty: float = 0


def polygon(path):
    xy = [v for v in path if v != "L"]
    region = Polygon(list(zip(xy[::2], xy[1::2], strict=True)))
    require(region.is_valid and region.area > 0, "invalid pad or outline")
    return region


def pad(row):
    """Getter values for regular pads are rounded to 0.1 mil. Bound corners by the rectangle."""
    x, y, shape = row["X"], row["Y"], row["Pad"]
    if shape[0] == "POLYGON":
        return polygon(shape[1]), 0, .002
    kind, w, h = shape[:3]
    require(kind in ("RECT", "OVAL") or (kind == "ELLIPSE" and w == h), "unsupported pad")
    for _, _, special in row["SpecialPad"]:
        require(kind == "RECT" and special[0] in ("RECT", "ELLIPSE") and special[1:3] == [w, h], "unbounded pad stack")
    radius = 0 if kind == "RECT" else min(w, h)/2
    a, b = w/2-radius, h/2-radius
    if a == b == 0:
        return Point(x, y), radius, .15
    geometry = LineString([(x-a, y-b), (x+a, y+b)]) if min(a, b) == 0 else box(x-a, y-b, x+a, y+b)
    return rotate(geometry, row["Rotation"], origin=(x, y)), radius, .15


def zones(state, *, expected=89):
    pours = {p["PrimitiveId"]: p for p in state["Pour"]}
    require((expected is None or len(pours) == expected) and len(pours) == len(state["Poured"])
            and pours.keys() == {p["PrimitiveId"] for p in state["Poured"]},
            "incomplete pours")
    for p in state["Poured"]:
        key, layer = p["PrimitiveId"], p["Layer"]
        require(layer == pours[key]["Layer"], "misplaced pour")
        if layer not in (1, 2):
            continue
        for fill in p["PourFills"]:
            rings = [path_points(a) for a in fill["path"]["complexPolygon"]]
            if fill["fill"]:
                for r in rings:
                    require(math.dist(r[0], r[-1]) < 1e-8, "open pour")
                    r[-1] = r[0]
                geom = Polygon(rings[0], rings[1:])
                require(geom.is_valid, "invalid pour")
                yield Copper(key, pours[key]["Net"], layer, "Copper/Plane Zone", geom, 0, .03)
            if fill["lineWidth"] > 0:
                for ring in rings:
                    yield Copper(key, pours[key]["Net"], layer, "Copper/Plane Zone", LineString(ring), 5*fill["lineWidth"], .03)


def obstacles(state):
    require(not any(state[t] for t in ("Arc", "Fill", "Region")), "unsupported copper")
    removed = 0
    for r in state["Line"]:
        if r["Net"] in (P, N, XA):
            removed += 1
            continue
        yield Copper(r["PrimitiveId"], r["Net"], r["Layer"], "Track",
                     LineString([(r["StartX"], r["StartY"]), (r["EndX"], r["EndY"])]), r["LineWidth"]/2)
    require(removed == 10, "unexpected PLL/XA cut")
    for p in state["Pad"]:
        key, net, layer = p["PrimitiveId"], p["Net"], p["Layer"]
        require(layer in (1, 2, 12), "unsupported pad layer")
        yield Copper(key, net, layer, "TH Pad" if layer == 12 else "SMD Pad", *pad(p))
        if layer == 12:
            require(p["Hole"][0] == "ROUND", "unsupported hole")
            yield Copper(key, net, layer, "Hole", Point(p["X"], p["Y"]), p["Hole"][1]/2, .15)
    for p in state["Via"]:
        require(p["ViaType"] == 0, "unsupported via")
        center = Point(p["X"], p["Y"])
        for kind, field in (("Via", "Diameter"), ("Hole", "HoleDiameter")):
            yield Copper(p["PrimitiveId"], p["Net"], 12, kind, center, p[field]/2)
    yield from zones(state)


def track(index, row):
    dx, dy = abs(row["x1"]-row["x2"]), abs(row["y1"]-row["y2"])
    require(row["layer"] in (1, 2) and max(dx, dy) >= .1 and min(dx, dy, abs(dx-dy)) < 1e-8, "invalid segment")
    line = LineString([(row["x1"], row["y1"]), (row["x2"], row["y2"])])
    return Copper(f"new:{index}", row["net"], row["layer"], "Track", line, row["width"]/2)


def limits(config):
    safe = config["Spacing"]["Safe Spacing"]["copperThickness1oz"]
    tracks = config["Physics"]["Track"]["copperThickness1oz"]
    require(all(t["isSetDefault"] and t["unit"] == "mm" for t in (safe, tracks)) and safe["status"] == 1
            and safe["column"][0] == "Track" and tracks["form"]["status"] == 1, "unrecognized active rules")
    bounds = tracks["form"]["data"]["1"]
    minimum, maximum = bounds["minValue"]/MIL, bounds["maxValue"]/MIL
    require(3-1e-8 <= minimum <= maximum, "unexpected width range")
    spacing = {}
    for layer in (1, 2):
        require(safe["tables"][str(layer)]["status"] == 1, "inactive spacing table")
        content = safe["tables"][str(layer)]["content"]
        spacing[layer] = {k: row[0]/MIL for k, row in zip(safe["row"], content, strict=True)}
        for kind, floor in {"Track": 3.5, "Via": 3.5, "SMD Pad": 3.5, "TH Pad": 3.5, "Hole": 5,
                            "Board Outline": .5/MIL, "Copper/Plane Zone": .5/MIL}.items():
            require(spacing[layer][kind] >= floor-1e-8, "weakened layer clearance")
    return minimum, maximum, spacing


def clearances(existing, additions, bounds):
    """Test round-ended segments against all relevant copper, including other additions."""
    minimum, maximum, spacing = bounds
    shapes = existing + additions
    tree = STRtree([s.geometry for s in shapes])
    radius = max(s.radius+s.uncertainty for s in shapes) + max(max(v.values()) for v in spacing.values())
    search = 200  # Beyond this margin even the widest obstacle cannot be the reported nearest.
    checks = []
    for a in additions:
        require(minimum <= 2*a.radius <= maximum, "illegal width")
        nearest = math.inf
        for i in tree.query(a.geometry, predicate="dwithin", distance=radius+a.radius+search):
            s = shapes[i]
            if s.net == a.net or s.layer not in (12, a.layer):
                continue
            gap = a.geometry.distance(s.geometry)-a.radius-s.radius-s.uncertainty
            required = spacing[a.layer][s.kind]
            margin = gap-required
            require(margin >= 0, f"{a.key} violates {s.kind} {s.key} by {-margin:g} mil")
            if margin < nearest:
                nearest = margin
                check = dict(key=a.key, net=a.net, lengthMil=a.geometry.length, obstacle=s.key, kind=s.kind,
                             gapMil=gap, requiredMil=required, marginMil=margin)
        require(nearest <= search, "no local clearance reference")
        checks.append(check)
    return checks


def connections(items, inactive):
    """Find physical paths without relying on zones or unconnected inner via rings."""
    holes = {s.key: s for s in items if s.kind == "Hole"}
    conductors = [s for s in items if s.kind in ("Track", "Via", "SMD Pad", "TH Pad")]
    by_id = {s.key: s for s in conductors}
    require(len(by_id) == len(conductors), "duplicate copper ID")
    tree = STRtree([s.geometry for s in conductors])
    radius = max(s.radius for s in conductors)

    @cache
    def body(key):
        s = by_id[key]
        geometry = s.geometry.buffer(s.radius-s.uncertainty)
        if key in holes:
            drill = holes[key]
            geometry = geometry.difference(drill.geometry.buffer(drill.radius+drill.uncertainty))
        return geometry

    def path(start, end):
        queue = deque([[start]])
        seen = {start}
        while queue:
            route = queue.popleft()
            a = by_id[route[-1]]
            for i in tree.query(a.geometry, predicate="dwithin", distance=a.radius+radius):
                b = conductors[i]
                if b.key in seen or a.net != b.net or (12 not in (a.layer, b.layer) and a.layer != b.layer):
                    continue
                if a.layer in inactive.get(b.key, ()) or b.layer in inactive.get(a.key, ()):
                    continue
                if not body(a.key).intersects(body(b.key)):
                    continue
                if b.key == end:
                    return [*route, end]
                seen.add(b.key)
                queue.append([*route, b.key])
        raise ValueError(f"unbridged airwire {start} to {end}")

    return path


def check_airwires(snapshot, copper, inactive):
    rats, state = snapshot["rats"], snapshot["state"]
    require(not rats["hasMore"] and rats["total"] == len(rats["items"]) == 25, "wrong RFSoC airwire inventory")
    refs = {p["PrimitiveId"]: p["Designator"] for p in state["Component"]}
    labels = {p["PrimitiveId"]: refs.get(p["PrimitiveId"][:16], "?") + "." + p["PadNumber"] for p in state["Pad"]}
    labels.update({p["PrimitiveId"]: "via" for p in state["Via"]})
    labels.update({p["PrimitiveId"]: f"L{p['Layer']}" for p in state["Line"]})
    expected = {tuple(sorted(pins.split())): net for pins, net, *_ in repairs()}
    # Rectangular overestimates and special pad stacks serve only as exclusion
    # bounds. Only known simple lands at the airwire ends enter this graph.
    endpoints = {r[k] for r in rats["items"] for k in ("startId", "endId")}
    for p in state["Pad"]:
        if p["PrimitiveId"] in endpoints:
            require(not p["SpecialPad"] and (p["Pad"][0] != "RECT" or p["Pad"][3] == 0), "unsupported contact pad")
    graph = [s for s in copper if s.kind not in ("SMD Pad", "TH Pad") or s.key in endpoints]
    find = connections(graph, inactive)
    nets = {s.key: s.net for s in graph}
    result = []
    for r in rats["items"]:
        a, b = r["startId"], r["endId"]
        pins = tuple(sorted((labels[a], labels[b])))
        require(expected.pop(pins, None) == nets[a] == nets[b] and r["net"] == nets[a].upper(), "unexpected airwire")
        path = find(a, b)
        require(any(k.startswith("new:") for k in path), "already joined endpoints")
        result.append(dict(airwire=r["primitiveId"], pins=pins, net=nets[a], path=path))
    require(not expected, "missing airwire")
    return result


def audit(snapshot, disk, plan):
    state = snapshot["state"]
    source = records(snapshot["source"])
    stackup(records(disk)["LAYER_PHYS"], source["LAYER_PHYS"])
    require(source["PCB"]["uuid"] == "efc25ad5bd24151c" and len(state["Component"]) == 930
            and len(state["Pad"]) == 6368 and len(state["Via"]) == 5356 and len(state["Line"]) == 28470, "wrong RFSoC copy")
    for kind in ("Line", "Via", "Poured"):
        require(source[kind.upper()].keys() == {p["PrimitiveId"] for p in state[kind]}, "incomplete getter inventory")
    outline, = state["Polyline"]
    require(outline["Layer"] == 11, "wrong outline")
    area = polygon(outline["Polygon"]["polygon"])
    additions = [track(i, r) for i, r in enumerate(plan["lines"])]
    require(all(area.contains(s.geometry) for s in additions), "segment outside board")
    existing = list(obstacles(state))
    existing.append(Copper(outline["PrimitiveId"], "", 12, "Board Outline", area.boundary, outline["LineWidth"]/2, .002))
    checks = clearances(existing, additions, limits(snapshot["rules"]["config"]))
    inactive = {k: v["unusedInnerLayers"] for k, v in source["VIA"].items()}
    paths = check_airwires(snapshot, existing + additions, inactive)
    return dict(airwires=paths, checks=checks, minMarginMil=min(c["marginMil"] for c in checks),
                scope="Outer-layer additions only. Four SSMP inner traces remain open stubs. Host DRC and RF review required.")


def main():
    if __package__:
        from .lceda_rfsoc_route_plan import generate
    else:
        from lceda_rfsoc_route_plan import generate

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "cut_proof", "escape_dir", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    exported = (args.run / "evidence/snapshot.json").read_bytes()
    snapshot = json.loads(exported)
    board = (args.run / "project/pcb/RFSoC.epcb2").read_bytes().decode()
    prepared, escape, proof = generate(snapshot, board, json.loads(args.cut_proof.read_bytes()))
    proof.update(snapshotSha256=hashlib.sha256(exported).hexdigest(), fullSha256=hashlib.sha256(board.encode()).hexdigest())
    require((args.escape_dir / "project/pcb/RFSoC.epcb2").read_bytes() == prepared.encode()
            and json.loads((args.escape_dir / "proof.json").read_bytes()) == proof
            and json.loads((args.escape_dir / "plan.json").read_bytes()) == escape, "escape or prepared board differs")
    plan = proposed(escape)
    report = audit(snapshot, board, plan)
    data = (json.dumps(plan, indent=2)+"\n").encode()
    report.update(snapshotSha256=proof["snapshotSha256"], fullSha256=proof["fullSha256"],
                  preparedSha256=proof["preparedSha256"], planSha256=hashlib.sha256(data).hexdigest())
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (args.output / "plan.json").write_bytes(data)
    (args.output / "audit.json").write_text(json.dumps(report, indent=2)+"\n")
    print(f"{len(report['airwires'])} airwires, {len(report['checks'])} segments, minimum clearance margin {report['minMarginMil']:.4g} mil")


if __name__ == "__main__":
    main()
