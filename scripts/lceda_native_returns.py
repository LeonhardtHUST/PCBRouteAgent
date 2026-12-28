"""Review a normal return via beside a saved and independently reopened outer-layer transition."""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from shapely import LineString, Point, Polygon, clip_by_rect, get_parts

from route_agent.integrations.lceda.repair import _default, _spacing
from route_agent.integrations.lceda.return_vias import _sites

from . import lceda_return as native
from .lceda_coupon_sim import require
from .lceda_native_short_routes import MIL, pad, path_points, polygon

ZONE = "Copper/Plane Zone"
# Native fill arcs are resolved to 0.02 mil sagitta. Reserve extra for coordinate roundoff.
FILL_ERROR = .03


def _center(row):
    return Point(row["X"], row["Y"])


def _radius(via, layer):
    return via["diskDrillMil" if layer in via["unused"] else "Diameter"] / 2


def _rules(disk, config, layers):
    rules = {"RULE": {key: value for (kind, key), value in disk.items() if kind == "RULE"}}
    _, safe, saved = _default(config, rules, "Spacing", "Safe Spacing", "SAFE")
    _, other, spacing = _default(config, rules, "Spacing", "Other Spacing", "OTHER")
    _, sizes, radius = _default(config, rules, "Physics", "Via Size", "RADIUS")
    limits = sizes["form"]
    for kind, suffix in (("Inner", "Inner"), ("Outer", "Radius")):
        for bound, field in (("Min", "min"), ("Max", "max"), ("Default", "def")):
            require(abs(limits[f"via{kind}diameter{bound}"] / MIL - 2 * radius[field + suffix]) < 1e-7,
                    "changed via limits")
    hole_gap = other["form"]["hole2Hole"] / MIL
    require(hole_gap > 0 and abs(hole_gap - spacing["holeClearance"]) < 1e-7
            and other["form"]["thru2Smd"] == spacing["thru2SmdClearance"] == 0, "unknown hole spacing")
    clearances = {}
    via_index = safe["column"].index("Via")
    for layer in layers:
        _, hole = _spacing(safe, saved, layer)
        rows = safe["tables"][str(layer)]["content"]
        via = {key: rows[max(via_index, i)][min(via_index, i)] / MIL for i, key in enumerate(safe["column"])}
        require(all(0 < v < math.inf for v in via.values()), "unknown via clearance")
        clearances[layer] = via, hole
    return clearances, hole_gap, limits


def _spacing_to(via, layer, kind, clearances):
    """Use the Hole rule for the drill. The Via rule additionally applies wherever a land exists."""
    copper, hole = clearances[layer]
    wall = via["diskDrillMil"] / 2 + hole[kind]
    if layer in via["unused"]:
        return wall
    return max(_radius(via, layer) + copper[kind], wall)


def _project(path, port, layer, plane, spacing):
    """Report only isolated circular antipads. Reject any other missing reference."""
    via = path["via"]
    centre = _center(via)
    minimum = _spacing_to(via, layer, ZONE, spacing)
    actual = plane.distance(centre)
    require(actual >= minimum + FILL_ERROR, "signal barrel violates reference clearance")
    island, = [p for p in get_parts(plane) if p.contains(Point(port["xyMil"]))]
    cut, = [ring for ring in island.interiors if ring.distance(centre) <= actual + FILL_ERROR and Polygon(ring).contains(centre)]
    outer = max(centre.distance(Point(q)) for q in cut.coords)
    require(outer - actual <= FILL_ERROR, "unverified circular signal antipad")
    excluded = total = 0.
    for row in path["lines"]:
        if row["layer"] != port["layer"]:
            continue
        axis = LineString(row["xyMil"])
        radius = row["widthMil"] / 2
        total += axis.length
        for end in axis.coords:
            point = Point(end)
            require(point.distance(centre) + radius <= actual or
                    (island.contains(point) and island.boundary.distance(point) >= radius + FILL_ERROR),
                    "uncovered trace cap")
        strip = axis.buffer(radius + FILL_ERROR, cap_style="flat")
        for part in get_parts(strip.difference(island)):
            require(all(centre.distance(Point(p)) <= outer + 1e-8 for p in part.exterior.coords),
                    "missing reference outside measured antipad")
        excluded += axis.difference(island).length
    require(0 < excluded < total, "no measurable projection")
    return island, dict(layer=layer, hasRing=layer not in via["unused"], requiredCenterMm=minimum * MIL,
                        actualCenterMm=actual * MIL, excludedCenterlineMm=excluded * MIL, lengthMm=total * MIL)


def _contacts(via, islands):
    p = _center(via)
    return all(layer not in via["unused"] and area.contains(p)
               and area.boundary.distance(p) >= via["Diameter"] / 2 + FILL_ERROR for layer, area in islands.items())


def _grounded(ground, islands):
    """A simple witness from both projected islands to one real outer SMD land."""
    for via in ground["vias"]:
        origin = _center(via)
        for line in ground["lines"]:
            if line["layer"] not in (1, 2) or line["lengthMm"] <= via["Diameter"] * MIL / 2:
                continue
            a, b = line["xyMil"]
            if min(math.dist((via["X"], via["Y"]), p) for p in (a, b)) > 1e-7:
                continue
            if not _contacts(via, islands):
                break
            end = Point(b) if origin.distance(Point(a)) < 1e-7 else Point(a)
            for p in ground["pads"]:
                if (p["Layer"] == line["layer"] and not p["diskHole"] and not p["SpecialPad"]
                        and p["Pad"][0] in ("RECT", "OVAL", "ELLIPSE")
                        and _center(p).distance(end) + .15 < min(p["Pad"][1:3])/2):
                    return dict(via=via["PrimitiveId"], line=line["id"], pin=p["pin"], pad=p["PrimitiveId"])
    raise ValueError("no verified ground pad contact")


def _select_return(signal, ground, islands, sizes):
    ordered = sorted((_center(signal).distance(_center(v)), v["PrimitiveId"], v) for v in ground["vias"])
    by_distance = dict(ground, vias=[v for _, _, v in ordered])
    match = next((item for item in ordered if _contacts(item[2], islands)), None)
    if match:
        distance, key, via = match
        return distance * MIL, key, via, _grounded(by_distance, islands)

    # A new barrel cannot be the grounding proof for either existing island.
    anchors = {str(lid): _grounded(by_distance, {lid: area}) for lid, area in islands.items()}
    # No matching barrel to copy. Use the verified board defaults, retaining all rings.
    diameter = sizes["viaOuterdiameterDefault"] / MIL
    drill = sizes["viaInnerdiameterDefault"] / MIL
    require(0 < drill < diameter, "invalid default return via annulus")
    return None, None, dict(Diameter=diameter, diskDrillMil=drill, unused=[]), anchors


def _obstacles(data, state, pours, reference, via, spacing, hole_gap, reuse):
    """Distances in native mil. Frozen fills are immutable on every physical copper layer."""
    drill = via["diskDrillMil"] / 2
    def gap(layer, kind):
        return _spacing_to(via, layer, kind, spacing)

    hole = max(drill + hole_gap, max(_radius(via, lid) + h["Via"] for lid, (_, h) in spacing.items()
                                    if lid not in via["unused"]))
    for name, net in data.items():
        for other in net["vias"]:
            if reuse and via["PrimitiveId"] == other["PrimitiveId"]:
                continue
            limit = max(hole + other["diskDrillMil"] / 2,
                        max(gap(lid, "Via") + _radius(other, lid) for lid in spacing if lid not in other["unused"]))
            yield _center(other), limit, "Via", other["PrimitiveId"]
        if reuse and name == reference:
            continue
        for line in net["lines"]:
            kind = "reference endpoint" if name == reference and line["layer"] not in via["unused"] else "Track"
            yield LineString(line["xyMil"]), gap(line["layer"], "Track") + line["widthMil"] / 2, kind, line["id"]
        if name == reference:
            continue
        for key, layer in net["pours"]:
            for fill in pours[key]["pourFill"]:
                rings = [path_points(path) for path in fill["path"]]
                limit = gap(layer, ZONE) + FILL_ERROR
                if fill["fill"]:
                    for ring in rings:
                        require(math.dist(ring[0], ring[-1]) < 1e-8, "open foreign pour")
                        ring[-1] = ring[0]
                    area = Polygon(rings[0], rings[1:])
                    require(area.is_valid and not area.is_empty, "invalid foreign pour")
                    yield area, limit, f"zone {layer}", key
                if fill["strokeWidth"] > 0:
                    for ring in rings:
                        yield LineString(ring), limit + fill["strokeWidth"] * 5, f"thermal {layer}", key
    for p in state["Pad"]:
        layer = p["Layer"]
        require(layer in (1, 2, 12), "unsupported pad layer")
        shape, radius, uncertainty = pad(p)
        if layer == 12:
            require(p["Hole"][0] == "ROUND" and p["HoleOffsetX"] == p["HoleOffsetY"] == 0, "unsupported pad drill")
            yield _center(p), hole + p["Hole"][1]/2 + uncertainty, "Drill", p["PrimitiveId"]
        if not reuse or p["Net"] != reference:
            limit = gap(layer, "SMD Pad") if layer != 12 else max(gap(i, "TH Pad") for i in spacing)
            yield shape, limit + radius + uncertainty, "Pad", p["PrimitiveId"]


def _search(signal, via, islands, board, edge, obstacles, limit, reuse):
    origin = _center(signal)
    local = []
    for shape, clearance, kind, key in obstacles:
        if shape.distance(origin) <= limit + clearance + 1:
            local.append((shape, clearance, kind, key))
    local.sort(key=lambda item: item[2].startswith("zone"), reverse=True)
    failed = Counter()
    scale = 10000
    signal_xy = signal["X"], signal["Y"]
    if reuse:
        sites = [(via["X"], via["Y"])]
    else:
        ticks = set(_sites((round(origin.x*scale), round(origin.y*scale)), 0, limit*scale))
        for shape, _, kind, _ in local:
            if kind == "reference endpoint":
                ticks.update((round(x*scale), round(y*scale)) for x, y in shape.coords)
        sites = sorted(((x / scale, y / scale) for x, y in ticks), key=lambda p: (math.dist(p, signal_xy), p))
    bounds = origin.buffer(limit + via["Diameter"] + 1).bounds
    cut = {k: clip_by_rect(p, *bounds) for k, p in islands.items()}
    require(all(p.is_valid for p in cut.values()), "invalid clipped island")
    for x, y in sites:
        point = Point(x, y)
        distance = origin.distance(point)
        if distance > limit or not board.contains(point) or board.boundary.distance(point) < edge:
            failed["outline or distance"] += 1
            continue
        if not _contacts(dict(via, X=x, Y=y), cut):
            failed["projected islands"] += 1
            continue
        for shape, clearance, kind, key in local:
            # Only the centre of a same-net track end may land on a new ring.
            if (kind == "reference endpoint" and shape.length > via["Diameter"] / 2
                    and min(math.dist((x, y), p) for p in shape.coords) < .00008):
                continue
            if point.distance(shape) < clearance:
                failed[kind] += 1
                break
        else:
            return dict(xMil=x, yMil=y, distanceMm=distance*MIL), failed
    return None, failed


def review(saved, reopened, net, reference, max_mm, *, trial_omit=None):
    require(type(max_mm) in (float, int) and 0 < max_mm < math.inf, "invalid review distance")
    snapshot = json.loads(reopened)
    data, _, order, pours, proof = native.geometry.extract(saved.decode(), snapshot)
    require(not proof["drcCategories"] and not proof["ratlines"] and net != reference
            and {net, reference} <= data.keys(), "unverified baseline")
    state = snapshot["state"]
    pcb, documents = native.geometry.documents(saved.decode())
    disk = documents[pcb]
    layers = order[::2]
    spacing, hole_gap, sizes = _rules(disk, snapshot["rules"]["config"], layers)
    outline, = state["Polyline"]
    original = disk["POLY", outline["PrimitiveId"]]
    board = polygon(original["path"])
    require(original["layerId"] == outline["Layer"] == 11 and outline["LineWidth"] == original["width"]
            and board.hausdorff_distance(polygon(outline["Polygon"]["polygon"])) < .001, "changed board outline")
    for row in data.values():
        for v in row["vias"]:
            unused = v["unused"]
            require(type(unused) is list and len(unused) == len(set(unused))
                    and all(type(i) is int and i in layers[1:-1] for i in unused), "unknown unused inner rings")
    path = native.route(data[net])
    signal = path["via"]
    planes = native.planes(data, order, pours, reference)
    islands, sections = {}, []
    for port, (layer, plane) in zip(path["ports"], planes.items(), strict=True):
        islands[layer], section = _project(path, port, layer, plane, spacing)
        sections.append(section)
    ground = data[reference]
    if trial_omit:
        # Deliberately incomplete in-memory fixture. Never remove copper from the source or a plan.
        omitted, = [v for v in ground["vias"] if v["PrimitiveId"] == trial_omit]
        require(not omitted["PrimitiveLock"] and _contacts(omitted, islands), "invalid omission trial")
        ground = data[reference] = dict(ground, vias=[v for v in ground["vias"] if v is not omitted])
    result = dict(scope="omission-trial" if trial_omit else "native-offline-review", trialOmittedVia=trial_omit,
                  applied=False, simulation=False, productAcceptance=None,
                  savedSha256=hashlib.sha256(saved).hexdigest(), reopenedSha256=hashlib.sha256(reopened).hexdigest(),
                  pcb=pcb, net=net, referenceNet=reference, copperOrder=layers, signalVia=signal["PrimitiveId"],
                  signalUnusedInnerLayers=signal["unused"], trialMaxMm=max_mm, referenceSections=sections,
                  protected=dict(lines=proof["diskLines"], vias=proof["sourceCounts"]["VIA"],
                                 pads=len(state["Pad"]), pours=len(state["Poured"])))
    try:
        previous, key, via, anchor = _select_return(signal, ground, islands, sizes)
    except ValueError as exc:
        return dict(result, status="rejected", reason=str(exc))
    reuse = previous is not None and previous <= max_mm
    if not reuse:
        require(all(sizes["via"+k+"diameterMin"] <= via[field]*MIL <= sizes["via"+k+"diameterMax"]
                    for k, field in (("Inner", "diskDrillMil"), ("Outer", "Diameter"))), "invalid via template")
    edge = max(_spacing_to(via, i, "Board Outline", spacing) for i in layers) + original["width"] / 2
    obstacles = _obstacles(data, state, pours, reference, via, spacing, hole_gap, reuse)
    candidate, failed = _search(signal, via, islands, board, edge, obstacles, max_mm / MIL, reuse)
    result.update(groundPadContact=anchor, previousDistanceMm=previous, nearestVia=key, rejectedSites=failed)
    if candidate is None:
        return dict(result, status="rejected", reason="no verified site in bounded search")
    return dict(result, status="reuse" if reuse else "suggestion",
                candidate=dict(candidate, diameterMil=via["Diameter"], drillMil=via["diskDrillMil"],
                               unusedInnerLayers=via["unused"], layers=[1, 2]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saved", type=Path, required=True)
    parser.add_argument("--reopened", type=Path, required=True)
    parser.add_argument("--net", required=True)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--trial-max-mm", type=float, required=True)
    parser.add_argument("--trial-omit", help="exclude one unlocked reference via in a hypothetical in-memory fixture")
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    result = review(args.saved.read_bytes(), args.reopened.read_bytes(), args.net, args.reference, args.trial_max_mm,
                    trial_omit=args.trial_omit)
    encoded = json.dumps(result, allow_nan=False, sort_keys=True)
    if args.verify:
        require(encoded == json.dumps(json.loads(args.verify.read_bytes()), allow_nan=False, sort_keys=True), "review mismatch")
    print(encoded)
    return int(result["status"] == "rejected")


if __name__ == "__main__":
    raise SystemExit(main())
