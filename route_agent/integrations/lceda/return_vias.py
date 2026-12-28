"""Review-only through-via suggestions for a converted geometry and a mil delta."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from shapely import LineString, Point, Polygon

from .constraints import _Conductor, _conductors, _covers, _grounded, _point, _transitions, project_reference
from .electrical import _positive, _reference_areas, validate_intent
from .request import parse_object


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _outline(geometry):
    """LCEDA outline coordinates are still in source mil, with positive Y upward."""
    outline, = geometry.get("outlines", [])
    path, width = outline.get("path", []), outline.get("width")
    if path[:1] == ["R"] and len(path) in (6, 7) and all(v == 0 for v in path[5:]):
        x, y, w, h = path[1:5]
        if not (_positive(w) and _positive(h)):
            raise ValueError("invalid board rectangle")
        points = [(x, y), (x+w, y), (x+w, y-h), (x, y-h)]
    elif path[2:3] == ["L"] and path[:2] == path[-2:]:
        values = [v for v in path if v != "L"]
        points = list(zip(values[::2], values[1::2], strict=True))
    else:
        raise ValueError("expected one closed straight board outline")
    board = Polygon([(round(x * 25400), round(-y * 25400)) for x, y in points])
    if not board.is_valid or board.is_empty or not _positive(width):
        raise ValueError("invalid board outline")
    return board, width * 12700


def _rules(rules, ids):
    routing = rules.get("routing_layers", [])
    if (rules.get("copper_stack") != ids or any(type(i) is not int for i in rules["copper_stack"])
            or any(type(i) is not int for i in routing) or not {1, 2} <= set(routing) <= set(ids)
            or rules.get("constraint_fallbacks")):
        raise ValueError("unproven through-via stack or rules")

    def nm(key):
        value = rules.get(key + "_mm")
        if not _positive(value):
            raise ValueError(f"missing or invalid {key} rule")
        return value * 1e6

    def size(key):
        result = round(nm(key))
        if not nm("min_" + key) <= result <= nm("max_" + key):
            raise ValueError(f"{key} outside fabrication limits")
        return result

    diameter, drill = size("via_diameter"), size("via_drill")
    if diameter - drill < 2 * nm("min_via_annular_width"):
        raise ValueError("insufficient return via annulus")
    return (diameter, drill, nm("safe_clearance"), nm("hole_clearance"),
            nm("hole_to_hole"), nm("copper_edge_clearance"))


def _obstacles(geometry, plan, ids, net, copper, hole):
    """Return (shape, required centre distance) on every layer of a through via."""
    coverage = geometry.get("coverage", {})
    if (geometry.get("units") != "mm" or geometry.get("source_units") != "mil"
            or geometry.get("arcs") != [] or geometry.get("keepouts") or geometry.get("regions")
            or geometry.get("strip_copper") or coverage.get("unverified") or coverage.get("dropped")
            or any(type(geometry.get(key)) is not list for key in ("lines", "vias", "pads"))
            or ("zones" not in geometry and "POURED" not in coverage.get("absentInSourceAndSnapshot", []))):
        raise ValueError("incomplete or unsupported obstacle geometry")
    nets = geometry["nets"]

    def check(row, *, pad=False):
        layer = row["layer"]
        if (type(layer) is not int or (layer not in ids and not (pad and layer == 12))
                or row["net"] not in nets):
            raise ValueError("unknown obstacle layer or net")

    for zone in geometry.get("zones", []):
        check(zone)
        area = Polygon(zone["points_nm"], zone.get("holes_nm", ()))
        if (not area.is_valid or area.is_empty or type(zone.get("fillId")) is not str
                or not zone["fillId"].strip()):
            raise ValueError("invalid frozen copper fill")
        if zone["net"] != net:
            yield area, copper
    for source, mil in ((geometry, False), (plan, True)):
        for line in source["lines"]:
            check(line)
            if not _positive(line["width"]):
                raise ValueError("invalid line width")
            if mil:
                points = [(round(line["x" + i] * 25400), round(-line["y" + i] * 25400)) for i in ("1", "2")]
            else:
                points = [_point(line[k]) for k in ("start", "end")]
            if line["net"] != net:
                yield LineString(points), copper + line["width"] * (12700 if mil else 5e5)
        for via in source["vias"]:
            if via["net"] not in nets or not _positive(via["diameter"]) or not _positive(via["drill"]):
                raise ValueError("unknown via network or dimensions")
            item, = _conductors(via["net"], ids, {"vias": [via]}, mil=mil)
            yield Point(item.site), max(copper + item.radius, hole + item.hole)
    for pad in geometry["pads"]:
        check(pad, pad=True)
        if (pad["shape"] not in {"ROUND", "RECT", "CIRCLE", "ELLIPSE", "OVAL", "ROUNDRECT"}
                or not _positive(pad["width"]) or not _positive(pad["height"])):
            raise ValueError("unsupported pad geometry")
        # Circumscribed disks enclose rotated pads, slots and offset drills.
        centre = Point(_point(pad))
        yield centre, copper + math.hypot(pad["width"], pad["height"]) * 5e5
        drill = pad.get("hole")
        if drill is not None:
            if not _positive(drill["width"]) or not _positive(drill["height"]):
                raise ValueError("invalid pad drill")
            offset = pad.get("holeOffset", {"x": 0, "y": 0})
            yield centre, (hole + math.hypot(offset["x"], offset["y"]) * 1e6
                           + math.hypot(drill["width"], drill["height"]) * 5e5)


def _sites(origin, start, limit):
    """Bound the search and test exact nm distances after coordinate rounding."""
    if start > limit:
        return
    sites = set()
    for i in range(33):
        radius = start + (limit - start) * i / 32
        for j in range(64):
            angle = math.tau * j / 64
            site = (origin[0] + round(radius * math.cos(angle)), origin[1] + round(radius * math.sin(angle)))
            if start <= math.dist(origin, site) <= limit:
                sites.add(site)
    yield from sorted(sites, key=lambda p: (math.dist(origin, p), p))


def _planner(net, limit, ids, geometry, plan, proposed):
    """Validate all frozen geometry even if the transition needs no new hole."""
    board, stroke = _outline(geometry)
    diameter, drill, gap, drill_gap, hole_gap, edge = _rules(geometry["rules"], ids)
    radius = diameter / 2
    copper = max(radius + gap, drill / 2 + drill_gap)
    hole = max(radius + drill_gap, drill / 2 + hole_gap)
    margin = stroke + max(radius + edge, drill / 2 + drill_gap)
    inventory = list(_obstacles(geometry, plan, ids, net, copper, hole))

    def suggest(signal, islands):
        start = max(copper + signal.radius, hole + signal.hole)
        origin = Point(signal.site)
        obstacles = [(shape, clearance) for shape, clearance in inventory
                     if shape.distance(origin) <= limit + clearance]

        def inside(point):
            return all(_covers(island, point, radius) for island in islands)

        def suggestion(site):
            return _Conductor(site, ids, radius, drill / 2, "suggestedVia")

        for via in proposed:
            site = via["x"], via["y"]
            if via["net"] == net and math.dist(signal.site, site) <= limit and inside(Point(site)):
                return suggestion(site)
            obstacles.append((Point(site), max(copper + via["diameter"] / 2, hole + via["drill"] / 2)))
        for site in _sites(signal.site, start, limit):
            point = Point(site)
            if (_covers(board, point, margin) and inside(point)
                    and all(shape.distance(point) >= clearance for shape, clearance in obstacles)):
                proposed.append(dict(net=net, layers=[1, 2], x=site[0], y=site[1], diameter=diameter, drill=drill))
                return suggestion(site)
        raise ValueError(f"no feasible return via in bounded search for {net} near {signal.site} nm")

    return suggest


def plan_return_vias(plan, geometry):
    """Inputs must come from a verified conversion and an additive candidate delta."""
    if set(plan) != {"unit", "lines", "vias"} or plan["unit"] != "mil":
        raise ValueError("expected LCEDA mil plan")
    specs = validate_intent(geometry["electricalIntent"], geometry["nets"])
    ids = [layer["id"] for layer in geometry["copper_layers"]]
    proposed, evidence = [], {}
    for name, spec in sorted(specs.items()):
        if "maxReturnViaDistanceMm" not in spec:
            continue
        net, refs, limit = spec["referenceNet"], spec["referenceLayers"], spec["maxReturnViaDistanceMm"]
        zones = _reference_areas(geometry, net, refs, require_fill=True)
        if set(refs) != {z["layer"] for z in zones} or not set(refs) <= set(ids):
            raise ValueError("unproven reference plane")
        signals, attached, islands, returns, _ = project_reference(name, spec, ids, zones, geometry, plan)
        # Proposed barrels may never supply the proof of grounding.
        _grounded(net, islands, returns, geometry)

        suggest = _planner(net, limit * 1e6, ids, geometry, plan, proposed)
        evidence[name] = _transitions(signals, attached, islands, returns, limit, ids, suggest=suggest)
    if not evidence:
        raise ValueError("missing maxReturnViaDistanceMm target")
    return dict(scope="offline-review", simulation=False, applied=False, unit="nm", vias=proposed, perNet=evidence,
                inputDigest=hashlib.sha256(_encode([geometry, plan])).hexdigest())


def verify_return_vias(plan, geometry, report):
    expected = plan_return_vias(plan, geometry)
    if _encode(expected) != _encode(report):
        raise ValueError("return via review mismatch")
    return expected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--geometry", type=Path, required=True)
    parser.add_argument("--delta", type=Path, required=True)
    parser.add_argument("--verify", type=Path, help="recompute and compare an archived review")
    args = parser.parse_args(argv)
    try:
        geometry = parse_object(args.geometry.read_bytes())
        plan = parse_object(args.delta.read_bytes())["plan"]
        if args.verify:
            result = verify_return_vias(plan, geometry, parse_object(args.verify.read_bytes()))
        else:
            result = plan_return_vias(plan, geometry)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        print(json.dumps(dict(status="rejected", reason=str(exc))))
        return 1
    print(_encode(result).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
