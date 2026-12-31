"""Planar four-port model of two verified top-to-bottom paths.

Call analyze with the ordered output of lceda_return.route for P, N. The
caller verifies provenance, protected copper, DRC and actual reference fills.
Only co-directed parallel overlaps are coupled. A via is an ideal connection
between line models here. Use lceda_return separately for the return network.
"""

import math
from functools import lru_cache

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve
from shapely import LineString, Point

from . import lceda_microstrip as microstrip
from . import lceda_pair_field
from .lceda_board_sweep_circuits import subdivisions
from .lceda_board_sweep_fields import MIL, section
from .lceda_coupon_sim import require, series_shunt
from .lceda_native_short_routes import pad as pad_geometry
from .lceda_return_peec import MIXED

FREQUENCIES = (1e7, 1e8, 5e8, 1.5e9, 3e9)
MODES = np.array([[1., -1.], [1., 1.]]) / np.sqrt(2)


def _fem(a, b, t, m, dk, mask_dk, fine):
    """Quadratic triangles on the dielectric half-section. Return odd, even energies."""
    import skfem as fem
    import triangle
    from skfem.helpers import dot, grad

    wall = b+m+16
    pts = [(0, -1), (wall, -1), (wall, t+m+16), (0, t+m+16),
           (a, 0), (b, 0), (b, t), (a, t), (0, 0), (wall, 0),
           (0, m), (a-m, m), (a-m, t+m), (b+m, t+m), (b+m, m), (wall, m)]
    edges = [(i, (i+1) % 4) for i in range(4)] + [(4+i, 4+(i+1) % 4) for i in range(4)]
    edges += [(8, 4), (5, 9)] + [(i, i+1) for i in range(10, 15)]
    for d in min(b-a, t)*np.geomspace(1e-5, .4, 9):
        for x, dx in ((a, d), (b, -d)):
            pts.extend([(x+dx, 0), (x+dx, t), (x, d), (x, t-d)])
    tri = triangle.triangulate(dict(vertices=pts, segments=edges, holes=[[(a+b)/2, t/2]]), "pq29Q")
    mesh = fem.MeshTri(tri["vertices"].T.copy(), tri["triangles"].T.copy()).refined(int(fine))
    basis = fem.Basis(mesh, fem.ElementTriP2())
    x, y = basis.doflocs
    metal = (x >= a) & (x <= b) & (y >= 0) & (y <= t)
    fixed = [np.flatnonzero(metal | (y == -1) | ((x == 0) & odd)) for odd in (True, False)]

    @fem.BilinearForm
    def stiffness(u, v, w):
        return w.eps * dot(grad(u), grad(v))

    def energy(eps):
        k = stiffness.assemble(basis, eps=eps)
        for nodes in fixed:
            v = fem.solve(*fem.condense(k, basis.zeros(), D=nodes, x=metal.astype(float)))
            yield eps*np.sum(basis.interpolate(v).grad**2, axis=0)*basis.dx

    return _integrate(*basis.global_coordinates(), a, b, t, m, dk, mask_dk, energy, mesh.nelements)


def _fd(a, b, t, m, dk, mask_dk, fine):
    """Conservative cell flux balance. Ground the far walls for this cross-check."""
    x = microstrip._axis([0, a-m, a, b, b+m], fine)[::2]
    y = microstrip._axis([-1, 0, t, m, t+m], fine)[::2]
    dx, dy = np.diff(x), np.diff(y)[:, None]
    metal = (x >= a) & (x <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    fixed = metal | (y[:, None] == -1) | (y[:, None] == y[-1]) | (x == x[-1])

    def energy(eps):
        h, v = eps*dy/dx/2, eps*dx/dy/2
        ex = np.pad(h, ((1, 1), (0, 1)))
        ey = np.pad(v, ((0, 0), (1, 1)))
        links = diags([(ex[1:]+ex[:-1]).ravel()[:-1], (ey[:, 1:]+ey[:, :-1]).ravel()],
                      [1, len(x)], shape=(metal.size, metal.size))
        links += links.T
        k = (diags(np.asarray(links.sum(axis=1)).ravel()) - links).tocsr()
        for odd in (True, False):
            free = np.flatnonzero(~(fixed | ((x == 0) & odd)))
            voltage = metal.ravel().astype(float)
            voltage[free] = spsolve(k[free][:, free], -(k @ voltage)[free])
            u = voltage.reshape(metal.shape)
            hx, vy = np.diff(u, axis=1)**2, np.diff(u, axis=0)**2
            yield h*(hx[1:]+hx[:-1]) + v*(vy[:, 1:]+vy[:, :-1])

    return _integrate(x[:-1]+dx/2, y[:-1, None]+dy/2, a, b, t, m, dk, mask_dk, energy, dx.size*dy.size)


def _integrate(x, y, a, b, t, m, dk, mask_dk, energy, elements):
    substrate = y < 0
    mask = (y >= 0) & ((y < m) | ((x > a-m) & (x < b+m) & (y < t+m)))
    loaded = energy(np.where(substrate, dk, np.where(mask, mask_dk, 1.)))
    modes = []
    for vac, field in zip(energy(1.), loaded, strict=True):
        cap = epsilon_0*field.sum()
        ind = 1 / (c**2*epsilon_0*vac.sum())
        modes.append(dict(C_F_m=cap, L_H_m=ind, Z_ohm=math.sqrt(ind/cap), delay_ps_mm=1e9*math.sqrt(ind*cap),
                          filling=(field*substrate).sum()/field.sum(), mask_filling=(field*mask).sum()/field.sum(),
                          elements=elements))
    return modes


@lru_cache(maxsize=512)
def _fields(width, pitch, thickness_mm, height_mm, dk, mask_mm, mask_dk, method, fine):
    if pitch is None:
        return [microstrip.solve(width, thickness_mm, height_mm, dk, mask_mm=mask_mm, mask_dk=mask_dk,
                                 method=method, fine=fine)]
    a = (pitch-width)/(2*height_mm)
    m = mask_mm/height_mm
    require(a > m > 0, "overlapping or missing mask")
    solver = _fem if method == "fem" else _fd
    return solver(a, a+width/height_mm, thickness_mm/height_mm, m, dk, mask_dk, fine)


def regions(data, pair):
    """Collect pad outlines by getter ID. Rectangle dimensions have 0.1 mil resolution."""
    result = {}
    for net in pair:
        for p in data[net]["pads"]:
            require(p["Layer"] in (1, 2) and not p["SpecialPad"] and not p["Hole"]
                    and p["Net"] == net and not (p["Pad"][0] == "RECT" and p["Pad"][3]),
                    "unsupported or misbound terminal pad")
            shape, radius, _ = pad_geometry(p)
            result[p["PrimitiveId"]] = shape.buffer(radius, quad_segs=64) if radius else shape
    return result


def _traces(paths, pads):
    """Check ordering, endpoints and same-layer clearance before any field solve."""
    ids = {q["id"] for p in paths for q in p["ports"]}
    require(len(paths) == 2 and len({p["via"]["PrimitiveId"] for p in paths}) == 2 and len(ids) == 4
            and all(p["via"].get("Net") for p in paths) and paths[0]["via"]["Net"] != paths[1]["via"]["Net"]
            and (pads is None or pads.keys() == ids), "expected two distinct paths and matching pads")
    for path in paths:
        via, lines = path["via"], path["lines"]
        layers = [l["layer"] for l in lines]
        require([q["layer"] for q in path["ports"]] == [1, 2]
                and all(l.get("net", via["Net"]) == via["Net"] for l in lines)
                and set(layers) == {1, 2} and layers == sorted(layers), "unsupported path, net or port order")
        points = [path["ports"][0]["xyMil"], (via["X"], via["Y"]), path["ports"][1]["xyMil"]]
        for layer in (1, 2):
            part = [l["xyMil"] for l in lines if l["layer"] == layer]
            starts = [a for a, b in part] + [points[layer]]
            ends = [points[layer-1]] + [b for a, b in part]
            require(all(math.dist(a, b) < 1e-8 for a, b in zip(starts, ends))
                    and all(0 < math.dist(a, b) < math.inf for a, b in part), "broken trace or misplaced port/via")
    for layer in (1, 2):
        lines = [[l for l in p["lines"] if l["layer"] == layer] for p in paths]
        widths = {l["widthMil"] for leg in lines for l in leg}
        require(len(widths) == 1 and 0 < min(widths) < math.inf, "expected equal positive widths per layer")
        width, = widths
        traces = [LineString([leg[0]["xyMil"][0], *(l["xyMil"][1] for l in leg)]) for leg in lines]
        require(all(t.is_simple for t in traces) and traces[0].distance(traces[1]) > width, "crossing or touching traces")
        if pads is not None:
            for i, (trace, path) in enumerate(zip(traces, paths)):
                via = path["via"]
                land = Point(via["X"], via["Y"]).buffer(via["Diameter"]/2, quad_segs=128)
                pad = pads[path["ports"][layer-1]["id"]]
                start, end = (pad, land) if layer == 1 else (land, pad)
                clipped = trace.difference(start | end)
                require(start.contains(Point(trace.coords[0])) and end.contains(Point(trace.coords[-1]))
                        and clipped.geom_type == "LineString" and clipped.length > 0
                        and start.distance(Point(clipped.coords[0])) < 1e-8
                        and end.distance(Point(clipped.coords[-1])) < 1e-8, "ambiguous terminal clipping")
                traces[i] = clipped
        yield layer, width, traces


def _runs(layer, width, traces):
    """Pair actual projected spans in path order, retaining unmatched lengths."""
    def segments(trace):
        s = 0.
        points = [complex(*xy) for xy in trace.coords]
        for a, b in zip(points, points[1:]):
            yield s, a, b
            s += abs(b-a)

    spans = []
    for p, a, b in segments(traces[0]):
        rot = (b-a).conjugate()/abs(b-a)
        for n, u, v in segments(traces[1]):
            start, end = (u-a)*rot, (v-a)*rot
            if end.real <= start.real or abs((end-start).imag) > 1e-7*abs(v-u):
                continue
            lo, hi = max(0., start.real), min(abs(b-a), end.real)
            if hi-lo > 1e-8:
                spans.append((p+lo, n+lo-start.real, hi-lo, round(abs(start.imag), 7)))
    # Each overlap advances both legs equally. Fanouts advance independently.
    cursor = [0., 0.]
    for p, n, length, pitch in sorted(spans) + [(traces[0].length, traces[1].length, 0., None)]:
        for i, s in enumerate((p, n)):
            require(s >= cursor[i]-1e-8, "ambiguous parallel overlaps")
            if s > cursor[i]+1e-8:
                yield (layer, width, None), (i,), (s-cursor[i])*MIL
            cursor[i] = s+length
        if length:
            yield (layer, width, pitch), (0, 1), length*MIL


def _cascade(runs, params, size):
    """Exact distributed sections, currents normalized to 50 ohms, V and I continuous."""
    unit = np.eye(2)
    transfer = np.broadcast_to(np.eye(4), (size, 4, 4))
    for key, legs, length in runs:
        z, y = params[key]
        phase = np.sqrt(z*y)*length*.001
        wave = np.sqrt(z/y)/50
        modes = MODES if len(legs) == 2 else unit[list(legs)]

        def block(values):
            return modes.T @ (values[:, :, None]*modes)

        a = unit+block(np.cosh(phase)-1)
        b, d = block(wave*np.sinh(phase)), block(np.sinh(phase)/wave)
        transfer = transfer @ np.block([[a, b], [d, a]])
    plus, minus = np.vstack((unit, unit)), np.vstack((unit, -unit))
    lhs = np.concatenate((np.broadcast_to(minus, (size, 4, 2)), -transfer @ plus), axis=2)
    rhs = np.concatenate((np.broadcast_to(-plus, (size, 4, 2)), transfer @ minus), axis=2)
    # Match the PEEC single-ended order P1, P2, N1, N2.
    ports = [0, 2, 1, 3]
    return np.linalg.solve(lhs, rhs)[:, ports, :][:, :, ports]


def _nodal(runs, params, size, fine):
    """Independently stamp each coupled pi cell, including all four port loads."""
    cells = []
    ends = [0, 1]
    nodes = 2
    for key, legs, length in runs:
        count = subdivisions(length*.001, fine)
        z, y = params[key]*length*.001/count
        modes = MODES if len(legs) == 2 else np.eye(1)
        series = modes.T @ (modes/z[:, :, None])
        shunt = modes.T @ (modes*y[:, :, None])/2
        for _ in range(count):
            src = [ends[i] for i in legs]
            dst = list(range(nodes, nodes+len(legs)))
            nodes += len(legs)
            cells.append((src, dst, series, shunt))
            for i, node in zip(legs, dst):
                ends[i] = node
    ports = [0, ends[0], 1, ends[1]]
    matrix = np.zeros((size, nodes, nodes), complex)
    for src, dst, series, shunt in cells:
        for side, other in ((src, dst), (dst, src)):
            matrix[:, np.array(side)[:, None], side] += series+shunt
            matrix[:, np.array(side)[:, None], other] -= series
    matrix[:, ports, ports] += 1/50
    return np.linalg.solve(matrix, np.eye(nodes)[:, ports]*(2/50))[:, ports, :] - np.eye(4)


def _profile(stack, order, layer):
    mask = stack[5 if layer == 1 else 6]
    profile = section(stack, order, layer)
    require(profile is not None, "missing dielectric")
    # Retain explicitly supplied zero loss. Only unspecified mask values use
    # the same sensitivity assumptions as the board sweep.
    for source, field in (("permittivity", "mask_dk"), ("lossTangent", "mask_df")):
        if mask.get(source) is not None:
            profile[field] = mask[source]
    require(all(math.isfinite(v) and v >= 0 for v in profile.values())
            and min(profile["dk"], profile["mask_dk"]) >= 1
            and all(v > 0 for k, v in profile.items() if k.endswith("_mm")), "invalid dielectric or thickness")
    return profile


def _profiles(stack, order):
    require(len(order) >= 5 and order[0] == 1 and order[-1] == 2 and len(order) % 2
            and all(15 <= k <= 46 for k in order[2:-1:2]) and all(361 <= k <= 391 for k in order[1::2])
            and len(set(order)) == len(order) and (set(order) | {5, 6}) <= stack.keys(), "missing or invalid stack")
    return {layer: _profile(stack, order, layer) for layer in (1, 2)}


def analyze(paths, stack, order, *, frequencies=FREQUENCIES, pad_regions=None):
    """Compare FEM/distributed and FD/nodal solutions for a single routing candidate.

    Pass regions(data, pair) to measure exposed centreline lengths. Omitting it
    includes tracks under lands as an explicit sensitivity case. Mixed waves
    use power normalization with differential/common references of 100/25 ohms.
    """
    require(len(frequencies) and all(0 < f < math.inf for f in frequencies)
            and np.all(np.diff(frequencies) > 0), "invalid frequency samples")
    traces = list(_traces(paths, pad_regions))
    runs = [run for args in traces for run in _runs(*args)]
    profiles = _profiles(stack, order)
    fields, params = {}, {}
    mesh = error = 0.
    for key, _, _ in runs:
        if key in fields:
            continue
        layer, width, pitch = key
        p = dict(profiles[layer], width_mm=width*MIL)
        args = (p["width_mm"], pitch*MIL if pitch else None, p["thickness_mm"], p["height_mm"],
                p["dk"], p["mask_mm"], p["mask_dk"])
        grids = {}
        for method in ("fem", "fd"):
            coarse, grids[method] = [_fields(*args, method, fine) for fine in (False, True)]
            mesh = max(mesh, _relative(coarse, grids[method]))
            params.setdefault(method, {})[key] = np.array([[series_shunt(p, field, f) for field in grids[method]]
                                                            for f in frequencies]).transpose(2, 0, 1)
        error = max(error, _relative(grids["fd"], grids["fem"]))
        fields[key] = grids["fem"]
    rows = []
    delay = [0., 0.]
    for key, legs, length in runs:
        layer, width, pitch = key
        modes = fields[key]
        row = dict(layer=layer, legs=list(legs), lengthMm=length, widthMil=width, pitchMil=pitch)
        if pitch is not None:
            row.update(zDiffOhm=2*modes[0]["Z_ohm"], zCommonOhm=modes[1]["Z_ohm"]/2)
        else:
            row.update(isolatedOhm=modes[0]["Z_ohm"])
        for i in legs:
            delay[i] += modes[0]["delay_ps_mm"]*length
        rows.append(row)
    size = len(frequencies)
    exact = _cascade(runs, params["fem"], size)
    coarse, fine = [_nodal(runs, params["fd"], size, level) for level in (False, True)]
    responses = np.array([exact, coarse, fine])
    require(np.isfinite(responses).all(), "invalid circuit response")
    reciprocity = float(abs(responses-responses.swapaxes(-1, -2)).max())
    singular = float(np.linalg.svd(responses, compute_uv=False).max())
    mixed, check = (MIXED @ s @ MIXED.T for s in (exact, fine))
    delta = float(abs(mixed-check).max())
    refinement = float(abs(fine-coarse).max())
    return dict(
        frequenciesHz=list(frequencies), profiles=profiles, sections=rows, delayPs=delay, skewPs=abs(delay[0]-delay[1]),
        portOhm=50, mixedOrder=["d1", "d2", "c1", "c2"], pins=[[q["pin"] for q in p["ports"]] for p in paths],
        portLocation="pad and annulus edges" if pad_regions is not None else "nominal track endpoints including lands",
        lengthMm=[sum(traces[i][2][j].length for i in (0, 1))*MIL for j in (0, 1)],
        sdd11Abs=abs(mixed[:, 0, 0]).tolist(), sdd21Abs=abs(mixed[:, 1, 0]).tolist(),
        scd21Abs=abs(mixed[:, 3, 0]).tolist(), scc21Abs=abs(mixed[:, 3, 2]).tolist(),
        mixedReal=mixed.real.tolist(), mixedImag=mixed.imag.tolist(),
        checks=dict(meshChange=mesh, fieldRelative=error, maxDeltaMixedS=delta, maxDeltaNodalS=refinement,
                    maxDeltaSdd11=float(abs((mixed-check)[:, 0, 0]).max()),
                    maxDeltaSdd21=float(abs((mixed-check)[:, 1, 0]).max()),
                    maxDeltaScd21=float(abs((mixed-check)[:, 3, 0]).max()), maxReciprocity=reciprocity, maxSingular=singular),
        numericalAgreement=bool(mesh <= .03 and error <= .05 and delta <= .02 and refinement <= .01
                                and reciprocity <= 1e-8 and singular <= 1.000001),
        maskAssumptions={k: [n for n in ("permittivity", "lossTangent") if stack[k].get(n) is None] for k in (5, 6)},
        model="Ideal planes, smooth copper, odd-mode flight on co-directed overlaps, isolated fanouts. "
              "No bend, pad, via, reference void, adjacent net, package or connector parasitics.",
        unknowns=["finished stack and dispersion", "driver and load models", "channel loss and skew budgets"],
        productAcceptance=None)


def _relative(a, b):
    return max(float(abs(x[k]/y[k]-1)) for x, y in zip(a, b, strict=True)
               for k in ("Z_ohm", "delay_ps_mm", "L_H_m", "C_F_m"))


def same_ports(before, after, layer):
    """Only the edited layer can use the editor's four-decimal LINE ends."""
    if len(before) != 2 or len(after) != 2:
        return False
    expected = [dict(p, xyMil=tuple(round(v, 4) for v in p["xyMil"])) if p["layer"] == layer else p
                for p in before]
    return after == before or after == expected


def compare_fields(before, after, stack, order, *, layer, pad_regions, domain, plane):
    """Cross-check one planar edit over unchanged reference copper, including bends.

    Inputs are in mil. Both versions use the same fixed, grounded fill and
    window. This electrostatic cutout excludes barrels, lands and nearby nets.
    """
    require(layer in (1, 2) and pad_regions is not None, "missing layer or terminal boundaries")
    profile = _profiles(stack, order)[layer]
    lower = stack[order[3 if layer == 1 else -4]].get("permittivity")
    require(lower is not None and 1 <= lower < math.inf, "missing lower dielectric")
    require(all(same_ports(a["ports"], b["ports"], layer) and a["via"] == b["via"]
                for a, b in zip(before, after, strict=True)),
            "changed terminals")
    pair = [list(_traces(paths, pad_regions))[layer-1] for paths in (before, after)]
    width = pair[0][1]
    guides = [trace for _, _, traces in pair for trace in traces]
    require(width == pair[1][1] and all(domain.contains(t.buffer(width/2)) for t in guides),
            "changed width or incomplete field window")
    result = {}
    for key in ("coarse", "fine"):
        a, b = [lceda_pair_field.solve(dict(profile, lower_dk=lower), domain, traces, width, plane,
                                       fine=key == "fine", guides=guides) for _, _, traces in pair]
        require(a["meshSha256"] == b["meshSha256"], "different field meshes")
        result[key] = dict(before=a, after=b)
    return dict(layer=layer, windowMil=domain.bounds, **result, productAcceptance=None)
