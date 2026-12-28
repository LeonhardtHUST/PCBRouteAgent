"""Explicit added-trace constraints, in the converter's physical nm coordinate system."""
import hashlib
import json
import math
from decimal import Decimal
from typing import NamedTuple


def calibration_source(stack, row, mask_mm, mask_dk):
    """Identify generated field data across runs. External tables retain their declared citation."""
    mask_mm, mask_dk = float(mask_mm), float(mask_dk)
    if not (0 <= mask_mm < math.inf and 1 <= mask_dk < math.inf and (mask_mm or mask_dk == 1)):
        raise ValueError("invalid solder mask")
    data = [stack, {k: v for k, v in row.items() if k != "source"}, mask_mm, mask_dk]
    raw = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return f"microstrip-v1/{mask_mm}/{mask_dk}/{hashlib.sha256(raw.encode()).hexdigest()}"


def hard_reference(spec):
    return "impedanceCalibration" in spec or "maxReturnViaDistanceMm" in spec


def impedance_error(spec, row):
    # Keep an inclusive decimal tolerance boundary (e.g. 50.1 - 50 == 0.1).
    return float(abs(Decimal(str(row["impedanceOhm"])) - Decimal(str(spec["impedanceOhm"]))))


def _planes(zones, ids, geometry):
    from shapely import Polygon, get_parts, union_all

    copper = [r["id"] for r in geometry.get("stackup", []) if r["type"] == "copper"]
    if (len(ids) not in range(2, 21, 2) or any(type(i) is not int for i in ids)
            or len(set(ids)) != len(ids) or ids[0] != 1 or ids[-1] != 2
            or any(i not in range(15, 47) for i in ids[1:-1]) or (copper and copper != ids)):
        raise ValueError("invalid physical copper order")
    grouped = {}
    for zone in zones:
        shape = Polygon(zone["points_nm"], zone.get("holes_nm", ()))
        if type(zone["layer"]) is not int or shape.is_empty or not shape.is_valid:
            raise ValueError("invalid reference copper")
        grouped.setdefault(zone["layer"], []).append(shape)
    # Separate islands even when they have the same reference net and fill ID.
    return {layer: list(get_parts(union_all(parts))) for layer, parts in grouped.items()}


class _Conductor(NamedTuple):
    site: tuple[int, int]
    layers: list[int]
    radius: float
    hole: float
    kind: str


def _point(item, *, mil=False):
    if mil:
        return round(item["x"] * 25400), round(-item["y"] * 25400)
    return round(item["x"] * 1e6), round(item["y"] * 1e6)


def _conductors(name, ids, geometry, *, mil=False):
    """Baseline NORMAL vias omit layers. Delta vias always include the span."""
    for via in geometry.get("vias", []):
        if via["net"] != name:
            continue
        pair = via.get("layers", None if mil or "blindRule" in via else [1, 2])
        if via.get("unusedInnerLayers") or via.get("plated", True) is not True:
            raise ValueError("unproven via span with unused inner layers or unplated barrel")
        if (type(pair) is not list or len(pair) != 2
                or any(type(i) is not int or i not in ids for i in pair)
                or ids.index(pair[0]) >= ids.index(pair[1])):
            raise ValueError("unproven via span")
        layers = ids[ids.index(pair[0]):ids.index(pair[1]) + 1]
        scale = 25400 if mil else 1e6
        diameter, drill = (round(via[k] * scale) for k in ("diameter", "drill"))
        if not 0 < drill < diameter:
            raise ValueError("unproven via annulus")
        yield _Conductor(_point(via, mil=mil), layers, diameter / 2, drill / 2, "via")
    # A verified concentric round plated through pad also connects layers.
    for pad in geometry.get("pads", []):
        hole = pad.get("hole")
        if (pad["net"] == name and pad["layer"] == 12 and pad.get("plated", True) is True
                and not pad.get("unusedInnerLayers")
                and pad["shape"] in {"ROUND", "CIRCLE", "ELLIPSE", "OVAL"} and pad["width"] == pad["height"]
                and hole and hole["shape"] in {"ROUND", "CIRCLE"} and hole["width"] == hole["height"]
                and not any(pad.get("holeOffset", {}).values()) and 0 < hole["width"] < pad["width"]):
            yield _Conductor(_point(pad), ids, round(pad["width"] * 1e6) / 2,
                             round(hole["width"] * 1e6) / 2, "platedPad")


def _contacts(island, conductor):
    """Require positive overlap with the annulus. The centre may be in a thermal relief."""
    from shapely import Point

    return (island.distance(Point(conductor.site)) < conductor.radius
            and any(math.dist(conductor.site, p) > conductor.hole for p in island.exterior.coords))


def _covers(shape, axis, radius):
    return shape.covers(axis) and shape.boundary.distance(axis) >= radius


def _signal_clearances(signals, planes, rules):
    """Check every crossed reference, including intermediate physical layers."""
    from shapely import Point

    copper = rules.get("safe_clearance_mm")
    drill = rules.get("hole_clearance_mm", 0)
    limits = {}
    for signal in signals:
        crossed = planes.keys() & set(signal.layers)
        if not crossed:
            continue
        if (type(copper) not in (float, int) or not 0 < copper < math.inf
                or type(drill) not in (float, int) or not 0 <= drill < math.inf):
            raise ValueError("missing signal clearance rule")
        limit = max(signal.radius + copper * 1e6, signal.hole + drill * 1e6)
        point = Point(signal.site)
        if any(island.distance(point) < limit for layer in crossed for island in planes[layer]):
            raise ValueError("signal conductor violates reference copper clearance")
        limits[signal.site] = limit
    return limits


def _return_clearances(signals, returns, rules):
    """Check existing copper before allowing reuse, sharing or any additional drilling."""
    if not signals or not returns:
        return
    copper = rules.get("safe_clearance_mm")
    drill = rules.get("hole_clearance_mm", 0)
    holes = rules.get("hole_to_hole_mm", 0)
    if (type(copper) not in (float, int) or not 0 < copper < math.inf
            or any(type(v) not in (float, int) or not 0 <= v < math.inf for v in (drill, holes))):
        raise ValueError("invalid return conductor clearance rule")
    for signal in signals:
        for via in returns:
            if set(signal.layers).isdisjoint(via.layers):
                continue
            required = max(signal.radius + via.radius + copper * 1e6,
                           signal.radius + via.hole + drill * 1e6,
                           signal.hole + via.radius + drill * 1e6,
                           signal.hole + via.hole + holes * 1e6)
            if math.dist(signal.site, via.site) < required:
                raise ValueError("signal and return conductors violate copper or hole clearance")


def _project(axis, radius, islands, ends, limits):
    from shapely import Point, get_coordinates, get_parts

    if not ends:
        for island in islands:
            if _covers(island, axis, radius):
                return island, 0.
        raise ValueError("missing continuous reference copper")
    # Converter arcs have <=500 nm chord error plus nm rounding. This allowance
    # bounds the projection exclusion only, never the physical minimum spacing.
    relief = {v.site: limits[v.site] + 501 for v in ends}
    caps = [Point(p) for p in axis.coords if p not in relief]
    # The straight strip is exact. Test every vertex of each uncovered region
    # against one convex disk, avoiding an inscribed polygon for the antipad.
    strip = axis.buffer(radius, cap_style="flat")
    for island in islands:
        if radius > min(relief.values()) or not all(_covers(island, cap, radius) for cap in caps):
            continue
        excluded = {}
        for gap in get_parts(strip.difference(island)):
            for site, limit in relief.items():
                extent = max(math.dist(site, p) for p in get_coordinates(gap))
                if extent <= limit:
                    excluded[site] = max(excluded.get(site, 0), extent)
                    break
            else:
                break
        else:
            length = sum(excluded.values())
            if length < axis.length:
                return island, length / 1e6
    raise ValueError("missing continuous reference outside via clearance")


def _reference(layer, width, spec, ids, calibration):
    if calibration:
        item = calibration.get((layer, width))
        if item is None:
            raise ValueError("unmatched impedance layer or width")
        error = impedance_error(spec, item)
        if error > spec["impedanceToleranceOhm"]:
            raise ValueError("outside impedance tolerance")
        return item["referenceLayer"], dict(item, errorOhm=error)
    refs = [r for r in spec["referenceLayers"] if abs(ids.index(r) - ids.index(layer)) == 1]
    if len(refs) != 1:
        raise ValueError("missing or ambiguous adjacent reference layer")
    return refs[0], dict(layer=layer, widthMm=width / 1e6, referenceLayer=refs[0])


def _transitions(signals, attached, islands, returns, limit, ids, *, suggest=None):
    evidence = []
    for signal in signals:
        layers = attached[signal.site]
        if len(layers) < 2 or not layers.keys() <= set(signal.layers):
            raise ValueError("unproven signal layer transition")
        refs = [ref for ref in ids if ref in layers.values()]
        row = dict(signalNm=list(signal.site), signalLayers=[i for i in ids if i in layers], referenceLayers=refs)
        if len(refs) == 1:
            evidence.append(dict(row, kind="sharedPlane"))
            continue
        # A reference name or barrel span by itself does not prove a connection.
        choices = [(math.dist(signal.site, via.site), via) for via in returns
                   if set(refs) <= set(via.layers)
                   and math.dist(signal.site, via.site) > signal.radius + via.radius
                   and all(_contacts(islands[ref], via) for ref in refs)]
        nearest = min(choices, default=None)
        if suggest and (not nearest or nearest[0] / 1e6 > limit):
            via = suggest(signal, [islands[ref] for ref in refs])
            distance = math.dist(signal.site, via.site)
            row["previousDistanceMm"] = nearest[0] / 1e6 if nearest else None
        elif not nearest:
            raise ValueError("no return conductor connecting the projected copper islands")
        else:
            distance, via = nearest
        mm = distance / 1e6
        if limit is not None and mm > limit:
            raise ValueError("nearest reachable return exceeds distance limit")
        evidence.append(dict(row, kind=via.kind, returnNm=list(via.site), distanceMm=mm))
    return evidence


def _grounded(name, islands, returns, geometry):
    """Prove each projected island reaches a land through frozen copper only."""
    from shapely import LineString, Point, get_parts, union_all

    copper = {lid: [shape] for lid, shape in islands.items()}
    lands = []
    for pad in geometry.get("pads", []):
        if pad["net"] == name and pad["layer"] in (1, 2) and not pad.get("hole"):
            # An inscribed disk proves contact for every accepted SMD shape and rotation.
            center = Point(_point(pad))
            lands.append((pad["layer"], center))
            copper.setdefault(pad["layer"], []).append(center.buffer(min(pad["width"], pad["height"]) * 5e5))
    for line in geometry.get("lines", []):
        if line["net"] == name:
            axis = LineString([_point(line[key]) for key in ("start", "end")])
            copper.setdefault(line["layer"], []).append(axis.buffer(line["width"] * 5e5))
    parts = [(lid, area) for lid, shapes in copper.items() for area in get_parts(union_all(shapes))]
    reached = {i for i, (lid, part) in enumerate(parts)
               if any(layer == lid and part.contains(p) for layer, p in lands)}
    links = []
    for via in returns:
        touched = {i for i, (lid, part) in enumerate(parts) if lid in via.layers and _contacts(part, via)}
        if via.kind == "platedPad":
            reached.update(touched)
        else:
            links.append(touched)
    while True:
        size = len(reached)
        for group in links:
            if group & reached:
                reached.update(group)
        if len(reached) == size:
            break
    for lid, island in islands.items():
        if not any(parts[i][0] == lid and parts[i][1].covers(island.representative_point()) for i in reached):
            raise ValueError("reference island cannot reach a reference net pad")


def project_reference(name, spec, ids, zones, geometry, plan):
    """Rebuild projection and return paths from frozen copper and the actual added lines."""
    from shapely import LineString

    if spec["referenceNet"] not in geometry["nets"]:
        raise ValueError("unknown reference network")
    planes = _planes(zones, ids, geometry)
    calibration = {}
    for row in spec.get("impedanceCalibration", []):
        if row["source"].startswith("microstrip-v1/"):
            _, mm, dk, _ = row["source"].split("/")
            stack = geometry.get("stackup")
            if not stack or row["source"] != calibration_source(stack, row, mm, dk):
                raise ValueError("calibration does not match physical stack or field data")
        layer, ref = row["layer"], row["referenceLayer"]
        if layer not in ids or abs(ids.index(ref) - ids.index(layer)) != 1:
            raise ValueError("calibration requires a physical adjacent reference")
        calibration[layer, round(row["widthMm"] * 1e6)] = row

    traces = []
    sites = set()
    for line in plan["lines"]:
        if line["net"] == name:
            points = [(round(line["x" + i] * 25400), round(-line["y" + i] * 25400)) for i in ("1", "2")]
            sites.update(points)
            traces.append((line["layer"], round(line["width"] * 25400), points))

    signals = list(_conductors(name, ids, plan, mil=True))
    if signals and not traces:
        raise ValueError("no added trace to verify signal transition")
    signals.extend(v for v in _conductors(name, ids, geometry) if v.site in sites)
    attached = {v.site: {} for v in signals}
    if len(attached) != len(signals):
        raise ValueError("ambiguous signal via stack")
    # Include a pre-existing trace only when it terminates at a transition
    # touched by this delta. Its length is not part of added-copper metrics.
    added = len(traces)
    for old in geometry.get("lines", []):
        if old["net"] == name:
            points = [_point(old[k]) for k in ("start", "end")]
            if any(p in attached for p in points):
                traces.append((old["layer"], round(old["width"] * 1e6), points))

    sections, islands = [], {}
    limits = _signal_clearances(signals, planes, geometry.get("rules", {}))
    for index, (layer, width, points) in enumerate(traces):
        if type(layer) is not int or layer not in ids or width <= 0 or points[0] == points[1]:
            raise ValueError("invalid constrained trace")
        ref, section = _reference(layer, width, spec, ids, calibration)
        for p in points:
            if p in attached:
                attached[p][layer] = ref
        ends = [v for v in signals if v.site in points and ref in v.layers]
        axis = LineString(points)
        island, excluded = _project(axis, width / 2, planes[ref], ends, limits)
        if islands.setdefault(ref, island) is not island:
            raise ValueError("disconnected reference islands")
        if index < added:
            sections.append(dict(section, lengthMm=axis.length / 1e6, viaClearanceMm=excluded))

    returns = list(_conductors(spec["referenceNet"], ids, geometry))
    _return_clearances(signals, returns, geometry.get("rules", {}))
    return signals, attached, islands, returns, sections


def check_reference(name, spec, ids, zones, geometry, plan):
    signals, attached, islands, returns, sections = project_reference(name, spec, ids, zones, geometry, plan)
    limit = spec.get("maxReturnViaDistanceMm")
    changes = _transitions(signals, attached, islands, returns, limit, ids)
    if islands:
        _grounded(spec["referenceNet"], islands, returns, geometry)
    peak = max((r["distanceMm"] for r in changes if "distanceMm" in r), default=None)
    result = dict(referenceNet=spec["referenceNet"], sections=sections, returnTransitions=changes,
                  worstReturnDistanceMm=peak, maxReturnViaDistanceMm=limit)
    penalty = (peak or 0.) / (limit or 1.)
    if spec.get("impedanceCalibration"):
        error = max((r["errorOhm"] for r in sections), default=None)
        result.update(worstImpedanceErrorOhm=error, impedanceToleranceOhm=spec["impedanceToleranceOhm"])
        penalty += (error or 0.) / spec["impedanceToleranceOhm"]
    return result, penalty
