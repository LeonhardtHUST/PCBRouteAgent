"""Review-only additions to a frozen, grounded horizontal GND raster."""
from collections import defaultdict
from itertools import groupby, pairwise

from shapely import LineString, Point, box, union_all

from .constraints import _conductors, _covers, _point
from .electrical import _positive, validate_intent
from .return_vias import _obstacles, _outline
from .via_loop import _returns, _stack, projection


def _gaps(geometry, layer):
    """Repeated, aligned breaks in overlapping equal-width rows, in nm."""
    rows = defaultdict(list)
    widths = set()
    for line in geometry["lines"]:
        if line["layer"] != layer or line["net"] != "GND":
            continue
        (a, y), (b, v) = sorted(_point(line[k]) for k in ("start", "end"))
        if a == b or y != v or line.get("locked"):
            raise ValueError("unsupported or locked GND raster")
        widths.add(round(line["width"] * 1e6))
        rows[y].append((a, b))
    pitch = {b-a for a, b in pairwise(sorted(rows))}
    if len(widths) != 1 or len(pitch) != 1 or not 0 < min(pitch) < min(widths):
        raise ValueError("irregular GND raster")
    width, step = min(widths), min(pitch)
    gaps = defaultdict(list)
    for y in sorted(rows, reverse=True):
        for (_, left), (right, _) in pairwise(sorted(rows[y])):
            if right < left:
                raise ValueError("overlapping horizontal GND segments")
            if right-left > width:
                gaps[left, right].append(y)
    for (left, right), ys in gaps.items():
        # Distinct apertures can share X coordinates. Split at each unbroken row.
        for _, group in groupby(enumerate(ys), key=lambda p: p[1] + p[0]*step):
            run = [y for _, y in group]
            if len(run) >= 2:
                yield left, right, run, width


def _slice(source, layer, ids):
    """Filter validated obstacles to the actual physical span, including buried drills."""
    def crosses(via):
        a, b = via.get("layers", [1, 2])
        return ids.index(a) <= ids.index(layer) <= ids.index(b)

    return dict(source, lines=[r for r in source["lines"] if r["layer"] == layer],
                vias=[r for r in source["vias"] if crosses(r)],
                zones=[r for r in source.get("zones", []) if r["layer"] == layer],
                pads=[r for r in source.get("pads", []) if r["layer"] in (12, layer) or r.get("hole")])


def apply_lines(geometry, lines):
    """Append verified mil patch lines to a copy of the baseline in mm."""
    added = []
    for line in lines:
        if (geometry["units"] != "mm" or line["net"] != "GND" or line["y1"] != line["y2"]
                or line["x1"] >= line["x2"] or not _positive(line["width"])):
            raise ValueError("expected incremental horizontal GND lines")
        y = -line["y1"] * .0254
        added.append(dict(net="GND", layer=line["layer"], width=line["width"] * .0254,
                          start=dict(x=line["x1"] * .0254, y=y), end=dict(x=line["x2"] * .0254, y=y)))
    return dict(geometry, lines=geometry["lines"] + added)


def _signals(plan, geometry, net, ids):
    rules = geometry["rules"].get("blind_vias", {})
    for via in [*geometry["vias"], *plan["vias"]]:
        if "blindRule" in via and rules.get(via["blindRule"]) != via["layers"]:
            raise ValueError("blind rule and physical span disagree")
    attached = defaultdict(set)
    for line in plan["lines"]:
        if line["net"] == net:
            for k in ("1", "2"):
                point = _point(dict(x=line["x"+k], y=line["y"+k]), mil=True)
                attached[point].add(line["layer"])
    signals = list(_conductors(net, ids, plan, mil=True))
    if any(attached[v.site] != {v.layers[0], v.layers[-1]} for v in signals):
        raise ValueError("signal via span does not match track endpoints")
    return signals


def _windows(plan, geometry, net, *, aperture_mm):
    """Group validated bridges by reference layer and blind via, preserving raster order."""
    ids = [r["id"] for r in geometry["copper_layers"]]
    rules = geometry["rules"]
    spec = validate_intent(geometry.get("electricalIntent"), geometry["nets"]).get(net, {})
    refs = spec.get("referenceLayers", [])
    if (plan.get("unit") != "mil" or spec.get("referenceNet") != "GND" or len(refs) != 2
            or not set(refs) <= set(ids[1:-1]) or rules.get("copper_stack") != ids
            or rules.get("constraint_fallbacks") or not _positive(aperture_mm)
            or not all(_positive(rules.get(k)) for k in ("safe_clearance_mm", "hole_clearance_mm",
                       "copper_edge_clearance_mm", "min_track_width_mm", "max_track_width_mm"))):
        raise ValueError("invalid patch units, reference layers or clearance rules")
    _stack(geometry, ids)
    board, edge = _outline(geometry)
    copper, hole = rules["safe_clearance_mm"] * 1e6, rules["hole_clearance_mm"] * 1e6
    # Validate every obstacle before taking layer slices, including unknown layers.
    list(_obstacles(geometry, plan, ids, "GND", copper, hole))
    signals = _signals(plan, geometry, net, ids)
    _, islands = _returns(geometry, ids, "GND", refs, signals)
    before = projection(plan, geometry, net, aperture_mm=aperture_mm)
    windows = defaultdict(list)
    for layer in refs:
        if any(r["layerId"] == layer and (r["locked"] or not r["use"]) for r in geometry.get("layers", [])):
            raise ValueError("locked or disabled reference layer")
        targets = {r["layer"] for r in before if r["referenceLayer"] == layer and r["uncoveredAreaMm2"]}
        sites = [v for v in signals if layer not in v.layers and
                 {v.layers[0], v.layers[-1]} <= targets and (1 in v.layers or 2 in v.layers)]
        if not sites:
            continue
        traces = [LineString([(r["x"+k]*25400, -r["y"+k]*25400) for k in ("1", "2")]).buffer(r["width"]*12700)
                  for r in plan["lines"] if r["net"] == net and r["layer"] in targets]
        missing = union_all(traces).difference(islands[layer])
        obstacles = list(_obstacles(_slice(geometry, layer, ids), _slice(plan, layer, ids), ids, "GND", copper, hole))
        for x1, x2, ys, width in _gaps(geometry, layer):
            opening = box(x1, ys[-1]-width/2, x2, ys[0]+width/2)
            local = [v for v in sites if opening.contains(Point(v.site)) and missing.covers(Point(v.site))]
            if len(local) != 1:
                continue
            via = local[0]
            window = Point(via.site).buffer(aperture_mm*1e6)
            for y in ys:
                axis = LineString([(x1, y), (x2, y)])
                if not axis.buffer(width/2, cap_style="flat").intersection(missing).area:
                    continue
                if (not rules["min_track_width_mm"] <= width/1e6 <= rules["max_track_width_mm"]
                        or not _covers(board, axis, width/2 + edge + rules["copper_edge_clearance_mm"]*1e6)
                        or any(axis.distance(shape) < width/2 + distance for shape, distance in obstacles)
                        or not window.covers(axis)):
                    raise ValueError("unsafe reference patch clearance or extent")
                side = "top" if 1 in via.layers else "bottom"
                windows[layer, via.site, side].append(dict(net="GND", layer=layer, width=width/25400,
                                                           x1=x1/25400, x2=x2/25400, y1=-y/25400, y2=-y/25400))
    return before, windows


def propose(plan, geometry, net, *, aperture_mm):
    """Given a verified mil delta and matching baseline, propose only new GND lines.

    The caller verifies source identity and protected copper. Both projections
    describe geometry only. The proposed lines require independent authorization.
    """
    before, windows = _windows(plan, geometry, net, aperture_mm=aperture_mm)
    lines = [line for group in windows.values() for line in group]
    patched = apply_lines(geometry, lines)
    after = projection(plan, patched, net, aperture_mm=aperture_mm)
    return dict(unit="mil", lines=lines, before=before, after=after, applied=False, simulation=False)
