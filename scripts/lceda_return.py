"""Extract a short pair of top-to-bottom routes and solve local 3D return currents."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
from scipy.constants import c
from shapely import LineString, Point, box, clip_by_rect, prepare

if __package__:
    from . import lceda_board_sweep_geometry as geometry
    from . import lceda_return_peec as peec
    from .lceda_coupon_sim import digest, read, require
else:
    import lceda_board_sweep_geometry as geometry
    import lceda_return_peec as peec
    from lceda_coupon_sim import digest, read, require

MIL = geometry.MIL / 1000  # metres
FREQUENCIES = [1e7, 1e8, 5e8]
PITCH_MM = [.48, .38, .30, .25]
LIMITS = dict(maxAbsS=1e-6, maxAbsCurrentA=1e-6, maxKclA=1e-9, maxReciprocity=1e-8, maxSingular=1+1e-7)
REFINEMENT = dict(maxDeltaS=.01, maxViaDeltaA=.002)


def route(net):
    """Walk from a unique top pad to a unique bottom pad through one full via."""
    require(not net["pours"] and not net["ratlines"] and len(net["vias"]) == 1
            and sorted(p["Layer"] for p in net["pads"]) == [1, 2], "expected two SMDs and one via")
    links, pins = geometry.graph(net)
    pads = sorted(net["pads"], key=lambda p: p["Layer"])
    require(len(pins) == 2, "ambiguous pad contact")
    path = geometry.route(links, *(pins[p["pin"]] for p in pads))
    require(path and not path[1], "missing simple pin-to-pin path")
    via, = net["vias"]
    lines, ports = [], []
    for node, other, line in path[0]:
        layer = line["layer"]
        require(layer in (1, 2), "unsupported internal branch")
        points = [(via["X"], via["Y"]) if n == via["PrimitiveId"] else tuple(n[1:]) for n in (node, other)]
        original = line.get("nodesMil", line["xyMil"])
        require(any(all(math.dist(p, q) <= 1e-8 for p, q in zip(points, xy)) for xy in (original, original[::-1])),
                "off-centre via")
        lines.append(dict(id=line["id"], layer=layer, xyMil=points, widthMil=line["widthMil"]))
    layers = [l["layer"] for l in lines]
    require(sorted(set(layers)) == [1, 2] and layers == sorted(layers), "unsupported via span")
    for pad, point in zip(pads, (lines[0]["xyMil"][0], lines[-1]["xyMil"][1])):
        ports.append(dict(pin=pad["pin"], id=pad["PrimitiveId"], layer=pad["Layer"], xyMil=point))
    return dict(lines=lines, ports=ports, via=via)


def planes(data, order, pours, reference):
    require(len(order) >= 7 and reference in data and not data[reference]["ratlines"], "missing return stack or net")
    result = {}
    for layer in (order[2], order[-3]):
        fills = {k: pours[k] for k, i in data[reference]["pours"] if i == layer}
        require(fills, "missing reference copper")
        result[layer] = geometry.ground(dict(POUR={k: dict(netName="GND", layerId=15) for k in fills}, POURED=fills))
    return result


def window(data, pair, reference, ground, margin_mm, *, envelope_mil=None):
    require(len(set(pair) | {reference}) == 3 and all(k in data for k in pair), "unknown or repeated net")
    paths = [route(data[k]) for k in pair]
    points = np.array([xy for p in paths for l in p["lines"] for xy in l["xyMil"]])
    margin = margin_mm / geometry.MIL
    require(0 < margin < math.inf, "invalid cutout")
    runs = box(*points.min(axis=0), *points.max(axis=0))
    if envelope_mil is not None:
        # Freeze the same electrodes and reference cutout as the traces move.
        require(len(envelope_mil) == 4 and all(math.isfinite(x) for x in envelope_mil)
                and envelope_mil[0] < envelope_mil[2] and envelope_mil[1] < envelope_mil[3]
                and box(*envelope_mil).covers(runs), "PEEC envelope clips route")
        runs = box(*envelope_mil)
    x, y, u, v = runs.bounds
    bounds = box(x-margin, y-margin, u+margin, v+margin)
    region = {}
    for layer, plane in ground.items():
        copper = clip_by_rect(plane, *bounds.bounds)
        if not copper.is_valid:
            copper = plane.intersection(bounds)
        require(not copper.is_empty, "empty local reference")
        prepare(copper)
        region[layer] = copper
        for path in paths:
            via = path["via"]
            pt = Point(via["X"], via["Y"])
            radius = via["diskDrillMil"]/2 if layer in via["unused"] else via["Diameter"]/2
            require(pt.distance(copper) > radius + .02, "reference touches signal via")
    connections = []
    for v in data[reference]["vias"]:
        pt = Point(v["X"], v["Y"])
        if bounds.contains(pt) and all(i not in v["unused"] for i in region):
            require(all(p.contains(pt) for p in region.values()), "unverified reference via contact")
            connections.append(v)
    require(connections, "no return via contacting both actual fills")
    return paths, region, connections


def axis(lo, hi, pitch, anchors):
    fixed = sorted({lo, hi, *anchors})
    grid = [lo]
    for a, b in zip(fixed, fixed[1:]):
        require(b-a > .001 and (b-a)/pitch < 100, "degenerate or oversized grid")
        grid.extend(np.linspace(a, b, math.ceil((b-a)/pitch)+1)[1:])
    faces = [lo, *((a+b)/2 for a, b in zip(grid, grid[1:])), hi]
    return grid, list(zip(faces, faces[1:]))


def reference_contacts(paths, region):
    """Avoid a nanometre-wide cell between a rounded LINE end and its opposite port.

    Only the sheet electrode may use the more precise coordinate. Keep trace
    endpoints and barrels fixed, and require copper under the entire shift.
    """
    result = []
    for path in paths:
        ports = path["ports"]
        for port, other, copper in zip(ports, reversed(ports), region.values(), strict=True):
            xy = port["xyMil"]
            point = tuple(b if a == round(b, 4) else a for a, b in zip(xy, other["xyMil"], strict=True))
            if point != tuple(xy):
                require(copper.covers(LineString([xy, point])), "reference shift crosses a void")
            result.append(point)
    return result


def strip_width(copper, start, end, sides):
    """Return the connected width that survives the entire axis-aligned edge."""
    horizontal = start[1] == end[1]
    transverse = 1 if horizontal else 0
    centre = start[transverse]
    lo, hi = sides
    strip = box(start[0], lo, end[0], hi) if horizontal else box(lo, start[1], hi, end[1])
    if copper.covers(strip):
        return hi-lo
    if not copper.covers(LineString([start, end])):
        return 0.
    # Project each missing copper component onto the transverse axis.
    # A narrow bridge limits the whole edge even if only one end is cut.
    missing = strip.difference(copper)
    for gap in getattr(missing, "geoms", [missing]):
        a, b = gap.bounds[transverse::2]
        if b <= centre:
            lo = max(lo, b)
        elif a >= centre:
            hi = min(hi, a)
        else:
            return 0.
    return hi-lo


def discretize(paths, region, connections, stack, order, wall_um, pitch_mm, *, reference_anchors_mil=()):
    """Extra sheet coordinates fix the grid without adding conducting barrels."""
    pitch, wall = pitch_mm*.001, wall_um*1e-6
    require(0 < wall < math.inf and 0 < pitch < math.inf, "missing plating or pitch")
    top, bottom = region
    z, t, depth = {}, {}, 0.
    for k in order:
        t[k] = stack[k]["thickness"]*MIL
        z[k] = depth + t[k]/2
        depth += t[k]
    electrodes = reference_contacts(paths, region)
    contacts = electrodes + [(v["X"], v["Y"]) for v in connections]
    for xy in reference_anchors_mil:
        require(len(xy) == 2 and all(math.isfinite(v) for v in xy)
                and all(copper.contains(Point(xy)) for copper in region.values()), "invalid reference anchor")
        contacts.append(xy)
    lo = np.min([p.bounds[:2] for p in region.values()], axis=0)
    hi = np.max([p.bounds[2:] for p in region.values()], axis=0)
    (x, cells_x), (y, cells_y) = [axis(lo[i], hi[i], pitch/MIL, xy) for i, xy in enumerate(zip(*contacts))]
    require(len(x)*len(y) <= 1000, "oversized reference cutout")
    mesh = peec.Mesh()
    nodes = {}

    def node(k, point, sigma=0.):
        key = k, *point
        if key not in nodes:
            nodes[key] = mesh.node([point[0]*MIL, point[1]*MIL, z[k]], sigma)
        return nodes[key]

    for k, copper in region.items():
        for i, a in enumerate(x):
            for j, b in enumerate(y):
                centre = Point(a, b)
                if not copper.covers(centre):
                    continue
                # Square-cell self potential averaged over source and receiver
                # is 2.9732 / side. Use the connected clipped cell area.
                left, right = cells_x[i]
                below, above = cells_y[j]
                cell = box(left, below, right, above)
                clipped = cell if copper.covers(cell) else cell.intersection(copper)
                area = sum(g.area for g in getattr(clipped, "geoms", [clipped]) if g.covers(centre))
                if not area:
                    continue
                here = node(k, (a, b), math.sqrt(area)*MIL/(2.9732*math.sqrt(math.pi)))
                for idx, prev, sides in ((i, (x[i-1], b), cells_y[j]), (j, (a, y[j-1]), cells_x[i])):
                    if not idx or (k, *prev) not in nodes:
                        continue
                    width = strip_width(copper, prev, (a, b), sides)
                    if width > 0:
                        mesh.edge(nodes[k, *prev], here, width*MIL, t[k])

    def barrel(v, a, b):
        xy = v["X"], v["Y"]
        require(0 < wall < v["diskDrillMil"]*MIL/2, "invalid wall relative to drill")
        require((a, *xy) in nodes and (b, *xy) in nodes, "missing via contact")
        # Treat disk diameter as before plating. The shell extends inward.
        mesh.wire(nodes[a, *xy], nodes[b, *xy], pitch, np.pi*(v["diskDrillMil"]*MIL-wall), wall, v["PrimitiveId"])

    for v in connections:
        barrel(v, top, bottom)
    targets = iter(electrodes)
    for path in paths:
        for l in path["lines"]:
            k = l["layer"]
            a, b = l["xyMil"]
            mesh.wire(node(k, a), node(k, b), pitch, l["widthMil"]*MIL, t[k])
        barrel(path["via"], 1, 2)
        for p, k in zip(path["ports"], region):
            xy = p["xyMil"]
            ref = next(targets)
            require((k, *ref) in nodes, "port over reference void")
            mesh.ports.append((nodes[p["layer"], *xy], nodes[k, *ref]))
    return mesh


def differences(s, other, cross):
    """Compare complex waves at identical port locations and frequencies."""
    delta = s-other
    result = dict(maxDeltaS=float(abs(delta).max()), maxDeltaCoupling=float(abs(delta[:, 2:, :2]).max()),
                  maxDeltaNear=float(abs(delta[:, 2, 0]).max()), maxDeltaFar=float(abs(delta[:, 3, 0]).max()))
    if not cross:
        mixed = peec.MIXED @ delta @ peec.MIXED.T
        result.update(maxDeltaMixedS=float(abs(mixed).max()), maxDeltaSdd21=float(abs(mixed[:, 1, 0]).max()),
                      maxDeltaScd21=float(abs(mixed[:, 3, 0]).max()))
    return result


def analyze(data, stack, order, pair, reference, ground, wall_um, margin_mm, cross=False, *, envelope_mil=None,
            reference_anchors_mil=(), all_pitches=False):
    """With all_pitches, retain complex meshS[mesh, frequency, receiver, drive] through the finest pitch."""
    paths, region, connections = window(data, pair, reference, ground, margin_mm, envelope_mil=envelope_mil)
    layers = [stack[k] for k in order[1::2]]
    require(all(1 <= (p.get("permittivity") or 0) < math.inf for p in layers), "missing dielectric data")
    dk = sum(p["thickness"] for p in layers) / sum(p["thickness"]/p["permittivity"] for p in layers)
    reference_anchors_mil = tuple(reference_anchors_mil)
    history, responses, previous, refined = [], [], None, False
    wire_length = max(sum(math.dist(*l["xyMil"]) for l in p["lines"]) for p in paths)*MIL
    for pitch in PITCH_MM:
        mesh = discretize(paths, region, connections, stack, order, wall_um, pitch,
                          reference_anchors_mil=reference_anchors_mil)
        size = np.ptp(mesh.xyz, axis=0)
        extent = max(np.linalg.norm(size), wire_length+size[2])
        fraction = extent*max(FREQUENCIES)*np.sqrt(max(p["permittivity"] for p in layers))/c
        require(fraction <= .05, "cutout exceeds quasistatic frequency range")
        values, currents, checks = zip(*peec.solve(mesh, dk, FREQUENCIES))
        if cross:
            for check in checks:
                del check["maxAbsMixedS"]
        s, current = np.array(values), np.array(currents)
        via = {k: current[:, [edges[0], edges[-1]], :] for k, edges in mesh.vias.items()}
        stats = dict(pitchMm=pitch, nodes=len(mesh.xyz), branches=len(mesh.edges), checks=checks)
        if previous is not None:
            stats.update(differences(s, previous[0], cross),
                         maxViaDeltaA=float(max(abs(v-previous[1][k]).max() for k, v in via.items())))
            refined = stats["nodes"] > history[-1]["nodes"] and all(stats[k] <= limit for k, limit in REFINEMENT.items())
        previous = s, via
        history.append(stats)
        if all_pitches:
            responses.append(s)
        elif len(history) >= 3 and refined:
            break
    passed = all(check[k] <= limit for h in history for check in h["checks"] for k, limit in LIMITS.items())
    result = dict(pair=pair, coupling="cross-pair single-ended" if cross else "within pair", paths=paths,
                  referenceContactsMil=reference_contacts(paths, region),
                  returnVias=connections, referenceAreaMm2={k: p.area*geometry.MIL**2 for k, p in region.items()},
                  dk=dk, windowWavelengths=fraction, marginMm=margin_mm, meshes=history, algebraAgreement=passed,
                  refinementAgreement=refined, nearAbsS=abs(s[:, 2, 0]).tolist(), farAbsS=abs(s[:, 3, 0]).tolist())
    arrays = dict(s=s, xyzM=mesh.xyz, edges=mesh.edges, widthM=mesh.width, thicknessM=mesh.thickness,
                  currentA=current, ports=mesh.ports, viaRows=np.array([[e[0], e[-1]] for e in mesh.vias.values()]), viaIds=list(via))
    if reference_anchors_mil:
        result["referenceAnchorsMil"] = reference_anchors_mil
    if all_pitches:
        arrays["meshS"] = np.array(responses)
    if not cross:
        mixed = peec.MIXED @ s @ peec.MIXED.T
        result.update(sdd21Abs=abs(mixed[:, 1, 0]).tolist(), scd21Abs=abs(mixed[:, 3, 0]).tolist())
        arrays["mixed"] = mixed
    return result, arrays


def simulate(saved, reopened, out, pair, wall_um, reference="GND", margin_mm=1.6, cross=None, check_margin_mm=None):
    def hashes():
        return dict(saved=digest(saved), reopened=digest(reopened))

    def programs():
        return {p.name: digest(p) for p in [Path(__file__), Path(peec.__file__), Path(geometry.__file__),
                Path(geometry.native.__file__), Path(geometry.readback.__file__), Path(__file__).with_name("lceda_native_sim_geometry.py"),
                Path(__file__).with_name("lceda_native_short_routes.py"), Path(__file__).with_name("lceda_coupon_sim.py")]}

    require(pair or cross, "missing pair")
    require(check_margin_mm is None or 0 < check_margin_mm < math.inf and check_margin_mm != margin_mm, "invalid comparison margin")
    source = hashes()
    code = programs()
    data, stack, order, pours, proof = geometry.extract(saved.read_text(), read(reopened))
    require(not proof["ratlines"] and not proof["drcCategories"], "unresolved board diagnostics")
    ground = planes(data, order, pours, reference)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    results, outputs = [], {}
    def run(names, cross_pair, margin, filename):
        result, arrays = analyze(data, stack, order, names, reference, ground, wall_um, margin, cross_pair)
        curve = out / filename
        np.savez_compressed(curve, **arrays, hz=FREQUENCIES)
        outputs[curve.name] = digest(curve)
        results.append(dict(result, curve=curve.name))
        print(names, margin, result["nearAbsS"], result["farAbsS"], result["meshes"][-1], flush=True)
        return arrays["s"]

    comparison = None
    for cross_pair, group in ((False, pair), (True, cross)):
        for i, names in enumerate(group or []):
            tag = ("cross" if cross_pair else "pair")+str(i)
            base = run(names, cross_pair, margin_mm, tag+".npz")
            if check_margin_mm is not None and comparison is None:
                other = run(names, cross_pair, check_margin_mm, tag+"-margin.npz")
                a, b = results[-2:]
                comparison = dict(curves=[a["curve"], b["curve"]], **differences(base, other, cross_pair),
                                  samePitch=a["meshes"][-1]["pitchMm"] == b["meshes"][-1]["pitchMm"],
                                  sameReturnVias=a["returnVias"] == b["returnVias"])
    require(source == hashes() and code == programs(), "source changed during solve")
    report = dict(evidence=source, board=proof, stack=stack, layerOrder=order, reference=reference, referenceLayers=list(ground),
                  marginMm=margin_mm, assumedWallUm=wall_um, frequenciesHz=FREQUENCIES, tolerances=LIMITS, refinementLimits=REFINEMENT,
                  results=results, marginComparison=comparison, outputs=outputs, programs=code, productAcceptance=None,
                  assumptions=[
                      "Ports A-top, A-bottom, B-top, B-bottom at trace endpoints against projected local copper. Within-pair mixed d1,d2,c1,c2.",
                      "Pair membership is supplied by the caller. Cross-pair models retain only the two selected single-ended conductors.",
                      "Each column drives a 1 V incident wave, 50 ohm real reference at all ports. Current is positive start to end.",
                      "Arrays s, mixed, currentA indexed by frequency, receiving port or edge, driven port. viaRows gives first and last edge.",
                      "Voltage-charge and filament-current Gaussian partial elements. Nodal and branch formulations share extraction.",
                      "Two actual adjacent fills only. Isolated crop edges. Sheet edges use the continuous copper width along each span.",
                      "Direct via contacts at drilled centres. Diagonal line integrals use adaptive quadrature, close neighbours use increasing order.",
                      "Mesh changes are absolute differences at equal ports. The window and both trace-plus-barrel lengths must be within 0.05 wavelength.",
                      "Shell plating inward from disk drill. Smooth copper 1.724e-8 ohm m, two-sided slab AC resistance.",
                      "Uniform lossless permittivity from series dielectric thicknesses. No retardation, proximity, pad or package fields.",
                      "Other conductors, intervening planes and barrel stubs beyond modelled contacts are omitted.",
                      "No measured plating, finished materials, product load, assigned excitation, acceptance budgets or measurement.",
                  ])
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    return 0 if all(r["algebraAgreement"] and r["refinementAgreement"] for r in results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--pair", nargs=2, action="append", help="two members of one pair")
    parser.add_argument("--cross", nargs=2, action="append", help="single-ended aggressor and victim on different pairs")
    parser.add_argument("--check-margin-mm", type=float, help="also solve the first model with a second cutout margin")
    parser.add_argument("--reference", default="GND")
    parser.add_argument("--wall-um", required=True, type=float, help="assumed inward plating thickness")
    parser.add_argument("--margin-mm", default=1.6, type=float)
    raise SystemExit(simulate(**vars(parser.parse_args())))
