"""Convert the pinned RFSoC DFE board to LCEDA Pro and prepare a reversible cut.

Run with runs/lceda/benchmarks/env/bin/python (sexpdata and shapely). The Blink
project supplies the editor's record formats only. No source fill is available.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
from collections import Counter
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "runs/lceda"
SOURCE = ROOT / "benchmarks/rfsoc"
TEMPLATE = ROOT / "scale-plan/blink20plain"
PCB_HASH = "9b35377a3fe57ae93daa9bceebd7369e0743818275aa13d17aa2d7fd660be98b"
PRO_HASH = "ab620ea0db8afd4cc75b2e0f79673d32eeb41609c42ff6ffbf40ad5198925546"
SHELL_HASH = "6a402c0ee17f496aa9e1812cacbd731098c7597a04eb48db264cf0c444cb974b"
PROJECT_HASH = "86f09eb6231e121489ee9f842a4bc84295b59e05917921a310985008fc868928"
COPPER = {"F.Cu": 1, **{f"In{i}.Cu": 14 + i for i in range(1, 19)}, "B.Cu": 2}
TARGETS = ("/clk_gen/pll_out0_p", "/clk_gen/pll_out0_n", "Net-(U4-XA)")
BOARD = "pcb/RFSoC.epcb2"
COMMON = dict(partitionId="", groupId=0, locked=False, zIndex=-1)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def frozen(path, expected):
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ValueError(f"source mismatch: {path}")
    return raw.decode()


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def uid(*parts):
    return digest(compact(parts).encode())[:16]


def nodes(parent, key):
    return [row for row in parent[1:] if isinstance(row, list) and row[0] == key]


def values(parent, key, *default):
    for row in parent[1:]:
        if isinstance(row, list) and row[0] == key:
            return row[1:]
    if default:
        return list(default)
    raise ValueError(f"missing {key} in {parent[0]}")


def value(parent, key, *default):
    return values(parent, key, *default)[0]


def mil(mm):
    return round(mm / 0.0254, 7)


def point(x, y):
    return mil(x), mil(-y)


def rotate(x, y, angle):
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return c * x - s * y, s * x + c * y


def at(row):
    x, y, *angle = values(row, "at")
    return x, y, angle[0] % 360 if angle else 0


def path(points):
    pts = [point(x, y) for x, y in points]
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    return [*pts[0], "L", *(n for p in pts[1:] for n in p)]


def polygon(row):
    pts, = nodes(row, "pts")
    return [p[1:] for p in nodes(pts, "xy")]


def arc_points(row):
    """Interpolate through three source points to a 1 µm chord tolerance."""
    a, b, c = [complex(*values(row, key)) for key in ("start", "mid", "end")]
    z = (c - a) / (b - a)
    origin = a + (b - a) * complex(0.5, (abs(z)**2 - z.real) / (2 * z.imag))
    radius = abs(a - origin)
    angles = [math.atan2(p.imag - origin.imag, p.real - origin.real) for p in (a, b, c)]
    result = [(a.real, a.imag)]
    for start, end, p in zip(angles, angles[1:], (b, c)):
        sweep = (end - start) % math.copysign(math.tau, z.imag)
        count = math.ceil(abs(sweep) / (2 * math.acos(1 - .001 / radius)))
        for i in range(1, count):
            angle = start + sweep * i / count
            result.append((origin.real + radius * math.cos(angle), origin.imag + radius * math.sin(angle)))
        result.append((p.real, p.imag))
    return result


def outline(board):
    edges = []
    for row in nodes(board, "gr_line") + nodes(board, "gr_arc"):
        if value(row, "layer") == "Edge.Cuts":
            edges.append(arc_points(row) if row[0] == "gr_arc" else [tuple(values(row, k)) for k in ("start", "end")])
    pts = edges.pop()
    while edges:
        matches = [e for e in edges if pts[-1] in (e[0], e[-1])]
        if len(matches) != 1:
            raise ValueError("ambiguous outline")
        edge, = matches
        edges.remove(edge)
        pts.extend(edge[1:] if edge[0] == pts[-1] else edge[-2::-1])
    if pts[-1] != pts[0]:
        raise ValueError("open outline")
    return path(pts)


def documents(text):
    docs = {}
    for raw in text.splitlines():
        head, data = raw.removesuffix("|").split("||", 1)
        header = json.loads(head)
        kind, key = header["type"], header.get("id")
        body = json.loads(data) if data else None
        if kind == "DOCHEAD":
            rows = {}
            if body["uuid"] in docs:
                raise ValueError("duplicate document")
            docs[body["uuid"]] = rows
        if (kind, key) in rows:
            raise ValueError("duplicate primitive")
        rows[kind, key] = body
    return docs


def apply_rule(rule, ctx, rules, default, zones):
    if rule == "SAFE":
        matrix = ctx["safeSpacing"][0]["content"]
        for i, row in enumerate(matrix):
            for j in range(len(row)):
                if 11 in (i, j):
                    row[j] = mil(rules["min_copper_edge_clearance"])
                elif i == 12:
                    row[j] = mil(rules["min_hole_clearance"])
                elif i <= 7:
                    row[j] = mil(rules["min_clearance"])
        # The editor uses one matrix per layer. Use the largest source
        # pour clearance where several zones share a layer.
        base, = ctx["safeSpacing"]
        ctx.update(isForAll="LAYERED", safeSpacing=[])
        for lid in COPPER.values():
            spacing = deepcopy(base)
            spacing["layerId"] = lid
            clearance = max((z["clearanceMm"] for z in zones if COPPER[z["layer"]] == lid),
                            default=rules["min_clearance"])
            spacing["content"][7] = [mil(clearance)] * 8
            ctx["safeSpacing"].append(spacing)
    if rule == "TRACK":
        ctx["track"]["content"][0].update(stroMin=mil(rules["min_track_width"]), stroDef=mil(default["track_width"]))
    if rule == "OTHER":
        ctx["holeClearance"] = mil(rules["min_hole_to_hole"])
    if rule == "RADIUS":
        ctx.update(minRadius=mil(rules["min_via_diameter"] / 2), minInner=mil(rules["min_through_hole_diameter"] / 2),
                   defRadius=mil(default["via_diameter"] / 2), defInner=mil(default["via_drill"] / 2))
    if rule == "AUTO_ROUTER":
        ctx["layers"] = [*COPPER.values(), 12]
    if rule == "COPPER":
        for k in ("sglPad", "mulPad"):
            ctx[k]["content"][0]["connType"] = "DIRECT"
    if rule == "SOLDER":
        ctx.update(padTopExpan=0, padBotExpan=0)


def board_settings(board, project, shell, zones):
    setup, = nodes(board, "setup")
    stackup, = nodes(setup, "stackup")
    layers = {row[1]: row for row in nodes(stackup, "layer")}
    mapping = {**COPPER, "F.Mask": 5, "B.Mask": 6, **{f"dielectric {i}": 360 + i for i in range(1, 20)}}
    if [name for name in layers if name.endswith(".Cu")] != list(COPPER):
        raise ValueError("expected native 20-layer stack")
    rules = project["board"]["design_settings"]["rules"]
    default, = project["net_settings"]["classes"]
    records = {k: v for k, v in shell.items() if k[0] in {
        "META", "CANVAS", "PRIMITIVE", "LAYER", "LAYER_PHYS", "RULE", "RULE_TEMPLATE",
        "SILK_OPTS", "D3_ATTRIBUTE", "PANELIZE", "ACTIVE_LAYER", "PREFERENCE"}}
    records["META", "META"].update(title="RFSoC", board=uid("board"))
    for name, lid in mapping.items():
        src = layers[name]
        phys = records["LAYER_PHYS", compact(["LAYER_PHYS", lid])]
        phys.update(thickness=mil(value(src, "thickness")), permittivity=value(src, "epsilon_r", None),
                    lossTangent=value(src, "loss_tangent", None), material=value(src, "material", None))
        if lid >= 361:
            phys["zIndex"] = 1001 + (lid - 361) * 2
    for (kind, key), body in records.items():
        if kind == "RULE" and body["ruleState"] == "DEFAULT":
            apply_rule(json.loads(key)[1], body["ruleContext"], rules, default, zones)
    records["PREFERENCE", "PREFERENCE"].update(lastTrackWidth=mil(default["track_width"]),
        lastViaDiameter=mil(default["via_diameter"]), lastViaInnerDiameter=mil(default["via_drill"]))
    return records


def pad_body(p, fp_angle, bottom):
    x, y, orient = at(p)
    angle = ((orient - fp_angle) * (-1 if bottom else 1)) % 360
    w, h = values(p, "size")
    drill = value(p, "drill", None)
    shape = dict(padType="ELLIPSE" if p[3] == "circle" else "OVAL" if p[3] == "oval" else "RECT",
                 width=mil(w), height=mil(h))
    if p[3] in ("rect", "roundrect"):
        # LCEDA takes the percentage of half the short side. KiCad stores
        # the fraction of the full short side.
        shape["radius"] = round(200 * value(p, "roundrect_rratio", 0), 8)
    if p[3] == "custom":
        primitives, = nodes(p, "primitives")
        poly, = nodes(primitives, "gr_poly")
        # LCEDA stores a polygon in the footprint frame, including its offset.
        pts = [rotate(u, -v, angle) for u, v in polygon(poly)]
        shape = dict(padType="POLYGON", path=path([(x + u, y - v) for u, v in pts]))
        angle = 0
    cx, cy = point(x, -y if bottom else y)
    hole = dict(holeType="ROUND", width=mil(drill), height=mil(drill)) if drill else None
    mask = mil(value(p, "solder_mask_margin", 0))
    layers = values(p, "layers")
    body = dict(groupId=0, netName="", layerId=12 if hole else 1, num=p[1], centerX=cx, centerY=cy,
                padAngle=angle, hole=hole, defaultPad=shape, specialPad=[], padOffsetX=0, padOffsetY=0,
                relativeAngle=0, plated=True, padType="NORMAL", topSolderExpansion=mask if any(
                    s.endswith(".Mask") for s in layers) else -1000,
                bottomSolderExpansion=mask if "*.Mask" in layers else -1000,
                topPasteExpansion=0 if any(s.endswith(".Paste") for s in layers) else -1000,
                bottomPasteExpansion=-1000, locked=False, zIndex=-1, connectMode=None, spokeSpace=None,
                spokeWidth=None, spokeAngle=None, padLen=0)
    if value(p, "zone_connect", None) == 1:
        body.update(connectMode="DIVERGENCE", spokeSpace=mil(value(p, "thermal_gap")),
                    spokeWidth=mil(value(p, "thermal_bridge_width")), spokeAngle=value(p, "thermal_bridge_angle", 0))
    if value(p, "remove_unused_layers", "no") == "yes":
        connected = {COPPER[layer] for layer in values(p, "zone_layer_connections")}
        body["unusedInnerLayers"] = sorted(set(range(15, 33)) - connected)
    if nodes(p, "padstack"):
        stack, = nodes(p, "padstack")
        inner, back = nodes(stack, "layer")
        if values(inner, "size") != [0, 0] or back[1] != "B.Cu" or value(back, "shape") != "circle":
            raise ValueError("unsupported layer-specific pad")
        bw, bh = values(back, "size")
        body.update(unusedInnerLayers=list(range(15, 33)), specialPad=[
            dict(startLayer=2, endLayer=2, pad=dict(padType="ELLIPSE", width=mil(bw), height=mil(bh)))])
    return body


def thermal_land(fp):
    """Merge the four tangent tabs of U22/U53 with their own pin 11 land."""
    from shapely import box, union_all

    if fp[1] != "my-footprints:TPS51200DRCT_DRC0010J":
        return {}
    rectangles = {}
    for i, pad in enumerate(nodes(fp, "pad"), 1):
        if pad[1] != "11" or pad[2] != "smd":
            continue
        x, y, angle = at(pad)
        if (pad[3] != "rect" or value(pad, "net") != "GND" or angle % 180
                or values(pad, "layers") != ["F.Cu", "F.Mask"]):
            raise ValueError("incompatible pin 11 thermal pad")
        w, h = values(pad, "size")
        rectangles[i] = box(x-w/2, y-h/2, x+w/2, y+h/2)
    union = union_all(list(rectangles.values()), grid_size=1e-6)
    if len(rectangles) != 5 or union.geom_type != "Polygon" or union.interiors or not math.isclose(union.area, 4.46):
        raise ValueError("thermal land union mismatch")
    center = max(rectangles, key=lambda k: rectangles[k].area)
    return dict(center=center, parts=list(rectangles), path=path(list(union.exterior.coords)))


def place(fp, shell, records, libraries):
    name = fp[1].split(":")[-1]
    properties = {p[1]: p[2] for p in nodes(fp, "property")}
    ref = properties["Reference"]
    cid = uid(value(fp, "uuid"))
    x, y, angle = at(fp)
    bottom = value(fp, "layer") == "B.Cu"
    elements, pins = {}, {}
    land = thermal_land(fp)
    for i, p in enumerate(nodes(fp, "pad"), 1):
        key = f"e{i}"
        body = pad_body(p, angle, bottom)
        if land and i in land["parts"]:
            if i != land["center"]:
                continue
            body["defaultPad"] = dict(padType="POLYGON", path=land["path"])
        if p[2] == "np_thru_hole":
            dx, dy = rotate(body["centerX"], body["centerY"], angle)
            d = body["hole"]["width"]
            body.update(partitionId="", defaultPad=dict(padType="ELLIPSE", width=d, height=d),
                        centerX=round(mil(x) + dx, 7), centerY=round(mil(-y) + dy, 7), plated=False,
                        padAngle=0, unusedInnerLayers=[], attrsMap={}, propagationDelay=0,
                        topPasteExpansion=None, bottomPasteExpansion=None, topSolderExpansion=None, bottomSolderExpansion=None)
            records["PAD", uid(value(p, "uuid"))] = body
        elif value(p, "layers") == "F.Paste":
            u, v, rot = at(p)
            w, h = values(p, "size")
            corners = [rotate(a*w/2, b*h/2, rot-angle) for a, b in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
            elements["FILL", key] = dict(groupId=0, netName="", layerId=7, width=0, fillStyle="SOLID",
                path=[path([(u+a, v-b) for a, b in corners])], locked=False, zIndex=i, isBridgingCopper=False, networkList=[], refs=[])
        else:
            elements["PAD", key] = body
            pins[cid + key] = dict(pinClass="", differentialPairClass="")
            records["PAD_NET", compact(["PAD_NET", cid, p[1], key])] = dict(
                partitionId="", padNet=value(p, "net", ""), padLen=None, propagationDelay=None, attrsMap={})
    for i, line in enumerate(nodes(fp, "fp_line")):
        if value(line, "layer").endswith(".SilkS"):
            a, b = (point(*values(line, k)) for k in ("start", "end"))
            stroke, = nodes(line, "stroke")
            lid = 3 if (value(line, "layer") == "B.SilkS") == bottom else 4
            elements["POLY", f"s{i}"] = dict(groupId=0, layerId=lid, netName="", width=mil(value(stroke, "width")),
                path=[a[0], -a[1] if bottom else a[1], "L", b[0], -b[1] if bottom else b[1]],
                polyType="NORMAL", locked=False, zIndex=-1)
    fid = uid(name, list(elements.items()))
    did = uid(fid, properties["Value"])
    attrs = dict(Footprint=fid, Designator=ref, Device=did)
    if fid not in libraries:
        layout = {k: b for k, b in shell["FOOTPRINT"].items() if k[0] in {"CANVAS", "LAYER", "ACTIVE_LAYER"}}
        libraries[fid] = ("FOOTPRINT", {("META", "META"): dict(title=name, description="", tags=[], source=""), **layout, **elements})
    device = dict(name=properties["Value"], uuid=did, source="")
    libraries[did] = ("DEVICE", {("META", "META"): dict(title=device["name"], tags=[], source="", images=[],
        attributes=dict(Footprint=fid, FootprintName=compact(dict(name=name, uuid=fid, source="")), Name=device["name"]))})
    records["COMPONENT", cid] = dict(COMMON, layerId=2 if bottom else 1, x=mil(x), y=mil(-y), angle=angle,
        attrs={"Unique ID": cid, "DeviceName": compact(device), "Add into BOM": "yes"},
        pinSwap=False, pinSwapInfo=pins, footprintPrimitives=True)
    for i, (attr, val) in enumerate(attrs.items()):
        records["ATTR", cid + f"a{i}"] = dict(COMMON, parentId=cid, layerId=4 if bottom else 3, key=attr, value=val,
            keyVisible=False, valueVisible=False, fontFamily="default", fontSize=35, strokeWidth=5, bold=0, italic=0,
            origin="LEFT_BOTTOM", angle=0, reverse=False, expansion=0, mirror=bottom, x=None, y=None, specialColor=None)


def copper(board, records):
    from shapely import LineString, Point, STRtree

    segments, info = [], []
    for row in nodes(board, "segment") + nodes(board, "arc"):
        points = arc_points(row) if row[0] == "arc" else [values(row, k) for k in ("start", "end")]
        net, layer, width = value(row, "net"), COPPER[value(row, "layer")], value(row, "width")
        for i, (a, b) in enumerate(zip(points, points[1:])):
            start, end = point(*a), point(*b)
            records["LINE", uid(value(row, "uuid"), i)] = dict(COMMON, netName=net, layerId=layer, width=mil(width),
                startX=start[0], startY=start[1], endX=end[0], endY=end[1])
            segments.append(LineString([a, b]))
            info.append((net, layer, width))
    index = STRtree(segments)
    widest = max(width for _, _, width in info)
    for via in nodes(board, "via"):
        x, y, _ = at(via)
        net, d = value(via, "net"), value(via, "size")
        use = {COPPER[name] for name in values(via, "zone_layer_connections")}
        pos = Point(x, y)
        for i in index.query(pos, predicate="dwithin", distance=(d + widest) / 2):
            name, layer, width = info[i]
            if name == net and segments[i].distance(pos) <= (d + width) / 2:
                use.add(layer)
        records["VIA", uid(value(via, "uuid"))] = dict(partitionId="", groupId=0, netName=net, ruleName="",
            centerX=mil(x), centerY=mil(-y), holeDiameter=mil(value(via, "drill")), viaDiameter=mil(d), viaType="NORMAL",
            topSolderExpansion=None, bottomSolderExpansion=None, locked=False,
            unusedInnerLayers=sorted(set(range(15, 33)) - use), propagationDelay=0)


def pours(board):
    records, zones = {}, []
    # KiCad resolves the highest priority first. The editor consumes the
    # lowest order first, with a distinct number for every outline.
    for row in sorted(nodes(board, "zone"), key=lambda z: -value(z, "priority")):
        if nodes(row, "filled_polygon"):
            raise ValueError("unexpected source fill")
        poly, = nodes(row, "polygon")
        connect, = nodes(row, "connect_pads")
        for layer in values(row, "layers", value(row, "layer", None)):
            key = uid(value(row, "uuid"), layer)
            priority = value(row, "priority")
            records["POUR", key] = dict(COMMON, netName=value(row, "net"), layerId=COPPER[layer], width=.2,
                name=f"POUR{len(zones) + 1}", order=len(zones), path=[path(polygon(poly))],
                pourType=dict(pourType="SOLID", fineness=None), keepIsland=False)
            zones.append(dict(id=key, source=value(row, "uuid"), layer=layer, net=value(row, "net"), priority=priority, order=len(zones),
                              clearanceMm=value(connect, "clearance"), minThicknessMm=value(row, "min_thickness")))
    return records, zones


def encode(doc_type, identity, records, shell):
    head = dict(shell[doc_type]["DOCHEAD", None], uuid=identity)
    lines = [compact(dict(type="DOCHEAD", ticket=len(records)+1)) + "||" + compact(head)]
    for ticket, ((kind, key), body) in enumerate(records.items(), 1):
        lines.append(compact(dict(type=kind, ticket=ticket, id=key)) + "||" + compact(body))
    return ("|\n".join(lines) + "|\n").encode()


def check_cut(full, cut, pcb, routes):
    """Restoring exactly the authorized lines must recover every original object."""
    restored = {**cut, pcb: dict(cut[pcb])}
    for route in routes:
        if route["net"] not in TARGETS:
            continue
        for item in route["original"]:
            key = item["type"], item["id"]
            if key[0] != "LINE" or key in restored[pcb] or item["body"]["netName"] != route["net"]:
                raise ValueError("invalid removed line")
            restored[pcb][key] = item["body"]
    if restored != full or any(body["netName"] in TARGETS for (kind, _), body in cut[pcb].items()
                               if kind in {"LINE", "VIA", "POUR"}):
        raise ValueError("unexpected cut or residual target copper")


def audit_source(board, full, pcb, zones):
    """Reconstruct board-space pad positions and trace geometry from serialized records."""
    rows = full[pcb]
    attrs = {a["parentId"]: a["value"] for (k, _), a in rows.items() if k == "ATTR" and a["key"] == "Footprint"}
    worst = 0

    def verify(actual, expected):
        nonlocal worst
        error = math.dist(actual, expected)
        if error > 1e-6:
            raise ValueError(f"geometry differs in mm: {actual} vs {expected}")
        worst = max(worst, error)

    def xy(body, prefix):
        return .0254 * body[prefix + "X"], -.0254 * body[prefix + "Y"]

    counts = Counter()
    combined = []
    for fp in nodes(board, "footprint"):
        cid = uid(value(fp, "uuid"))
        component = rows["COMPONENT", cid]
        fx, fy, angle = at(fp)
        side = component["layerId"]
        if side != COPPER[value(fp, "layer")] or component["angle"] != angle:
            raise ValueError("component transform mismatch")
        verify((component["x"] * .0254, -component["y"] * .0254), (fx, fy))
        land = thermal_land(fp)
        if land:
            key = "e" + str(land["center"])
            if full[attrs[cid]]["PAD", key]["defaultPad"] != dict(padType="POLYGON", path=land["path"]):
                raise ValueError("thermal geometry mismatch")
            combined.append(dict(component=cid, pin="11", id=key, areaMm2=4.46, sources=[
                value(nodes(fp, "pad")[i-1], "uuid") for i in land["parts"]]))
        for i, pad in enumerate(nodes(fp, "pad"), 1):
            if land and i in land["parts"] and i != land["center"]:
                counts["combinedTabs"] += 1
                continue
            key = f"e{i}"
            footprint = full[attrs[cid]]
            if value(pad, "layers") == "F.Paste":
                if footprint["FILL", key]["layerId"] != 7:
                    raise ValueError("unexpected paste-only primitive")
                counts["pasteOnly"] += 1
                continue
            x, y, _ = at(pad)
            u, v = rotate(x, y, -angle)
            expected = fx + u, fy + v
            if pad[2] == "np_thru_hole":
                p = rows["PAD", uid(value(pad, "uuid"))]
                verify(xy(p, "center"), expected)
                if p["plated"] or p["netName"]:
                    raise ValueError("mechanical hole acquired copper")
                counts["npth"] += 1
            else:
                p = footprint["PAD", key]
                a, b = xy(p, "center")
                dx, dy = rotate(a, b if side == 1 else -b, -component["angle"])
                verify((component["x"] * .0254 + dx, -component["y"] * .0254 + dy), expected)
                binding = rows["PAD_NET", compact(["PAD_NET", cid, p["num"], key])]
                if p["num"] != pad[1] or binding["padNet"] != value(pad, "net", ""):
                    raise ValueError("pad binding differs from source")
                counts["copperPads"] += 1
            if p["hole"]:
                verify((p["hole"]["width"] * .0254,), (value(pad, "drill"),))
    for s in nodes(board, "segment"):
        line = rows["LINE", uid(value(s, "uuid"), 0)]
        verify((*xy(line, "start"), *xy(line, "end"), .0254 * line["width"]),
               (*values(s, "start"), *values(s, "end"), value(s, "width")))
        if (line["netName"], line["layerId"]) != (value(s, "net"), COPPER[value(s, "layer")]):
            raise ValueError("segment net or layer mismatch")
        counts["straightSegments"] += 1
    for v in nodes(board, "via"):
        via = rows["VIA", uid(value(v, "uuid"))]
        verify((*xy(via, "center"), .0254 * via["viaDiameter"], .0254 * via["holeDiameter"]),
               (*values(v, "at"), value(v, "size"), value(v, "drill")))
        if via["netName"] != value(v, "net") or values(v, "layers") != ["F.Cu", "B.Cu"]:
            raise ValueError("via net or span mismatch")
        counts["vias"] += 1
    if counts != dict(pasteOnly=37, npth=29, copperPads=6339, combinedTabs=8, straightSegments=28443, vias=5356):
        raise ValueError("unexpected source inventory")
    stackup, = nodes(nodes(board, "setup")[0], "stackup")
    physical = sorted((b["zIndex"], json.loads(key)[1], b) for (kind, key), b in rows.items() if kind == "LAYER_PHYS")
    stack = [(lid, body) for _, lid, body in physical if lid in COPPER.values() or 361 <= lid <= 379]
    if [lid for lid, _ in stack[::2]] != list(COPPER.values()):
        raise ValueError("physical copper order changed")
    source = [l for l in nodes(stackup, "layer") if value(l, "type") in ("copper", "core", "prepreg")]
    for row, (_, body) in zip(source, stack, strict=True):
        verify((body["thickness"] * .0254,), (value(row, "thickness"),))
        if (body["permittivity"], body["lossTangent"]) != (value(row, "epsilon_r", None), value(row, "loss_tangent", None)):
            raise ValueError("dielectric data mismatch")
    layers, = nodes(board, "layers")
    names = {s[1]: s[3] for s in layers[1:] if s[1] in COPPER}
    clearance = {z["layer"]: max(s["clearanceMm"] for s in zones if s["layer"] == z["layer"]) for z in zones}
    return dict(checked=counts, thermalLands=combined, layerNames=names, physicalLayers=len(stack),
        thicknessIncludingMasksMm=sum(b["thickness"] for _, _, b in physical)*.0254,
        maxPositionOrSizeErrorMm=worst, arcChords=sum(
        kind == "LINE" for kind, _ in rows) - counts["straightSegments"], arcToleranceMm=.001,
        projectedZoneClearanceMm=clearance, enlargedClearance=[z["id"] for z in zones if clearance[z["layer"]] > z["clearanceMm"]],
        differences=[
            "Six routed arcs and one outline arc are chorded through the original start, middle and end.",
            "No source fill polygons. The 81 regions become 89 layer outlines. Fill and minimum feature size depend on host repour.",
            "Unused via rings follow source zone connections and same-net trace contact. No backdrill or manufacturing validation.",
            "Custom RF pads use only the source polygons. The separate KiCad anchor squares on J9, J13, J14 and J15 pin 2 "
            "short to pin 1 in source DRC. These invalid padstacks need design review.",
            "Five zero-size inner PTH lands are represented as omitted inner lands. The bottom land remains circular.",
            "Nonplated drills are standalone holes. Paste-only pads become paste shapes.",
            "U22 and U53 each use one polygon for the five edge-adjacent rectangles of GND pin 11. Their two plated holes remain.",
            "Only straight footprint silkscreen lines are included. Artwork, off-board labels, models and schematics are omitted.",
            "Mask thickness comes from the source. Mask permittivity and loss tangent are unspecified.",
            "Only the routing dimensions and copper connections mapped by the script replace editor defaults.",
        ])


def source_board():
    import sexpdata

    raw = frozen(SOURCE / "bpm_dfe.kicad_pcb", PCB_HASH)
    return json.loads(json.dumps(sexpdata.loads(raw, nil=None, true=None), default=str))


def prepare(output):
    if output.exists() or output.is_symlink() or any(output.resolve().is_relative_to(p.resolve()) for p in (SOURCE, TEMPLATE)):
        raise ValueError("expected a new output directory outside both inputs")
    board = source_board()
    project = json.loads(frozen(SOURCE / "bpm_dfe.kicad_pro", PRO_HASH))
    templates = documents(frozen(TEMPLATE / "pcb/PCB1.epcb2", SHELL_HASH))
    shell = {rows["DOCHEAD", None]["docType"]: rows for rows in templates.values()}
    index = json.loads(frozen(TEMPLATE / "board20.eprj3", PROJECT_HASH))
    pcb = uid(PCB_HASH)
    index["name"] = "RFSoC"
    existing, = index["profile"]["pcbs"].values()
    index["profile"].update(schematics={}, sheets={},
        boards={uid("board"): dict(uuid=uid("board"), title="RFSoC", zIndex=1)},
        pcbs={pcb: dict(existing, title="RFSoC", uuid=pcb, board=uid("board"),
                        parent_uuid="", source="")})
    boundaries, zones = pours(board)
    records = board_settings(board, project, shell["PCB"], zones)
    fps = nodes(board, "footprint")
    pads = [p for fp in fps for p in nodes(fp, "pad")]
    nets = {value(row, "net", "") for row in board[1:] + pads} - {""}
    records["NET", compact(["NET", ""])] = {}
    for net in sorted(nets):
        records["NET", compact(["NET", net])] = dict(netType=None, specialColor=None, retLine=True,
            differentialName=None, isPositiveNet=False, equalLengthGroupName=None)
    records["POLY", uid("outline")] = dict(COMMON, netName="", layerId=11, width=1, path=outline(board), polyType="BOARD_OUTLINE")
    libraries = {}
    for fp in fps:
        place(fp, shell, records, libraries)
    copper(board, records)
    records.update(boundaries)
    lib = b"".join(encode(kind, key, rows, shell) for key, (kind, rows) in libraries.items())
    routes = []
    for net in [*TARGETS, "VIN_12V"]:
        selected = [r for r in nodes(board, "segment") if value(r, "net") == net]
        items = [dict(type="LINE", id=uid(value(r, "uuid"), 0), source=value(r, "uuid"),
                      body=records["LINE", uid(value(r, "uuid"), 0)]) for r in selected]
        routes.append(dict(net=net, original=items))
    proof = dict(pcb=pcb, sourceSha256=PCB_HASH, projectSha256=PRO_HASH, templateSha256=SHELL_HASH, netsCount=len(nets),
                 layers=COPPER, zoneMap=zones, originalRoutes=routes, filled=False, components=len(fps), sourcePads=len(pads))
    output.mkdir(mode=0o700, parents=True)
    saved = {}
    for name, targets in [("full", ()), ("cut", TARGETS)]:
        folder = output / name / "project"
        (folder / "pcb").mkdir(parents=True)
        target = folder / "RFSoC.eprj3"
        target.write_text(json.dumps(index, indent=2))
        shutil.copyfile(TEMPLATE / "LICENSE", folder / "LICENSE.template")
        removed = {("LINE", item["id"]) for route in routes if route["net"] in targets for item in route["original"]}
        active = {k: v for k, v in records.items() if k not in removed}
        (folder / BOARD).write_bytes(lib + encode("PCB", pcb, active, shell))
        saved[name] = documents((folder / BOARD).read_text())
        files = {p.relative_to(folder).as_posix(): digest(p.read_bytes()) for p in folder.rglob("*") if p.is_file()}
        counts = Counter(k for k, _ in active)
        details = dict(proof, project=str(target.resolve()), preparedFiles=files, nets=list(targets),
                       netRoutes=[dict(net=n) for n in targets], removed=len(removed), counts=counts,
                       preservedCopper=counts["LINE"] + counts["VIA"])
        (folder.parent / "stack-proof.json").write_text(json.dumps(details, indent=2) + "\n")
        print(name, target, pcb, counts, len(nets), flush=True)
    check_cut(saved["full"], saved["cut"], pcb, routes)
    report = audit_source(board, saved["full"], pcb, zones)
    report.update(sourceSha256=PCB_HASH, pcb=pcb, restoredAllRows=True, removedLines=len(removed),
                  preparedBoards={key: digest((output / key / "project" / BOARD).read_bytes()) for key in saved})
    (output / "conversion.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    prepare(parser.parse_args().output)
