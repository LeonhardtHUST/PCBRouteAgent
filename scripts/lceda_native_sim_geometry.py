"""Read RFSoC DFE terminals and copper from a saved PCB and a second editor export."""

import cmath
import json
import math
from collections import Counter, defaultdict

if __package__:
    from .lceda_coupon_sim import require
    from .lceda_ladder import _check_graph
else:
    from lceda_coupon_sim import require
    from lceda_ladder import _check_graph


# bpm_dfe.kicad_pcb at 1d2a388. Pad centres are in KiCad mm (+Y down).
BOARD = "9b35377a3fe57ae93daa9bceebd7369e0743818275aa13d17aa2d7fd660be98b"
P, N = "/clk_gen/pll_out0_p", "/clk_gen/pll_out0_n"
XA, VIN = "Net-(U4-XA)", "VIN_12V"
PINS = {
    P: {"U4.24": (-55.621948, 31.12), "C199.1": (-55.24698, 33.344866)},
    N: {"U4.23": (-56.121948, 31.12), "C200.1": (-56.496914, 33.344866)},
    XA: {"U4.8": (-59.821948, 26.42), "X1.1": (-62.399948, 25.82)},
    VIN: {"J12.2": (-95.076974, 134.929118), "R234.2": (-91.820948, 128.9558), "R2.1": (-94.995948, 129.032)},
}
MIL = 0.0254


def records(text):
    """Keep active PCB rows only. Footprint definitions also contain LINEs."""
    rows = defaultdict(dict)
    active = False
    for raw in text.splitlines():
        head, body = raw.removesuffix("|").split("||", 1)
        header = json.loads(head)
        kind = header["type"]
        if kind == "DOCHEAD":
            doc = json.loads(body)
            active = doc["docType"] == "PCB"
            if active:
                require(not rows["PCB"], "multiple PCBs")
                rows["PCB"]["uuid"] = doc["uuid"]
        elif active and kind in {"LAYER_PHYS", "ATTR", "PAD_NET", "LINE", "ARC", "VIA", "POUR", "POURED", "COMPONENT"}:
            key = header["id"]
            if kind in {"LAYER_PHYS", "POURED"}:
                tag, key = json.loads(key)
                require(tag == kind, "wrong keyed record")
            if body:
                rows[kind][key] = json.loads(body)
            else:
                rows[kind].pop(key, None)
    require(rows["PCB"], "no active PCB")
    return rows


def stackup(saved, live):
    """Check layer order, dielectric data and disk-to-export serialization precision."""
    copper = [1, *range(15, 33), 2]
    ids = [i for pair in zip(copper[:-1], range(361, 380), strict=True) for i in pair] + [2]
    order = [live[i]["zIndex"] for i in ids]
    require(order == sorted(set(order)), "wrong layer order")
    for i in [5, *ids]:
        a, b = saved[i], live[i]
        require(a["zIndex"] == b["zIndex"] and abs(a["thickness"] - b["thickness"]) <= .000500001
                and b["thickness"] > 0 and all((a.get(k) or 0) == (b.get(k) or 0) for k in ("permittivity", "lossTangent")),
                "disk and editor stack differ")
    for i, mm in ((5, .010), (1, .042672), (361, .09652), (15, .017272)):
        require(abs(saved[i]["thickness"] * MIL - mm) <= .000013, "not the RFSoC DFE L1/L2 stack")
    sub, mask = live[361], live[5]
    require(sub["permittivity"] == 3.75 and sub["lossTangent"] == .02, "changed substrate")
    return dict(height_mm=sub["thickness"] * MIL, thickness_mm=live[1]["thickness"] * MIL,
                ground_mm=live[15]["thickness"] * MIL, dk=sub["permittivity"], df=sub["lossTangent"],
                mask_mm=mask["thickness"] * MIL, mask_dk=mask.get("permittivity") or 3.5,
                mask_df=mask.get("lossTangent") or .02, rho=1.724e-8)


def terminals(rows):
    refs = {a["parentId"]: a["value"] for a in rows["ATTR"].values() if a.get("key") == "Designator"}
    result = {}
    for key, record in rows["PAD_NET"].items():
        _, component, number, pad = json.loads(key)
        if record["padNet"] in PINS or refs.get(component) in ("R234", "R235"):
            pin = refs[component] + "." + number
            require(pin not in result and rows["COMPONENT"][component]["layerId"] == 1, "ambiguous terminal")
            result[pin] = (record["padNet"], component + pad)
    expected = {pin: net for net in PINS for pin in PINS[net]}
    expected.update({"R234.1": "Net-(U42-V7)", "R235.2": "Net-(U42-V7)", "R235.1": "GND"})
    require({pin: row[0] for pin, row in result.items()} == expected, "changed RFSoC pins or VIN divider")
    return result


def tracks(rows):
    require(not any(r.get("netName") in PINS for k in ("ARC", "VIA", "POUR") for r in rows[k].values()),
            "unsupported target via, arc or pour")
    return {key: (r["netName"], r["layerId"], r["width"], r["startX"], r["startY"], r["endX"], r["endY"])
            for key, r in rows["LINE"].items() if r.get("netName") in PINS}


def checked_tracks(disk, export, observed):
    """4.1.128 exports LINE values to 0.0001 mil. Getters retain disk precision."""
    require(disk.keys() == export.keys() == observed.keys(), "different trace IDs")
    for key, row in disk.items():
        for source, tolerance in ((export, .000050001), (observed, 1e-8)):
            require(row[:2] == source[key][:2] and all(abs(a-b) <= tolerance for a, b in
                    zip(row[2:], source[key][2:], strict=True)), "different trace geometry")
    return disk


def network(net, traces, pads=None):
    """Require a simple top-layer route tree. Graph node coordinates use editor mil."""
    rows = {k: v for k, v in traces.items() if v[0] == net}
    require(rows and all(r[1] == 1 for r in rows.values()), f"{net}: missing or off-layer copper")
    widths = {r[2] for r in rows.values()}
    require(len(widths) == 1 and 0 < min(widths) < math.inf, f"{net}: invalid or mixed width")
    nodes, edges = {}, []
    for row in rows.values():
        a, b = row[3:5], row[5:7]
        edges.append((nodes.setdefault(a, len(nodes)), nodes.setdefault(b, len(nodes)), math.dist(a, b) * MIL / 1000))
    degree = Counter(n for i, j, _ in edges for n in (i, j))
    ports, offsets = [], {}
    for pin, (x, y) in PINS[net].items():
        matches = [i for point, i in nodes.items() if math.dist(point, (x / MIL, -y / MIL)) < .01]
        # The original U4 escapes end 0.275 mm from the pad centre. Use
        # the actual track endpoint and verify contact on the reopened pad.
        if not matches and pads is not None and pin.startswith("U4."):
            pad = pads[pin]
            shape, w, h, radius = pad["Pad"]
            require(shape == "RECT" and radius == pad["Rotation"] == 0, "unsupported U4 pad")
            matches = [i for (a, b), i in nodes.items() if degree[i] == 1 and
                       abs(a - pad["X"]) < w/2 - .1 and abs(b - pad["Y"]) < h/2 - .1]
        require(len(matches) == 1, f"{pin}: no unambiguous pad connection")
        ports.append(matches[0])
        offsets[pin] = math.dist(list(nodes)[matches[0]], (x / MIL, -y / MIL)) * MIL
    _check_graph(edges, ports)
    require(len(ports) == len(set(ports)) and len(edges) == len(nodes) - 1
            and {n for n, k in degree.items() if k == 1} <= set(ports), f"{net}: loop or stub")
    return dict(pins=list(PINS[net]), ports=ports, pinOffsetMm=offsets, ids=list(rows), pointsMil=list(nodes), edgesM=edges,
                lengthMm=sum(e[2] for e in edges) * 1000, widthMm=widths.pop() * MIL)


def path_points(path):
    """POURED stores coordinates in 10 mil units and signed arc angles in degrees."""
    start = complex(*path[:2])
    points = [start]
    i = 2
    while i < len(path):
        if path[i] in ("ARC", "CARC"):
            angle = math.radians(path[i + 1])
            end = complex(*path[i+2:i+4])
            require(start != end and 0 < abs(angle) < 2 * math.pi, "invalid pour arc")
            center = (start + end) / 2 + .5j * (end - start) / math.tan(angle / 2)
            # Bound sagitta to 0.02 mil, and use at least two chords per arc.
            step = 2 * math.acos(1 - min(1, .002 / abs(start - center)))
            count = max(2, math.ceil(abs(angle) / step))
            points.extend(center + (start - center) * cmath.exp(1j * angle * j / count) for j in range(1, count))
            i += 4
        else:
            i += int(path[i] == "L")
            require(i + 1 < len(path), "incomplete pour edge")
            end = complex(*path[i:i+2])
            i += 2
        points.append(end)
        start = end
    return [(p.real * 10, p.imag * 10) for p in points]


def ground(rows):
    """Use actual L2 GND fills, including cutouts and thermal spokes, never their outlines."""
    from shapely import LineString, Polygon, union_all

    shapes = []
    for key, pour in rows["POUR"].items():
        if pour["netName"] != "GND" or pour["layerId"] != 15:
            continue
        require(key in rows["POURED"], "missing reopened GND fill")
        for fill in rows["POURED"][key]["pourFill"]:
            rings = [path_points(path) for path in fill["path"]]
            if fill["fill"]:
                for ring in rings:
                    require(math.dist(ring[0], ring[-1]) < 1e-9, "open GND ring")
                    ring[-1] = ring[0]
                polygon = Polygon(rings[0], rings[1:])
                require(polygon.is_valid, "invalid GND fill")
                shapes.append(polygon)
            if fill["strokeWidth"] > 0:
                shapes.extend(LineString(r).buffer(5 * fill["strokeWidth"]) for r in rings)
    require(shapes, "no reopened GND reference")
    return union_all(shapes)


def projection(route, plane):
    """Length where the trace centre or its entire width projects onto L2 GND."""
    from shapely import LineString

    radius = route["widthMm"] / (2 * MIL)
    points = route["pointsMil"]
    lines = [LineString([points[i], points[j]]) for i, j, _ in route["edgesM"]]
    region = plane.intersection(LineString(points).envelope.buffer(radius * 2 + 1))
    inner = region.buffer(-radius)
    center = sum(l.intersection(region).length for l in lines) * MIL
    full = sum(l.intersection(inner).length for l in lines) * MIL
    return dict(centerCoveredMm=center, widthCoveredMm=full, widthUncoveredMm=max(0., route["lengthMm"] - full))


def extract(saved, reopened):
    disk, live = records(saved), records(reopened["source"])
    require(disk["PCB"] == live["PCB"] == {"uuid": "efc25ad5bd24151c"}
            and len(live["COMPONENT"]) == len(disk["COMPONENT"]) == 930, "PCB identity mismatch")
    stack = stackup(disk["LAYER_PHYS"], live["LAYER_PHYS"])
    pins = terminals(live)
    require(pins == terminals(disk), "terminal mismatch")
    state = reopened["state"]
    observed = {r["PrimitiveId"]: (r["Net"], r["Layer"], r["LineWidth"], r["StartX"], r["StartY"], r["EndX"], r["EndY"])
                for r in state["Line"] if r["Net"] in PINS}
    lines = checked_tracks(tracks(disk), tracks(live), observed)
    pads = {p["PrimitiveId"]: p for p in state["Pad"]}
    require(len(pads) == len(state["Pad"]), "duplicate editor pad")
    for net, positions in PINS.items():
        for pin, (x, y) in positions.items():
            pad = pads[pins[pin][1]]
            require(pad["Net"] == net and pad["Layer"] == (12 if pin == "J12.2" else 1)
                    and math.dist((pad["X"], pad["Y"]), (x / MIL, -y / MIL)) <= .072,
                    f"{pin}: changed source pad")
    plane = ground(live)
    saved_plane = ground(disk)
    require(plane.symmetric_difference(saved_plane).area * MIL**2 < 1e-6, "reopened GND copper changed")
    routes = {net: network(net, lines, {pin: pads[pins[pin][1]] for pin in PINS[net]}) for net in PINS}
    for route in routes.values():
        route["reference"] = projection(route, plane)
    return stack, routes, dict(pcb=live["PCB"]["uuid"], components=len(live["COMPONENT"]), sampledPads=len(pads),
                               gndL2AreaMm2=plane.area * MIL**2, mask=live["LAYER_PHYS"][5])
