"""Local via estimates for a verified mil delta on frozen mm geometry.

Only baseline copper can establish a return. The caller checks board identity,
protected copper, routing and fabrication rules before extracting these elements.
"""
import math

from scipy.constants import epsilon_0, mu_0
from shapely import LineString, Point, get_parts, union_all

from .constraints import _conductors, _covers, _grounded, _planes, _point, _return_clearances, _signal_clearances
from .electrical import _positive, _reference_areas, validate_intent


class ReferenceGap(ValueError):
    """Reference copper is missing beyond the allowed transition approximation."""

    def __init__(self, net, layer, reference, missing):
        super().__init__("missing reference away from a transition")
        self.details = dict(net=net, layer=layer, referenceLayer=reference, uncoveredAreaMm2=missing.area/1e12)


def _stack(geometry, ids):
    stack = geometry.get("stackup", [])
    if (len(stack) != 2 * len(ids) - 1 or geometry["rules"].get("copper_stack", ids) != ids
            or any(row["type"] != ("dielectric" if i % 2 else "copper")
                   or not _positive(row.get("thickness_mm")) for i, row in enumerate(stack))):
        raise ValueError("invalid via stack or thickness")
    if any("zIndex" in row for row in stack):
        order = [row.get("zIndex") for row in stack]
        if any(type(z) is not int for z in order) or order != sorted(set(order)):
            raise ValueError("invalid via stack order")
    centers = {}
    height = 0.
    for row in stack:
        if row["type"] == "copper":
            centers[row["id"]] = height + row["thickness_mm"] / 2
        elif not _positive(row.get("permittivity")) or row["permittivity"] < 1:
            raise ValueError("unknown dielectric permittivity")
        height += row["thickness_mm"]
    return centers


def _returns(geometry, ids, ref, refs, signals):
    planes = _planes(_reference_areas(geometry, ref, refs, require_fill=True), ids, geometry)
    # A lone strip between antipads can bridge two banks of overlapping
    # tracks. Count its inscribed copper, but never infer a plane from it.
    islands = {}
    for layer in refs:
        strips = [LineString([_point(line["start"]), _point(line["end"])]).buffer(
            line["width"] * 5e5, cap_style="flat") for line in geometry["lines"]
            if line["net"] == ref and line["layer"] == layer and _positive(line["width"])]
        shape = union_all([*planes.get(layer, []), *strips])
        if not planes.get(layer) or shape.geom_type != "Polygon":
            raise ValueError("expected one continuous reference island on each layer")
        islands[layer] = shape
    rules = geometry["rules"]
    if not all(_positive(rules.get(k)) for k in ("safe_clearance_mm", "hole_clearance_mm", "hole_to_hole_mm")):
        raise ValueError("missing via clearance rules")
    _signal_clearances(signals, planes, rules)
    # The inscribed rectangles used to prove coverage omit the round track caps.
    for line in geometry["lines"]:
        if line["net"] != ref:
            continue
        if not _positive(line["width"]) or line["layer"] not in ids:
            raise ValueError("invalid reference track")
        axis = LineString([_point(line["start"]), _point(line["end"])])
        for via in signals:
            if line["layer"] in via.layers:
                limit = max(via.radius + rules["safe_clearance_mm"] * 1e6, via.hole + rules["hole_clearance_mm"] * 1e6)
                if axis.distance(Point(via.site)) < limit + line["width"] * 5e5:
                    raise ValueError("reference track violates via clearance")

    for pad in geometry["pads"]:
        if pad["net"] == ref and (pad["shape"] not in {"ROUND", "RECT", "CIRCLE", "ELLIPSE", "OVAL", "ROUNDRECT"}
                                  or not _positive(pad["width"]) or not _positive(pad["height"])):
            raise ValueError("unsupported reference pad")
    returns = list(_conductors(ref, ids, geometry))
    _return_clearances(signals, returns, rules)
    rows = [via for via in geometry["vias"] if via["net"] == ref]
    choices = {}
    for row, via in zip(rows, (item for item in returns if item.kind == "via"), strict=True):
        key = row.get("id")
        if via.layers != ids or not all(_covers(shape, Point(via.site), via.radius) for shape in islands.values()):
            continue
        if type(key) is not str or not key.strip() or key in choices:
            raise ValueError("missing or ambiguous return via ID")
        choices[key] = via
    if not choices:
        raise ValueError("no existing through return via covered on both reference layers")
    _grounded(ref, islands, returns, geometry)
    return choices, islands


def projection(plan, geometry, net, *, aperture_mm):
    """Bound unreferenced copper to declared local transition windows.

    Windows only describe the scope of the approximation. Missing copper
    inside a window remains missing, including at blind-hole projections.
    """
    spec = geometry["electricalIntent"]["nets"][net]
    ids = [c["id"] for c in geometry["copper_layers"]]
    refs = spec["referenceLayers"]
    if not _positive(aperture_mm) or len(refs) != 2:
        raise ValueError("invalid transition window or reference layers")
    _, islands = _returns(geometry, ids, spec["referenceNet"], refs, [])
    sections = []
    for layer in ids:
        traces = [r for r in plan["lines"] if r["net"] == net and r["layer"] == layer]
        if not traces:
            continue
        ref = min(refs, key=lambda i: abs(ids.index(i)-ids.index(layer)))
        axes = [LineString([(r["x"+k]*25400, -r["y"+k]*25400) for k in ("1", "2")]) for r in traces]
        copper = union_all([axis.buffer(r["width"]*12700) for r, axis in zip(traces, axes, strict=True)])
        missing = copper.difference(islands[ref])
        sites = [Point(_point(v, mil=True)) for v in plan["vias"] if v["net"] == net and layer in v["layers"]]
        if not missing.is_empty:
            windows = union_all([p.buffer(aperture_mm*1e6) for p in sites])
            if not windows.covers(missing) or any(not any(g.covers(p) for p in sites) for g in get_parts(missing)):
                raise ReferenceGap(net, layer, ref, missing)
        sections.append(dict(layer=layer, referenceLayer=ref, uncoveredAreaMm2=missing.area/1e12,
                             uncoveredAxisMm=union_all(axes).difference(islands[ref]).length/1e6))
    return sections


def _elements(via, ret, distance, length, dk, plating, rho):
    # Both drills are pre-plating diameters. The copper wall grows inward as
    # in scripts/lceda_return.discretize. All dimensions here are in mm.
    a, b = via.hole / 1e6, ret.hole / 1e6
    if plating >= min(a, b):
        raise ValueError("plating closes the drill")
    area = math.pi * plating * (2 * a - plating)
    return_area = math.pi * plating * (2 * b - plating)
    # Bipolar coordinates for parallel cylinders, extended to unequal radii.
    # For a=b, g=acosh(distance/(2*a))/pi as in lceda_nova_pdn.ac_model.
    # TEM duality gives L'C'=mu*epsilon for this uniform approximation.
    g = math.acosh((distance**2 - a**2 - b**2) / (2 * a * b)) / math.tau
    if min(area, return_area) <= 0:
        raise ValueError("unresolved via wall area")
    values = dict(lengthMm=length, drillMm=2*a, returnDrillMm=2*b, areaMm2=area,
                  resistanceOhm=rho * length * 1e3 / area, returnResistanceOhm=rho * length * 1e3 / return_area,
                  inductanceH=mu_0 * g * length * 1e-3, capacitanceF=epsilon_0 * dk * length * 1e-3 / g,
                  effectivePermittivity=dk, platingMm=plating, resistivityOhmM=rho)
    if not all(_positive(value) for value in values.values()):
        raise ValueError("invalid via model values")
    return values


def extract(plan, geometry, net, *, plating_mm, max_distance_mm) -> list[dict]:
    """Keep plan order. R is the signal barrel only, return R covers the same height.

    Each pair is a separate local approximation. Do not add shared return
    resistances as independent passive components in a common return network.
    """
    coverage = geometry.get("coverage", {})
    if (plan.get("unit") != "mil" or geometry.get("units") != "mm" or geometry.get("source_units") != "mil"
            or geometry.get("strip_copper") or coverage.get("unverified") or coverage.get("dropped")
            or geometry.get("arcs") or geometry.get("keepouts") or geometry.get("regions")):
        raise ValueError("incomplete frozen geometry or wrong units")
    if not _positive(plating_mm) or not _positive(max_distance_mm):
        raise ValueError("invalid plating or return distance")
    spec = validate_intent(geometry.get("electricalIntent"), geometry["nets"]).get(net, {})
    ref, refs = spec.get("referenceNet"), spec.get("referenceLayers", [])
    ids = [layer["id"] for layer in geometry["copper_layers"]]
    if ref not in geometry["nets"] or len(refs) != 2 or not set(refs) <= set(ids):
        raise ValueError("missing reference net or layers")
    centers = _stack(geometry, ids)
    signals = list(_conductors(net, ids, {"vias": plan["vias"]}, mil=True))
    if not signals:
        return []
    choices, _ = _returns(geometry, ids, ref, refs, signals)
    limit = min(max_distance_mm, spec.get("maxReturnViaDistanceMm", max_distance_mm))
    rho = spec.get("resistivityOhmM", 1.724e-8)
    attached = {}
    for line in plan["lines"]:
        if line["net"] == net:
            for i in ("1", "2"):
                point = _point(dict(x=line["x"+i], y=line["y"+i]), mil=True)
                attached.setdefault(point, set()).add(line["layer"])
    result = []
    for via in signals:
        start, end = via.layers[0], via.layers[-1]
        if attached.get(via.site) != {start, end}:
            raise ValueError("signal via span does not match its track endpoints")
        distance, key = min((math.dist(via.site, ret.site) / 1e6, key) for key, ret in choices.items())
        if distance > limit:
            raise ValueError("return via exceeds distance limit")
        layers = geometry["stackup"][2 * ids.index(start) + 1:2 * ids.index(end):2]
        dk = sum(x["thickness_mm"] * x["permittivity"] for x in layers) / sum(x["thickness_mm"] for x in layers)
        ret = choices[key]
        row = _elements(via, ret, distance, centers[end] - centers[start], dk, plating_mm, rho)
        result.append(dict(row, net=net, signalNm=list(via.site), layers=[start, end],
                           referenceNet=ref, referenceLayers=list(refs), returnId=key, returnNm=list(ret.site),
                           returnLayers=[ids[0], ids[-1]], returnLengthMm=centers[ids[-1]] - centers[ids[0]],
                           returnDistanceMm=distance, maxReturnDistanceMm=limit,
                           resistivitySource="electricalIntent" if "resistivityOhmM" in spec else "assumed bulk copper at 20 C",
                           model="Local two-cylinder TEM estimate over copper center span, thickness-weighted stack Dk. "
                                 "Assumed inward plating and DC walls. Return resistance covers only the matched span. "
                                 "Omits end fields, pads, plane spreading and shared-return coupling."))
    return result
