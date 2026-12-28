"""Selective offline repairs for LCEDA through drills and inner track-to-PTH errors.

The caller authenticates the snapshot and saved project. This module binds DRC
leaves to those records and returns proposed mil geometry only.
"""
import json
import math
from collections import defaultdict
from itertools import pairwise

from shapely import LineString, Point, Polygon, STRtree

MIL = .0254
EXPORT_ERROR = .000050001  # LINE/VIA exports are rounded to .0001 mil.


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _records(text):
    rows = defaultdict(dict)
    footprints = {}
    board = footprint = None
    for line in text.splitlines():
        head, data = line.removesuffix("|").split("||", 1)
        header = json.loads(head)
        kind = header["type"]
        if kind == "DOCHEAD":
            doc = json.loads(data)
            board = doc["docType"] == "PCB"
            footprint = doc["uuid"] if doc["docType"] == "FOOTPRINT" else None
            if board:
                _require(not rows["PCB"], "multiple PCB documents")
                rows["PCB"] = doc
        elif board and kind not in ("POURED", "PRIMITIVE"):
            key = header["id"]
            _require(key not in rows[kind] and data, "duplicate or uncommitted PCB record")
            rows[kind][key] = json.loads(data)
        elif footprint and kind == "PAD":
            key = footprint, header["id"]
            _require(key not in footprints, "duplicate footprint pad")
            footprints[key] = json.loads(data)
    _require(rows["PCB"].get("uuid"), "missing PCB")
    return rows, footprints


def _bind(snapshot, disk, source):
    state = snapshot["state"]
    _require(disk["PCB"]["uuid"] == source["PCB"]["uuid"], "PCB identity changed")
    _require(not any(state[k] or disk[k.upper()] or source[k.upper()] for k in ("Arc", "Fill", "Region")),
             "unsupported copper")
    for kind in ("VIA", "PAD", "PAD_NET", "COMPONENT", "POUR", "LAYER_PHYS"):
        _require(disk[kind].keys() == source[kind].keys(), f"incomplete {kind} inventory")
    for tag, row in disk["LAYER_PHYS"].items():
        exported = source["LAYER_PHYS"][tag]
        _require(row["zIndex"] == exported["zIndex"] and abs(row["thickness"] - exported["thickness"]) <= .000500001
                 and all((row.get(k) or 0) == (exported.get(k) or 0) for k in ("permittivity", "lossTangent")),
                 "stackup changed")
    active = {r["id"]: r for r in snapshot["layers"] if r["type"] == "SIGNAL" and r["layerStatus"] == 1}
    physical = {json.loads(k)[1] for k, v in disk["LAYER_PHYS"].items() if v["thickness"] > 0}
    _require({1, 2} <= active.keys() <= physical, "missing physical copper")
    for rows in (disk, source):
        layers = {r["layerId"]: r for r in rows["LAYER"].values() if r["use"] and r["layerType"] in ("TOP", "SIGNAL", "BOTTOM")}
        _require(layers.keys() == active.keys() and all(layers[i]["locked"] == active[i]["locked"] for i in layers),
                 "active layers changed")
        for selector in rows["RULE_SELECTOR"].values():
            _require(not {"SAFE", "RADIUS", "TRACK", "OTHER"}.intersection(selector["ruleKeyValue"]), "net rule override")
    nets = {json.loads(k)[1] for k in disk["NET"]}
    # Only NET table keys are uppercased in the editor export. Object nets remain case-sensitive.
    names = {n.upper() for n in nets}
    _require(len(names) == len(disk["NET"]) == len(source["NET"]) and names == {json.loads(k)[1].upper() for k in source["NET"]},
             "ambiguous or changed net inventory")
    for kind, fields, common in (
        ("Line", {"startX": "StartX", "startY": "StartY", "endX": "EndX", "endY": "EndY", "width": "LineWidth"}, ("layerId",)),
        ("Via", {"centerX": "X", "centerY": "Y", "viaDiameter": "Diameter"}, ("holeDiameter", "viaType", "ruleName", "unusedInnerLayers")),
    ):
        rows, exported = disk[kind.upper()], source[kind.upper()]
        live = {r["PrimitiveId"]: r for r in state[kind]}
        _require(len(live) == len(state[kind]) and live.keys() == exported.keys() <= rows.keys(), f"incomplete {kind} inventory")
        # LCEDA suppresses sub-.1 mil surface stubs. Keep every disk stub as an obstacle.
        for key in rows.keys() - live.keys():
            _require(kind == "Line" and rows[key]["layerId"] in (1, 2) and 0 < _axis(rows[key]).length < .1, "missing trace")
        for key, getter in live.items():
            row, other = rows[key], exported[key]
            _require(row["netName"] == other["netName"] == getter["Net"] and row["netName"] in nets
                     and row["locked"] == other["locked"] == getter["PrimitiveLock"]
                     and all(row[k] == other[k] for k in common)
                     and all(abs(row[k] - other[k]) <= EXPORT_ERROR and abs(row[k] - getter[g]) <= 1e-8 for k, g in fields.items()),
                     f"changed {kind}")
            if kind == "Line":
                _require(row["layerId"] == getter["Layer"] and row["layerId"] in active and row["width"] > 0, "invalid trace")
            else:
                _require(row["viaType"] == "NORMAL" and getter["ViaType"] == 0
                         and abs(row["holeDiameter"] - getter["HoleDiameter"]) <= .10000001 and 0 < row["holeDiameter"] < row["viaDiameter"],
                         "invalid via")
    _require(all(source["PAD_NET"][key]["padNet"] == row["padNet"] for key, row in disk["PAD_NET"].items()), "changed pad net")
    return active


def _default(config, disk, section, name, kind):
    (key, rule), = ((key, rule) for key, rule in config[section][name].items() if rule["isSetDefault"] is True)
    (saved, ctx), = ((json.loads(tag)[2], v["ruleContext"]) for tag, v in disk["RULE"].items()
                     if json.loads(tag)[1] == kind and v["ruleState"] == "DEFAULT")
    _require(key == saved and rule["unit"] == ctx["unit"] == "mm", f"unmatched {kind} rule")
    return key, rule, ctx


def _spacing(rule, saved, layer):
    table = rule["tables"][str(layer)]
    matrix, = (m for m in saved["safeSpacing"] if m["layerId"] == layer)
    _require(rule["status"] == table["status"] == 1 and rule["column"][0] == "Track" and matrix["isOpen"]
             and saved["isForAll"] == "LAYERED", "inactive spacing rules")
    _require(all(abs(a / MIL - b) < 1e-7 for live, disk in zip(table["content"], matrix["content"], strict=True)
                 for a, b in zip(live, disk, strict=True)), "spacing matrix changed")
    rows = dict(zip(rule["row"], table["content"], strict=True))
    _require(len(rows) == len(rule["row"]) and rule["row"] == [*rule["column"], "Hole"], "invalid clearance labels")
    track = {kind: row[0] / MIL for kind, row in rows.items()}
    hole = {kind: v / MIL for kind, v in zip(rule["column"], rows["Hole"], strict=True)}
    _require(all(0 < v < math.inf for v in (*track.values(), *hole.values())), "invalid clearance")
    return track, hole


def _drill(via, error, rule):
    form = rule["form"]
    low = form["viaInnerdiameterMin"] / MIL
    high = form["viaInnerdiameterMax"] / MIL
    # Editor getters quantize radii to 0.1 mil. Choose the smallest whole
    # radius step satisfying the actual diameter bounds, never the UI label.
    diameter = math.ceil(low * 5) / 5
    position = error["position"]
    _require(via["viaType"] == "NORMAL" and via["locked"] is False and not via["ruleName"]
             and error["isBlind"] is False and error["violationType"] == 2 and error["layerIds"] == [12]
             and math.dist((via["centerX"], via["centerY"]), (10 * position["x"], 10 * position["y"])) <= 1e-7
             and abs(error["radius"] * 20 - via["holeDiameter"]) < 1e-7
             and abs(error["minRadius"] * 20 - low) < 1e-7 and abs(error["maxRadius"] * 20 - high) < 1e-7
             and 0 < via["holeDiameter"] < low <= diameter <= high and diameter < via["viaDiameter"]
             and form["viaOuterdiameterMin"] <= via["viaDiameter"] * MIL <= form["viaOuterdiameterMax"],
             "unmatched or infeasible via drill")
    return diameter


def _through_pads(disk, footprints, pads):
    """Use disk coordinates. Rounding a component pad getter to .1 mil can close a narrow channel."""
    refs = {row["parentId"]: row["value"] for row in disk["ATTR"].values() if row["key"] == "Footprint"}
    bound = {key: (p, None, p["netName"]) for key, p in disk["PAD"].items()}
    for tag, row in disk["PAD_NET"].items():
        _, component, _, pad = json.loads(tag)
        body = footprints[refs[component], pad]
        _require(component + pad not in bound, "duplicate pad binding")
        bound[component + pad] = body, disk["COMPONENT"][component], row["padNet"]
    _require(bound.keys() == pads.keys(), "incomplete pad inventory")
    result = {}
    for key, (body, placement, net) in bound.items():
        live = pads[key]
        _require(live["Net"] == net and live["Layer"] in (1, 2, 12)
                 and (live["Layer"] == 12) == (body["layerId"] == 12), "pad binding changed")
        if body["layerId"] != 12:
            continue
        x, y = body["centerX"], body["centerY"]
        if placement:
            _require(placement["layerId"] == 1, "unsupported mirrored PTH")
            angle = math.radians(placement["angle"])
            x, y = (placement["x"] + x * math.cos(angle) - y * math.sin(angle),
                    placement["y"] + x * math.sin(angle) + y * math.cos(angle))
        pad, hole = body["defaultPad"], body["hole"]
        w, h = pad["width"], pad["height"]
        _require(math.dist((x, y), (live["X"], live["Y"])) <= .072
                 and pad["padType"] == live["Pad"][0] and abs(w - live["Pad"][1]) <= .051 and abs(h - live["Pad"][2]) <= .051
                 and live["Metallization"] == body["plated"] and 0 < hole["width"] <= min(w, h)
                 and body["padOffsetX"] == body["padOffsetY"] == 0
                 and hole["holeType"] == "ROUND" and hole["width"] == hole["height"]
                 and all(v["pad"]["width"] <= w and v["pad"]["height"] <= h for v in body["specialPad"]),
                 "unsupported or displaced PTH")
        circular = pad["padType"] == "ELLIPSE" and w == h and not body["specialPad"]
        _require(circular or pad["padType"] == "RECT", "unsupported PTH shape")
        radius = (w if circular else math.hypot(w, h)) / 2
        result[key] = Point(x, y), radius, hole["width"] / 2, circular and body["plated"]
    return result


def _axis(row):
    return LineString([(row["startX"], row["startY"]), (row["endX"], row["endY"])])


def _detour(row, targets, gap):
    """Bound each forbidden projected interval and join overlapping 45-degree ramps."""
    vertical = row["startX"] == row["endX"]
    _require(vertical != (row["startY"] == row["endY"]), "expected straight orthogonal track")
    width = round(row["width"], 4)
    (a, b), (c, d) = _axis(row).coords
    cross, start, end = (a, b, d) if vertical else (b, a, c)
    windows = []
    for center, radius in targets:
        side, along = (center.x, center.y) if vertical else (center.y, center.x)
        offset = cross - side
        reach = radius + gap + width / 2
        _require(0 < abs(offset) < reach, "no projected violation")
        extent = math.sqrt(reach**2 - offset**2)
        shift = math.copysign(math.ceil((reach - abs(offset)) * 10) / 10, offset)
        windows.append((along - extent, along + extent, shift))
    merged = []
    for lo, hi, shift in sorted(windows):
        while merged and lo - abs(shift) < merged[-1][1] + abs(merged[-1][2]) + .1:
            left, right, previous = merged.pop()
            _require(previous * shift > 0, "opposing pad obstacles")
            lo, hi, shift = left, max(hi, right), max(shift, previous, key=abs)
        merged.append((lo, hi, shift))

    def xy(u, v):
        return (round(u, 4), round(v, 4)) if vertical else (round(v, 4), round(u, 4))

    points = [xy(cross, min(start, end))]
    for lo, hi, shift in merged:
        lo, hi = round(lo, 4), round(hi, 4)
        _require(min(start, end) < lo - abs(shift) and hi + abs(shift) < max(start, end), "insufficient ramp length")
        points.extend([xy(cross, lo - abs(shift)), xy(cross + shift, lo),
                       xy(cross + shift, hi), xy(cross, hi + abs(shift))])
    points.append(xy(cross, max(start, end)))
    if start > end:
        points.reverse()
    _require(all(math.dist(p, q) >= .1 for p, q in pairwise(points)), "short repair segment")
    segments = [dict(net=row["netName"], layer=row["layerId"], width=width, x1=x, y1=y, x2=u, y2=v)
                for (x, y), (u, v) in pairwise(points)]
    return LineString(points), segments


def _polygon(path):
    numbers = [v for v in path if v != "L"]
    region = Polygon(list(zip(numbers[::2], numbers[1::2], strict=True)))
    _require(region.is_valid and region.area > 0, "invalid exclusion polygon")
    return region


def _check_drills(disk, pads, through, drills, clearances, hole_gap):
    """Check enlarged holes against existing holes and foreign traces, vias and pads."""
    keys = list(drills)
    vias = disk["VIA"]
    centers = [Point(vias[k]["centerX"], vias[k]["centerY"]) for k in keys]
    tree = STRtree(centers)
    max_radius = max(drills.values()) / 2
    worst = {kind: max(c[kind] for c in clearances.values()) for kind in ("Via", "TH Pad", "Board Outline")}

    def check(shape, radius, net, gap, own=None):
        for i in tree.query(shape, predicate="dwithin", distance=max_radius + radius + gap):
            key = keys[i]
            if key != own and net != vias[key]["netName"]:
                _require(shape.distance(centers[i]) >= radius + drills[key] / 2 + gap, "insufficient drill clearance")

    for row in disk["LINE"].values():
        check(_axis(row), row["width"] / 2, row["netName"], clearances[row["layerId"]]["Track"])
    for key, row in vias.items():
        center = Point(row["centerX"], row["centerY"])
        check(center, drills.get(key, row["holeDiameter"]) / 2, None, hole_gap, key)
        check(center, row["viaDiameter"] / 2, row["netName"], worst["Via"])
    for key, p in pads.items():
        if key in through:
            center, radius, hole, _ = through[key]
            check(center, hole, None, hole_gap)
            check(center, radius, p["Net"], worst["TH Pad"])
        elif p["Pad"][0] == "POLYGON":
            check(_polygon(p["Pad"][1]), .002, p["Net"], clearances[p["Layer"]]["SMD Pad"])
        else:
            # A circumscribed circle also covers rotated, rounded and oval SMD pads.
            check(Point(p["X"], p["Y"]), math.hypot(*p["Pad"][1:3]) / 2 + .15, p["Net"], clearances[p["Layer"]]["SMD Pad"])
    outline, = disk["POLY"].values()
    check(_polygon(outline["path"]).boundary, outline["width"] / 2, None, worst["Board Outline"])


def _check_track(row, route, disk, pads, through, drills, additions, spacing):
    layer, net, radius = row["layerId"], row["netName"], round(row["width"], 4) / 2
    original = _axis(row)

    def check(kind, obstacle, size, other):
        if net != other:
            _require(route.distance(obstacle) >= size + radius + spacing[kind], f"blocked by {kind}")
        elif kind != "Hole":
            _require((original.distance(obstacle) <= size + row["width"] / 2) == (route.distance(obstacle) <= size + radius),
                     "same-net contact changed")

    for line in disk["LINE"].values():
        if line["layerId"] == layer and line is not row:
            check("Track", _axis(line), line["width"] / 2, line["netName"])
    for previous, line in additions:
        if line["layerId"] == layer:
            check("Track", previous, round(line["width"], 4) / 2, line["netName"])
    for key, (center, outer, hole, _) in through.items():
        check("TH Pad", center, outer, pads[key]["Net"])
        check("Hole", center, hole, pads[key]["Net"])
    for key, via in disk["VIA"].items():
        center = Point(via["centerX"], via["centerY"])
        check("Via", center, via["viaDiameter"] / 2, via["netName"])
        check("Hole", center, drills.get(key, via["holeDiameter"]) / 2, via["netName"])
    for pour in disk["POUR"].values():
        if pour["layerId"] == layer:
            for path in pour["path"]:
                check("Copper/Plane Zone", _polygon(path), pour["width"] / 2, pour["netName"])
    outline, = disk["POLY"].values()
    region = _polygon(outline["path"])
    _require(outline["layerId"] == 11 and region.contains(route), "outside board")
    check("Board Outline", region.boundary, outline["width"] / 2, "")


def _check_width(config, disk, row):
    _, track, saved = _default(config, disk, "Physics", "Track", "TRACK")
    bounds = track["form"]["data"]
    layer = str(row["layerId"]) if len(bounds) > 1 else "1"
    table, = (v for v in saved["track"]["content"] if str(v["layerId"]) == layer)
    _require(track["form"]["status"] == 1 and saved["track"]["isOpen"]
             and abs(bounds[layer]["minValue"] / MIL - table["stroMin"]) < 1e-7
             and abs(bounds[layer]["maxValue"] / MIL - table["stroMax"]) < 1e-7
             and 0 < table["stroMin"] <= round(row["width"], 4) <= table["stroMax"], "illegal track width")


def plan(snapshot, disk_text):
    """Map eligible host DRC leaves to drill diameters and replacement line segments."""
    disk, footprints = _records(disk_text)
    source, _ = _records(snapshot["source"])
    active = _bind(snapshot, disk, source)
    state, config = snapshot["state"], snapshot["rules"]["config"]
    pads = {r["PrimitiveId"]: r for r in state["Pad"]}
    _require(len(pads) == len(state["Pad"]), "duplicate pad")
    through = _through_pads(disk, footprints, pads)
    via_name, via_rule, radius = _default(config, disk, "Physics", "Via Size", "RADIUS")
    for bound in ("Min", "Max"):
        for field, suffix in (("Inner", "Inner"), ("Outer", "Radius")):
            value = via_rule["form"][f"via{field}diameter{bound}"] / MIL
            _require(abs(value - 2 * radius[bound.lower() + suffix]) < 1e-7, "via rule changed")
    safe_name, safe, saved = _default(config, disk, "Spacing", "Safe Spacing", "SAFE")
    spacings, hole_spacings = {}, {}
    for layer in active:
        spacings[layer], hole_spacings[layer] = _spacing(safe, saved, layer)
    drills, targets = {}, defaultdict(dict)
    for group in snapshot["drc"]:
        for category in group["list"]:
            for leaf in category["list"]:
                data = leaf["explanation"]["errData"]
                key = data["obj1"]
                _require(data["globalIndex"] == leaf["globalIndex"], "DRC leaf mismatch")
                if leaf["errorObjType"] == "Via Size" and data["violationType"] == 2:
                    _require(key in disk["VIA"] and key not in drills and leaf["objs"] == [key]
                             and leaf["ruleName"] == data["name"] == via_name and leaf["explanation"]["param"]["outerOrInner"] == "inner",
                             "invalid drill leaf")
                    drills[key] = _drill(disk["VIA"][key], data, via_rule)
                elif leaf["errorObjType"] == "TH Pad to Track":
                    other = data["obj2"]
                    _require(key in source["LINE"] and other in through and leaf["objs"] == [key, other]
                             and leaf["ruleName"] == data["name"] == safe_name
                             and data["obj1Type"] == "Track" and data["obj2Type"] == "TH Pad"
                             and other not in targets[key], "invalid spacing leaf")
                    row = disk["LINE"][key]
                    layer = row["layerId"]
                    gap = spacings[layer]["TH Pad"]
                    center, radius, _, plated = through[other]
                    old = _axis(row).distance(center) - radius - row["width"] / 2
                    _require(layer >= 15 and active[layer]["locked"] is False and data["layerIds"] == [layer]
                             and row["locked"] is False and row["netName"]
                             and row["netName"] != pads[other]["Net"] and plated and old < gap
                             and abs(old - data["minDistance"] * 10) < 1e-6 and abs(gap - data["clearance"] * 10) < 1e-6,
                             "unmatched PTH violation")
                    targets[key][other] = center, radius
    if drills:
        _, other, saved = _default(config, disk, "Spacing", "Other Spacing", "OTHER")
        hole_gap = other["form"]["hole2Hole"] / MIL
        _require(hole_gap > 0 and abs(hole_gap - saved["holeClearance"]) < 1e-7, "hole rule changed")
        _check_drills(disk, pads, through, drills, hole_spacings, hole_gap)
    replacements, additions = {}, []
    for key, conflicts in targets.items():
        row = disk["LINE"][key]
        _check_width(config, disk, row)
        spacing = spacings[row["layerId"]]
        route, segments = _detour(row, conflicts.values(), spacing["TH Pad"])
        _check_track(row, route, disk, pads, through, drills, additions, spacing)
        additions.append((route, row))
        replacements[key] = segments
    return dict(drills=drills, replacements=replacements)
