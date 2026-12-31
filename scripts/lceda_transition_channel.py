"""RFSoC SATA_RX from P10 across C77/C78 to the U9 lands on a reopened copy.

Run with the benchmark Python. For a later repour supply --verified and
--verified-sha256 from lceda_transition_feedback verify. All reported delays
are model results. The matched ports exclude the connector and FPGA.
"""

import argparse
import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import diags, kron
from scipy.sparse.linalg import spsolve
from shapely import LineString, Point, box, clip_by_rect, get_parts

from . import lceda_board_sweep_fields as fields
from . import lceda_board_sweep_geometry as geometry
from . import lceda_coupon_sim
from . import lceda_native_returns as returns
from . import lceda_transition_load as device
from . import lceda_transition_si as si
from . import lceda_transition_supply as supply
from .lceda_coupon_sim import digest, read, require, series_shunt

MIL = geometry.MIL
FAR = ["gtr1_sata_rx_p", "gtr1_sata_rx_n"]
PINS = [["C77.1", "U9.AG38"], ["C78.1", "U9.AG39"]]
REFERENCES = {1: [15], 2: [32], 27: [26, 28]}


def downstream(net, leg):
    """Require a unique bottom launch, one inner run and a top via in the BGA pad."""
    start, end = PINS[leg]
    pads = {p["pin"]: p for p in net["pads"]}
    vias = {v["PrimitiveId"]: v for v in net["vias"]}
    require(not net["ratlines"] and not net["pours"] and len(pads) == len(net["pads"]) == 2
            and pads.keys() == {start, end} and [pads[p]["Layer"] for p in (start, end)] == [2, 1]
            and len(vias) == len(net["vias"]) == 2
            and all(v["Net"] == FAR[leg] and v["unused"] == [i for i in range(15, 33) if i != 27]
                    for v in vias.values()), "unexpected downstream pins or via annuli")
    lands = si.regions({FAR[leg]: net}, [FAR[leg]])
    links, pins = geometry.graph(net)
    require(pins.keys() == pads.keys() and pins[end] in vias and pins[start] not in vias,
            "unconfirmed launch or BGA contact")
    tree = geometry.route(links, pins[start], pins[end])
    require(tree and not tree[1] and len(tree[0]) == len(net["lines"]), "open, branched or duplicate downstream route")
    ordered = [vias[b] for a, b, line in tree[0] if b in vias]
    require(len(ordered) == 2 and ordered[-1] == vias[pins[end]], "missing downstream via")
    lines = []
    layer = 2
    for a, b, line in tree[0]:
        xy = [(vias[q]["X"], vias[q]["Y"]) if q in vias else tuple(q[1:]) for q in (a, b)]
        nodes = line.get("nodesMil", line["xyMil"])
        require(layer == line["layer"] and all(0 < line[k] < math.inf for k in ("widthMil", "lengthMm"))
                and math.isclose(math.dist(*line["xyMil"])*MIL, line["lengthMm"], abs_tol=1e-12)
                and any(all(math.dist(u, v) < 1e-8 for u, v in zip(xy, pts, strict=True))
                        for pts in (nodes, nodes[::-1])), "off-centre via or unexpected layer")
        lines.append(dict(line, xyMil=xy))
        if b in vias:
            layer = 27
    last = ordered[-1]
    require(any(l["layer"] == 27 for l in lines) and
            lands[pads[end]["PrimitiveId"]].contains(returns._center(last).buffer(last["Diameter"]/2)),
            "unconfirmed receiver via in pad")
    ports = [dict(pin=pin, id=pads[pin]["PrimitiveId"], layer=pads[pin]["Layer"], xyMil=xy)
             for pin, xy in ((start, lines[0]["xyMil"][0]), (end, lines[-1]["xyMil"][1]))]
    return dict(lines=lines, ports=ports, vias=ordered)


def traces(paths, lands=None):
    for layer in (2, 27):
        widths = {l["widthMil"] for p in paths for l in p["lines"] if l["layer"] == layer}
        # A new editor segment can have the exact four-place export of the
        # original width. Use the wider value for the field and fill checks.
        projected = {round(w, 4) for w in widths}
        require(len(widths) == 1 or (len(widths) == 2 and len(projected) == 1 and projected <= widths),
                "mixed downstream widths")
        width = max(widths)
        pair = []
        for path in paths:
            lines = [l for l in path["lines"] if l["layer"] == layer]
            trace = LineString([lines[0]["xyMil"][0], *(l["xyMil"][1] for l in lines)])
            require(trace.is_simple and math.isclose(trace.length, sum(math.dist(*l["xyMil"]) for l in lines),
                                                     abs_tol=1e-9),
                    "changed downstream length")
            if lands is not None:
                first, last = [returns._center(v).buffer(v["Diameter"]/2, quad_segs=128) for v in path["vias"]]
                a, b = (lands[path["ports"][0]["id"]], first) if layer == 2 else (first, last)
                trace = trace.difference(a | b)
                require(trace.geom_type == "LineString" and trace.length > 0
                        and a.distance(Point(trace.coords[0])) < 1e-8 and b.distance(Point(trace.coords[-1])) < 1e-8,
                        "ambiguous downstream clipping")
            pair.append(trace)
        require(pair[0].distance(pair[1]) > width, "downstream legs touch")
        yield layer, width, pair


def _projection(axis, width, island):
    """Count every gap, including the round ends inside measured antipads."""
    radius = (width/2 + returns.FILL_ERROR)/math.cos(math.pi/64)
    bounds = box(*axis.bounds).buffer(radius+1).bounds
    local = clip_by_rect(island, *bounds)
    if not local.is_valid:
        local = island.intersection(box(*bounds))
    gaps = axis.difference(local.buffer(-radius, quad_segs=16))
    spans = [dict(lengthMm=g.length*MIL, xyMil=[g.coords[0], g.coords[-1]]) for g in get_parts(gaps) if g.length]
    return dict(lengthMm=axis.length*MIL, centerGapMm=axis.difference(local).length*MIL,
                fullWidthGapMm=gaps.length*MIL, gaps=spans)


def references(ground, fills, spacing, stack, order, near, far):
    """Tie each assessed GND island to a pad and check the intervening return barrels."""
    projections, islands, copper = [], {}, {}
    for group, runs in (("near", si._traces(near, None)), ("far", traces(far))):
        for layer, width, pair in runs:
            for ref in REFERENCES[layer]:
                if ref not in islands:
                    keys = [k for k, i in ground["pours"] if i == ref]
                    require(keys, "missing adjacent GND")
                    copper[ref] = geometry.native.filled_copper(fills[k] for k in keys)
                    islands[ref] = max(get_parts(copper[ref]), key=lambda p: p.area)
                rows = [_projection(trace, width, islands[ref]) for trace in pair]
                require(all(r["fullWidthGapMm"] < r["lengthMm"] for r in rows), "no shared projected GND island")
                projections.append(dict(group=group, layer=layer, reference=ref, legs=rows))
    z, depth = {}, 0.
    for layer in order:
        thickness = stack[layer]["thickness"]*MIL
        z[layer] = depth + thickness/2
        depth += thickness
    records = []
    for i, (short, long) in enumerate(zip(near, far, strict=True)):
        for v, a, b in ((short["via"], 1, 2), (long["vias"][0], 2, 27), (long["vias"][1], 27, 1)):
            used = abs(z[b]-z[a])
            point = returns._center(v)
            planes = {k: islands[k] for k in REFERENCES[a]+REFERENCES[b]}
            gaps = {}
            for k in planes:
                minimum, measured = returns._spacing_to(v, k, returns.ZONE, spacing), copper[k].distance(point)
                require(measured >= minimum + returns.FILL_ERROR, "insufficient via clearance")
                gaps[k] = dict(centerMm=measured*MIL, requiredMm=minimum*MIL, ring=k not in v["unused"])
            ordered = sorted(ground["vias"], key=lambda via: point.distance(returns._center(via)))
            contact = next((via for via in ordered if returns._contacts(via, planes)), None)
            records.append(dict(leg=i, via=v["PrimitiveId"], layers=[a, b], axialMm=used, stubMm=z[2]-z[1]-used,
                                drillMil=v["diskDrillMil"], xyMil=point.coords[0], reference=gaps,
                                returnVia=contact and contact["PrimitiveId"],
                                returnDistanceMm=contact and point.distance(returns._center(contact))*MIL))
    return dict(projections=projections, vias=records, groundWitness=returns._grounded(ground, islands),
                fullWidthMarginMil=returns.FILL_ERROR)


def _fem(a, b, t, top, lower_dk, upper_dk, fine):
    """P2 half-section between two planes, with an insulating far side."""
    import skfem as fem
    import triangle
    from skfem.helpers import dot, grad

    wall = b+10
    pts = [(0, -1), (wall, -1), (wall, top), (0, top), (a, 0), (b, 0), (b, t), (a, t), (0, 0), (wall, 0)]
    edges = [(i, (i+1) % 4) for i in range(4)] + [(4+i, 4+(i+1) % 4) for i in range(4)] + [(8, 4), (5, 9)]
    for d in min(b-a, t)*np.geomspace(1e-5, .4, 9):
        for x, dx in ((a, d), (b, -d)):
            pts.extend([(x+dx, 0), (x+dx, t), (x, d), (x, t-d)])
    tri = triangle.triangulate(dict(vertices=pts, segments=edges, holes=[[(a+b)/2, t/2]]), "pq29Q")
    mesh = fem.MeshTri(tri["vertices"].T.copy(), tri["triangles"].T.copy()).refined(int(fine))
    basis = fem.Basis(mesh, fem.ElementTriP2())
    x, y = basis.doflocs
    metal = (x >= a) & (x <= b) & (y >= 0) & (y <= t)

    @fem.BilinearForm
    def stiffness(u, v, w):
        return w.eps * dot(grad(u), grad(v))

    for eps in (1., np.where(basis.global_coordinates()[1] < 0, lower_dk, upper_dk)):
        matrix = stiffness.assemble(basis, eps=eps)
        for odd in (True, False):
            fixed = np.flatnonzero(metal | (y == -1) | (y == top) | ((x == 0) & odd))
            v = fem.solve(*fem.condense(matrix, basis.zeros(), D=fixed, x=metal.astype(float)))
            yield v @ (matrix @ v)


def _fd(a, b, t, top, lower_dk, upper_dk, fine):
    """Conservative face fluxes on a graded Cartesian mesh with grounded far wall."""
    def axis(stops):
        f = (1-np.cos(np.linspace(0, np.pi, 41 if fine else 21)[:-1]))/2
        return np.r_[np.concatenate([u+(v-u)*f for u, v in zip(stops, stops[1:])]), stops[-1]]

    def operators(knots, eps):
        delta = np.diff(knots)
        edge = diags([-np.ones(len(delta)), np.ones(len(delta))], [0, 1], shape=(len(delta), len(knots)))
        return edge.T @ diags(eps/delta) @ edge, diags(np.convolve(eps*delta, [.5, .5]))

    x = axis([0, a, b, b+1, b+4, b+12])
    y = axis([-1, 0, t, top])
    metal = (x >= a) & (x <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    dx, wx = operators(x, 1.)
    for eps in (1., np.where(y[:-1] < 0, lower_dk, upper_dk)):
        dy, wy = operators(y, eps)
        matrix = (kron(dy, wx) + kron(wy, dx)).tocsr()
        for odd in (True, False):
            fixed = metal | (y[:, None] == -1) | (y[:, None] == top) | (x == x[-1]) | ((x == 0) & odd)
            free = np.flatnonzero(~fixed)
            v = metal.ravel().astype(float)
            v[free] = spsolve(matrix[free][:, free], -(matrix @ v)[free])
            yield v @ (matrix @ v)


@lru_cache(maxsize=64)
def strip(width, pitch, h, upper, thickness, dk, upper_dk, method, fine):
    """Odd, even modal RLGC inputs. The upper dielectric fills the etched gaps."""
    require(0 < width < pitch < math.inf and all(0 < v < math.inf for v in (h, upper, thickness))
            and all(1 <= v < math.inf for v in (dk, upper_dk)) and method in ("fem", "fd"),
            "invalid coupled stripline")
    solve = _fem if method == "fem" else _fd
    a, t = (pitch-width)/(2*h), thickness/h
    energies = list(solve(a, a+width/h, t, t+upper/h, dk, upper_dk, fine))
    modes = []
    for vacuum, loaded in zip(energies[:2], energies[2:], strict=True):
        cap, ind = epsilon_0*loaded, 1/(c**2*epsilon_0*vacuum)
        modes.append(dict(C_F_m=cap, L_H_m=ind, Z_ohm=math.sqrt(ind/cap), delay_ps_mm=1e9*math.sqrt(ind*cap),
                          filling=1., mask_filling=0.))
    return modes


def _modes(key, profile, method, fine):
    layer, width, pitch = key
    width *= MIL
    if layer != 27:
        return si._fields(width, pitch*MIL if pitch else None, profile["thickness_mm"], profile["height_mm"],
                          profile["dk"], profile["mask_mm"], profile["mask_dk"], method, fine)
    if pitch is None:
        solver = fields.strip_fem if method == "fem" else fields.strip_fd
        return [fields.strip(profile, width, solver, fine)]
    return strip(width, pitch*MIL, profile["height_mm"], profile["upper_mm"], profile["thickness_mm"],
                 profile["dk"], profile["upper_dk"], method, fine)


def _stats(length, delay):
    return dict(lengthMm=length, delayPs=delay, pMinusNMm=length[0]-length[1], pMinusNPs=delay[0]-delay[1])


def solve(tracks, profiles, freq):
    """Compare the entire grid with FD fields. Check the nodal model one sample at a time."""
    require(freq.ndim == 1 and len(freq) and np.all(np.isfinite(freq) & (freq > 0)) and np.all(np.diff(freq) > 0),
            "invalid frequencies")
    runs = [row for track in tracks for row in si._runs(*track)]
    params, modes, sections, fd_delay = {"fem": {}, "fd": {}}, {}, [], [0., 0.]
    mesh = error = 0.
    for key, legs, length in runs:
        layer, width, pitch = key
        if key not in modes:
            profile = dict(profiles[layer], width_mm=width*MIL)
            grids = {}
            for method in params:
                coarse, grids[method] = [_modes(key, profile, method, fine) for fine in (False, True)]
                mesh = max(mesh, si._relative(coarse, grids[method]))
                params[method][key] = np.array([[series_shunt(profile, m, f) for m in grids[method]]
                                                for f in freq]).transpose(2, 0, 1)
            error = max(error, si._relative(grids["fd"], grids["fem"]))
            modes[key] = grids
        odd = modes[key]["fem"][0]
        for i in legs:
            fd_delay[i] += length*modes[key]["fd"][0]["delay_ps_mm"]
        row = dict(layer=layer, widthMil=width, pitchMil=pitch, lengthMm=length, legs=list(legs),
                   delayPs=length*odd["delay_ps_mm"])
        if pitch is None:
            row.update(isolatedOhm=odd["Z_ohm"])
        else:
            even = modes[key]["fem"][1]
            row.update(zDiffOhm=2*odd["Z_ohm"], zCommonOhm=even["Z_ohm"]/2, evenDelayPs=length*even["delay_ps_mm"])
        sections.append(row)
    layers = {}
    for layer, _, pair in tracks:
        rows = [r for r in sections if r["layer"] == layer]
        length, delay = [[math.fsum(r[key] for r in rows if i in r["legs"]) for i in (0, 1)] for key in ("lengthMm", "delayPs")]
        require(all(math.isclose(length[i], pair[i].length*MIL, abs_tol=1e-8) for i in (0, 1)), "lost trace length")
        layers[layer] = dict(_stats(length, delay), coupledMm=sum(r["lengthMm"] for r in rows if r["pitchMil"]))
    exact, check = [si._cascade(runs, params[m], len(freq)) for m in ("fem", "fd")]
    delta = float(abs(si.MIXED @ (exact-check) @ si.MIXED.T).max())
    nodal = refinement = 0.
    samples = np.unique(np.searchsorted(freq, [freq[0], 1e7, 1e8, freq[-1]]).clip(max=len(freq)-1))
    for i in samples:
        test = {k: v[:, i:i+1] for k, v in params["fd"].items()}
        coarse, fine = [si._nodal(runs, test, 1, level)[0] for level in (False, True)]
        require(np.isfinite([coarse, fine]).all(), "nonfinite nodal response")
        nodal = max(nodal, float(abs(si.MIXED @ (exact[i]-fine) @ si.MIXED.T).max()))
        refinement = max(refinement, float(abs(coarse-fine).max()))
    require(mesh <= .03 and error <= .05 and delta <= .02 and nodal <= .02 and refinement <= .01,
            "unresolved field or circuit solve")
    totals = _stats(*[[sum(r[k][i] for r in layers.values()) for i in (0, 1)] for k in ("lengthMm", "delayPs")])
    checks = dict(meshChange=mesh, fieldRelative=error, fdMaxDeltaMixedS=delta, nodalHz=freq[samples].tolist(),
                  nodalMaxDeltaMixedS=nodal, nodalRefinement=refinement, fdDelayPs=fd_delay,
                  fdSkewDifferencePs=abs(fd_delay[0]-fd_delay[1]-totals["pMinusNPs"]))
    return dict(totals, layers=layers, sections=sections, checks=checks), si.MIXED @ exact @ si.MIXED.T


def cascade(left, right):
    """Connect d2/c2 to d1/c1 and solve both internal wave directions including reflections."""
    require(left.ndim == 3 and left.shape == right.shape == (len(left), 4, 4) and len(left)
            and np.isfinite([left, right]).all(), "invalid four-ports")
    order = [0, 2, 1, 3]
    a, b = [s[:, order, :][:, :, order] for s in (left, right)]
    block = np.broadcast_to(np.eye(2), (len(a), 2, 2))
    system = np.block([[block, -a[:, 2:, 2:]], [-b[:, :2, :2], block]])
    drives = np.block([[a[:, 2:, :2], 0*block], [0*block, b[:, :2, 2:]]])
    waves = np.linalg.solve(system, drives)
    result = np.block([[a[:, :2, :2], 0*block], [0*block, b[:, 2:, 2:]]])
    result[:, :2, :] += a[:, :2, 2:] @ waves[:, 2:, :]
    result[:, 2:, :] += b[:, 2:, :2] @ waves[:, :2, :]
    return result[:, order, :][:, :, order]


def phase_skew(s, frequencies):
    """Principal P relative to inverted N for a differential incident wave."""
    d, common = s[:, 1, 0], s[:, 3, 0]
    p, n = d+common, d-common
    require(np.all(abs(p) > 0) and np.all(abs(n) > 0), "undefined phase skew")
    return -np.angle(p/n)*1e12/(2*np.pi*frequencies)


def embed(near, far, model, freq):
    """Cross-check both capacitor insertion and the four-port join with scikit-rf."""
    from skrf.frequency import Frequency
    from skrf.network import Network, connect

    f, z, conversion = model
    require(0 <= conversion < 1e-10, "unconfirmed S1P conversion")
    impedance = device.sample(f, z, freq)
    result = cascade(device.series(near, impedance), far)
    order = [0, 2, 1, 3]
    frequency = Frequency.from_f(freq, unit="hz")
    a, b = [Network(frequency=frequency, z0=np.tile([100, 25, 100, 25], (len(freq), 1)), s=s[:, order, :][:, :, order])
            for s in (device._connected(freq, near, impedance), far)]
    check = connect(a, 2, b, 0, num=2).s[:, order, :][:, :, order]
    matrices = np.stack((near, far, result, check))
    require(np.isfinite(matrices).all(), "nonfinite channel")
    singular = float(np.linalg.svd(matrices, compute_uv=False).max())
    reciprocity = float(abs(matrices-matrices.swapaxes(-1, -2)).max())
    error = float(abs(result-check).max())
    require(error < 1e-9 and singular <= 1.000001 and reciprocity < 1e-8, "nonreciprocal, active or inconsistent cascade")
    return dict(sdd11Abs=abs(result[:, 0, 0]).tolist(), sdd21Abs=abs(result[:, 1, 0]).tolist(),
                scd21Abs=abs(result[:, 3, 0]).tolist(), scc21Abs=abs(result[:, 3, 2]).tolist(),
                phasePMinusNPs=phase_skew(result, freq).tolist(),
                mixedReal=result.real.tolist(), mixedImag=result.imag.tolist(),
                checks=dict(maxDeltaMixedS=error, maxRelativeS1pZ=conversion, maxSingular=singular, maxReciprocity=reciprocity))


def _repour(root, inputs, binding=None):
    evidence = root/"evidence"
    report = read(evidence/"repour.json")
    sessions = [read(evidence/(s+"-intent.json")) for s in ("save", "reopened")]
    request = read(evidence/"request.json")
    require(report["saved"] == inputs["board"] and report["clean"] is True and report["layers"] == 20
            and report["sessions"] == sessions and report["original"] == request["board"]
            and request["pcb"] == inputs["pcb"] and report["returnVia"]["review"] == request["returnVia"]
            and not report["reopened"]["drc"] and not report["reopened"]["ratlines"], "unbound repour")
    if binding is not None:
        require(binding == dict(request, viaId=report["returnVia"]["id"], rebuilt=report["rebuilt"]),
                "changed verified repour")
    return report


def _board(root, verified, verified_sha256):
    text, raw, inputs = supply.stage(root, verified, verified_sha256)
    binding = json.loads(device.source.frozen(verified, verified_sha256))["binding"] if verified else None
    receipt = _repour(root, inputs, binding)
    return _inspect(text, raw, inputs, receipt)


def _inspect(text, raw, inputs, receipt):
    """Use the repour inventory only after proving the current board or its line-only delta."""
    board, snapshot = text.decode(), json.loads(raw)
    del text, raw
    data, stack, order, fills, proof = geometry.extract(board, snapshot)
    require(proof["pcb"] == inputs["pcb"] and not proof["ratlines"] and not proof["drcCategories"]
            and receipt["rebuilt"] == len(fills) == 89 and {"GND", *FAR, *device.PAIR} <= data.keys()
            and receipt["returnVia"]["id"] in {v["PrimitiveId"] for v in data["GND"]["vias"]}, "unverified board or repour")
    config = snapshot["rules"]["config"]
    del snapshot
    parts = device.load.bind(device.source.source_board(), board, data, stack, order)
    near = [device.traces.route(data[n]) for n in device.PAIR]
    device.bind(parts, near)
    require(all(len(p["lines"]) == len(data[n]["lines"]) for p, n in zip(near, device.PAIR, strict=True)),
            "incomplete launch route")
    far = [downstream(data[n], i) for i, n in enumerate(FAR)]
    profiles = si._profiles(stack, order)
    profiles[27] = fields.section(stack, order, 27)
    require(profiles[27] and all(math.isfinite(v) and v >= 0 for v in profiles[27].values()), "invalid inner dielectric")
    disk = geometry.documents(board, pcb_only=True)[1][inputs["pcb"]]
    spacing, _, _ = returns._rules(disk, config, order[::2])
    del disk, parts
    reference = references(data["GND"], fills, spacing, stack, order, near, far)
    return inputs, receipt, {n: data[n] for n in device.PAIR+FAR}, order, profiles, reference, near, far


def lengths(data, vias):
    """Keep original disk lengths independent of any sub-resolution graph joins."""
    rows = {}
    for label, nets in (("near", device.PAIR), ("far", FAR)):
        planar = [math.fsum(line["lengthMm"] for line in data[n]["lines"]) for n in nets]
        layers = [[1, 2]] if label == "near" else [[2, 27], [27, 1]]
        active = [math.fsum(v["axialMm"] for v in vias if v["leg"] == i and v["layers"] in layers) for i in (0, 1)]
        rows[label] = dict(diskMm=planar, axialMm=active, pathMm=[l+z for l, z in zip(planar, active, strict=True)])
    rows["total"] = {k: [rows["near"][k][i]+rows["far"][k][i] for i in (0, 1)] for k in rows["near"]}
    for row in rows.values():
        row["pMinusNMm"] = row["pathMm"][0]-row["pathMm"][1]
    return rows


def cases(data, profiles, near, far, model, freq):
    cases = {}
    for key, cut in (("cut", True), ("full", False)):
        front = list(si._traces(near, si.regions(data, device.PAIR) if cut else None))
        back = list(traces(far, si.regions(data, FAR) if cut else None))
        left, a = solve(front, profiles, freq)
        right, b = solve(back, profiles, freq)
        total = _stats(*[[left[k][i]+right[k][i] for i in (0, 1)] for k in ("lengthMm", "delayPs")])
        cases[key] = dict(near=left, far=right, planar=total, channel=embed(a, b, model, freq))
    return cases


def program_hashes(*extra):
    """Identify the geometry readers and solvers shared by both terminal states."""
    modules = (geometry, geometry.native, geometry.readback, fields, si, si.microstrip, lceda_coupon_sim, device,
               device.load, device.traces, device.source, supply, supply.native, returns)
    paths = [Path(__file__), *extra, *(Path(m.__file__) for m in modules)]
    return {p.name: digest(p) for p in paths}


def simulate(root, archive, verified=None, verified_sha256=None):
    programs = program_hashes()
    inputs, receipt, data, order, profiles, reference, near, far = _board(root, verified, verified_sha256)
    import skrf

    model = device.vendor(archive)
    freq = np.union1d(model[0], [1e7, 1e8])
    responses = cases(data, profiles, near, far, model, freq)
    require(supply.stage(root, verified, verified_sha256)[2] == inputs and _repour(root, inputs) == receipt,
            "changed board evidence")
    require(programs == program_hashes() and digest(archive) == device.ARCHIVE, "changed solver or model")
    return dict(inputs=dict(inputs, verified=verified_sha256, archive=device.ARCHIVE, kicad=device.source.PCB_HASH,
                            repour=digest(root/"evidence/repour.json")),
                programs=programs, scikitRF=skrf.__version__, references=reference,
                lengths=lengths(data, reference["vias"]), viaDelayPs=None, deviceDelayPs=None,
                nets=[device.PAIR, FAR], pins=[[p["ports"] for p in group] for group in (near, far)],
                lineIds=[[[l["id"] for l in p["lines"]] for p in group] for group in (near, far)],
                layerOrder=order, profiles=profiles, frequenciesHz=freq.tolist(), nativeSamples=len(model[0]),
                part=device.PART, url=device.URL, mixedOrder=["d1", "d2", "c1", "c2"], mixedOhm=device.MIXED_OHM,
                **responses, numericalAgreement=True, productAcceptance=None, electricalBudgets=None,
                assumptions=["P,N order. Full includes traces under lands. Cut clips at pad and annulus edges.",
                             "Odd-mode planar flight for co-directed parallel spans, isolated fanouts elsewhere.",
                             "Phase skew uses the principal phase of P relative to inverted N under differential excitation.",
                             "Axial and stub lengths between copper midplanes. Via parasitics and flight excluded.",
                             "Ideal continuous planes in the solve. Reported actual GND gaps include antipads.",
                             "Smooth copper, constant Dk and Df. Mask Dk 3.5 and Df 0.02 assumed.",
                             "Identical C77/C78 series impedance from vendor S1P. No frequency extrapolation.",
                             "50 ohm matched test ports. P10 and U9 devices, lands, bends and other nets excluded.",
                             "Finished stack, assembly, de-embedding, receiver limits and measurements unknown."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "archive", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--verified", type=Path)
    parser.add_argument("--verified-sha256")
    args = parser.parse_args()
    result = simulate(args.root, args.archive, args.verified, args.verified_sha256)
    with args.out.open("x") as stream:
        json.dump(result, stream, allow_nan=False)
        stream.write("\n")
    print(json.dumps({key: result[key]["planar"] for key in ("cut", "full")}))
