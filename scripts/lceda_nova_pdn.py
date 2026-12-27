"""Independent NOVA Rev06 PDN check on frozen KiCad copper, in SI except geometry (mm).

Run with numpy, scipy, sexpdata, Shapely 2.1+ (GEOS 3.12+), Triangle,
scikit-fem and ngspice with KLU. No upstream code, meshes or solver outputs
enter the solve. The model shares the published loads, ideal contacts, two
plane pairs, VRM and decoupling scenarios. DC covers the positive path only.
"""

import csv
import hashlib
import json
import math
import os
import subprocess
from collections import defaultdict
from pathlib import Path

if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"] = "1"

import numpy as np
from scipy import constants, sparse
from scipy.linalg import lapack
from scipy.spatial import cKDTree

ROOT = Path(__file__).resolve().parents[1] / "runs/lceda/benchmarks"
OUT = ROOT / "independent-pi"
PCB = "hardware/rev06/pcie_accel_20l_rev06.kicad_pcb"
PARTS = "audit/redteam_pi.json"
PI = "releases/rev06/pi/"
HASHES = {
    PCB: "c4d12155c0fea09c8331923563179463b254e6e4d38de32a03b1f8cdc459c93a",
    PARTS: "c740cab6433793e1558cff5ba14c882c2bce0ef517072bd448f22be838847116",
    PI + "U1_85C.csv": "542e87ca66b3aafdb881328d3ef70da4046e38123582c3207c7f94583176c120",
    PI + "VDDQ_85C.csv": "ad365cd8a0986b99f0306b20cf30f6bc1888e9bce5dc7cc6b50170dc54f28da6",
    PI + "pdn_85C.csv": "32f3199402884620bdc41014fd70673845895df232653a0b8005f34a190ee941",
}
GND, CORE, DDR = "GND", "VCCINT_0V85", "VDDQ_DDR5_1V1"
SIGMA = 46.2e6  # S/m at 85 C
FREQ = np.geomspace(1e4, 30e6, 12001)
CASES = {  # effective C, local L, device ESR, polymer override (mOhm)
    "nominal": (1, 1, 1, None),
    "redteam_C80_L120": (0.8, 1.2, 1, None),
    "polymer_ESR30": (1, 1, 1, 30),
    "ESR200": (1, 1, 2, None),
    "C80_L120_ESR200": (0.8, 1.2, 2, None),
}


def checked(name):
    data = (ROOT / "nova" / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != HASHES[name]:
        raise ValueError(f"Unexpected Rev06 input: {name}")
    return data.decode()


def records(node, name):
    return (item for item in node if isinstance(item, list) and str(item[0]) == name)


def field(node, name):
    return next(records(node, name))[1:]


class Board:
    """Only the features used by the hash-locked, unrotated Rev06 geometry."""

    def __init__(self):
        import sexpdata
        import shapely as sh

        pcb = sexpdata.loads(checked(PCB))
        nets = {i: name for _, i, name in records(pcb, "net")}
        self.z, self.cu = {}, {}
        depth = 0.0
        for layer in records(field(field(pcb, "setup"), "stackup"), "layer"):
            name = layer[1]
            if name.endswith(".Cu"):
                (thick,) = field(layer, "thickness")
                self.cu[name] = thick
                self.z[name] = depth + thick / 2
                depth += thick
            elif name.startswith("dielectric"):
                depth += field(layer, "thickness")[0]
                if name == "dielectric 8":
                    self.gap = field(layer, "thickness")[0] * 1e-3
                    self.dk = field(layer, "epsilon_r")[0]
                    self.df = field(layer, "loss_tangent")[0]
        self.pads = defaultdict(dict)
        self.values = {}
        shapes = defaultdict(list)
        holes = defaultdict(list)
        vias = defaultdict(list)
        for via in records(pcb, "via"):
            net = nets[field(via, "net")[0]]
            if net in (GND, CORE, DDR):
                vias[net].append([*field(via, "at"), *field(via, "drill"), *field(via, "size")])
        self.vias = {net: np.array(rows) for net, rows in vias.items()}
        for fp in records(pcb, "footprint"):
            props = {key: value for _, key, value, *_ in records(fp, "property")}
            ref = props["Reference"]
            self.values[ref] = props["Value"]
            for pad in records(fp, "pad"):
                net = next(records(pad, "net"), [None])[-1]
                if net not in self.vias:
                    continue
                x, y = np.add(field(fp, "at"), field(pad, "at"))
                w, h = field(pad, "size")
                radius = next(records(pad, "roundrect_rratio"), [0])[-1] * min(w, h)
                if str(pad[3]) == "circle":
                    land = sh.Point(x, y).buffer(w / 2)
                else:
                    land = sh.box(x - w / 2 + radius, y - h / 2 + radius, x + w / 2 - radius, y + h / 2 - radius).buffer(radius)
                if str(pad[2]) == "thru_hole":
                    shapes[net, "In7.Cu"].append(land)
                    holes[net].append(sh.Point(x, y).buffer(field(pad, "drill")[0] / 2))
                else:
                    self.pads[net, field(pad, "layers")[0]][f"{ref}.{pad[1]}"] = land
        for track in records(pcb, "segment"):
            net = nets[field(track, "net")[0]]
            if net in (CORE, DDR):
                line = sh.LineString([field(track, "start"), field(track, "end")])
                shapes[net, field(track, "layer")[0]].append(line.buffer(field(track, "width")[0] / 2))
        for zone in records(pcb, "zone"):
            key = field(zone, "net_name")[0], field(zone, "layer")[0]
            if key[0] in (CORE, DDR) or key == (GND, "In7.Cu"):
                for fill in records(zone, "filled_polygon"):
                    # KiCad stores holes connected to the exterior by retraced cuts.
                    shapes[key].append(sh.Polygon([p[1:] for p in field(fill, "pts")]).buffer(0))
        self.sheets = {}
        for key, objects in shapes.items():
            net, _ = key
            v = self.vias[net]
            pts = sh.points(v[:, :2])
            metal = sh.union_all([*objects, *self.pads[key].values(), *sh.buffer(pts, v[:, 3] / 2)])
            voids = sh.union_all([*holes[net], *sh.buffer(pts, v[:, 2] / 2)])
            self.sheets[key] = metal.difference(voids)
        if len(self.cu) != 20 or not self.sheets[CORE, "In8.Cu"].equals(self.sheets[CORE, "In11.Cu"]):
            raise ValueError("Expected symmetric core planes on a 20-layer stack")


def mesh_island(polygon, h):
    """Constrained triangular mesh with a maximum element area h²/2."""
    import shapely as sh
    import triangle

    poly = sh.set_precision(polygon, 1e-6).simplify(min(0.002, h / 40))
    rings = sh.get_rings(poly)
    xy, ids = sh.get_coordinates(rings, return_index=True)
    starts = np.r_[0, np.flatnonzero(np.diff(ids)) + 1]
    v = np.delete(xy, starts, axis=0)
    ends = np.r_[starts[1:], len(xy)] - 2 - np.arange(len(starts))
    nxt = np.arange(1, len(v) + 1)
    nxt[ends] = starts - np.arange(len(starts))
    data = {"vertices": v, "segments": np.column_stack((np.arange(len(v)), nxt))}
    if len(rings) > 1:
        data["holes"] = sh.get_coordinates(sh.point_on_surface(sh.polygons(rings[1:])))
    mesh = triangle.triangulate(data, f"pq24a{h * h / 2:.9f}Q")
    points, faces = mesh["vertices"], mesh["triangles"]
    if not np.isclose(sh.area(sh.polygons(points[faces])).sum(), poly.area, rtol=1e-7):
        raise ValueError("Incomplete copper mesh")
    return points, faces


def sheet(board, net, layer, h):
    """Assemble a unit sheet with ideal pad and via-wall contacts."""
    import shapely as sh
    from skfem import Basis, ElementTriP1, MeshTri
    from skfem.models.poisson import laplace

    vias = board.vias[net]
    lands = board.pads[net, layer]
    pads = np.array(list(lands.values()), dtype=object)
    nodes = np.arange(len(vias) + len(pads))
    pad_ids, via_ids = sh.STRtree(sh.points(vias[:, :2])).query(pads, predicate="contains")
    nodes[via_ids] = len(vias) + pad_ids
    _, nodes = np.unique(nodes, return_inverse=True)
    contacts, pad_nodes = np.split(nodes, [len(vias)])
    lookup = sh.STRtree(sh.buffer(pads, 1e-6))
    via_tree = cKDTree(vias[:, :2])
    weights = []
    count = nodes.max() + 1
    all_pts, all_cells = [], []
    for island in sh.get_parts(board.sheets[net, layer]):
        xy, cells = mesh_island(island, h)
        dist, near = via_tree.query(xy)
        rim = dist <= vias[near, 2] / 2 + 1e-6
        labels = np.full(len(xy), -1)
        idx, p = lookup.query(sh.points(xy), predicate="intersects")
        labels[idx] = pad_nodes[p]
        labels[rim] = contacts[near[rim]]
        free = labels < 0
        if np.unique(labels[~free]).size < 2:
            continue  # no current can flow on an island with one terminal
        labels[free] = np.arange(free.sum()) + count
        count += free.sum()
        weights.extend(labels)
        all_cells.append(cells + (len(weights) - len(xy)))
        all_pts.append(xy)
    mesh = MeshTri(np.vstack(all_pts).T.copy(), np.vstack(all_cells).T.copy())
    matrix = laplace.assemble(Basis(mesh, ElementTriP1())).tocoo()
    idx = np.array(weights)
    k = sparse.coo_matrix((matrix.data, (idx[matrix.row], idx[matrix.col])), shape=(count, count)).tocsc()
    stats = dict(h_mm=h, nodes=len(idx), elements=mesh.nelements, area_mm2=board.sheets[net, layer].area)
    print(net, layer, stats, flush=True)
    return k, contacts, dict(zip(lands, pad_nodes)), stats


def factor(k):
    # Grounded conductance matrices are positive definite. Preserve their
    # symmetric pattern to limit fill-in for the large plane meshes.
    return sparse.linalg.splu(k.tocsc(), permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0, options={"SymmetricMode": True})


def plane_matrix(k, ports):
    """Recover conductance from unit-current transfer solutions relative to via 0."""
    lu = factor(k[1:, 1:])
    z = np.empty((ports - 1, ports - 1))
    for start in range(0, ports - 1, 12):
        ids = np.arange(start, min(start + 12, ports - 1))
        current = np.zeros((k.shape[0] - 1, len(ids)), order="F")
        current[ids, np.arange(len(ids))] = 1
        z[:, ids] = lu.solve(current)[: ports - 1]
    if not np.allclose(z, z.T, atol=1e-9):
        raise ValueError("Nonreciprocal sheet response")
    transform = np.column_stack((-np.ones(ports - 1), np.eye(ports - 1)))
    return transform.T @ np.linalg.solve(z, transform)


def barrel_ohm(depth_mm, drill_mm):
    return depth_mm * 1e-3 / (SIGMA * np.pi * 20e-6 * (drill_mm * 1e-3 + 20e-6))


def dc(board, net, plane, h):
    top, top_ids, pads, front = sheet(board, net, "F.Cu", h)
    bottom, bottom_ids, _, back = sheet(board, net, "B.Cu", h)
    vias = board.vias[net]
    if net == CORE:
        layers, source, loads, amps, balls = ["In8.Cu", "In11.Cu"], "L", ("U1.",), 60, 67
    else:
        layers, source, loads, amps, balls = ["In9.Cu"], "U9.", ("U1.", "U2.", "U3.", "U4.", "U5."), 8, 238
    layer_names = ["F.Cu", *layers, "B.Cu"]
    blocks = [top, *([plane] * len(layers)), bottom]
    scale = [SIGMA * board.cu[name] * 1e-3 for name in layer_names]
    k = sparse.block_diag([b * s for b, s in zip(blocks, scale)], format="csc")
    offset = np.cumsum([b.shape[0] for b in blocks[:-1]])
    nodes = [top_ids, *(i + np.arange(len(vias)) for i in offset[:-1]), offset[-1] + bottom_ids]
    for a, b, dz in zip(nodes, nodes[1:], np.diff([board.z[name] for name in layer_names])):
        g = 1 / barrel_ohm(dz, vias[:, 2])
        k += sparse.coo_matrix((np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=k.shape)
    feed = {p: i for p, i in pads.items() if p.startswith(source)}
    sink = {p: i for p, i in pads.items() if p.startswith(loads)}
    if len(set(feed.values())) != 4 or len(sink) != balls:
        raise ValueError("Incomplete DC terminals")
    rhs = np.zeros(k.shape[0])
    np.add.at(rhs, list(sink.values()), amps / balls)
    free = np.ones(len(rhs), bool)
    free[list(feed.values())] = False
    drop = np.zeros_like(rhs)
    drop[free] = factor(k[free][:, free]).solve(rhs[free])
    error = rhs - k @ drop
    if not np.isfinite(drop).all() or abs(error[free]).max() > 1e-6 or abs(error[~free].sum() - amps) > 1e-6:
        raise ValueError("Unbalanced DC currents")
    mv = {p: drop[i] * 1e3 for p, i in sink.items()}
    summary = dict(
        front=front,
        back=back,
        current_A=amps,
        balls=balls,
        worst_mV=max(mv.values()),
        worst_ball=max(mv, key=mv.get),
        sources_A={p: error[i] for p, i in feed.items()},
        max_residual_A=abs(error[free]).max(),
    )
    print(net, summary, flush=True)
    return mv, summary


def ac_model(board):
    """Resolve via-in-pad ports and allocate dielectric area by clipped Voronoi cells."""
    import shapely as sh

    table = json.loads(checked(PARTS))["independent_metrics"]["AC_PDN"]["parameters"]["independent_scenario"]
    power, ground = board.vias[CORE], board.vias[GND]
    groups = defaultdict(list)
    caps = []
    for face, pwr, gnd in [("F.Cu", "In8.Cu", "In7.Cu"), ("B.Cu", "In11.Cu", "In12.Cu")]:
        returns = {name.partition(".")[0]: geom for name, geom in board.pads[GND, face].items() if name.startswith("C")}
        dp, dg = (abs(board.z[face] - board.z[layer]) for layer in (pwr, gnd))
        for name, pad in board.pads[CORE, face].items():
            ref = name.partition(".")[0]
            pins = np.flatnonzero(sh.contains_xy(pad, *power[:, :2].T))
            key = "vrm" if ref.startswith("L") else "U1" if ref == "U1" else name
            groups[key].extend(pins)
            if ref not in returns:
                continue
            ret = np.flatnonzero(sh.contains_xy(returns[ref], *ground[:, :2].T))
            pitch, i, j = min((math.dist(power[i, :2], ground[j, :2]), i, j) for i in pins for j in ret)
            a, b = power[i, 2], ground[j, 2]
            r_mount = barrel_ohm(dp, a) + barrel_ohm(dg, b)
            l_mount = constants.mu_0 / (2 * np.pi) * (dp + dg) * 1e-3 * math.acosh(pitch / math.sqrt(a * b))
            value = board.values[ref]
            c, r, l = table[value]
            caps.append((i, c, r, l * 1e-9 + l_mount, r_mount, value == "220u_polyB"))
    links = [(g[0], via) for g in groups.values() for via in g[1:]]
    graph = sparse.coo_matrix((np.ones(len(links)), tuple(np.transpose(links))), shape=(len(power),) * 2)
    n, labels = sparse.csgraph.connected_components(graph, directed=False)
    if (len(groups["vrm"]), len(groups["U1"]), n, len(caps)) != (84, 61, 120, 173):
        raise ValueError("Incomplete AC network")
    src, port = [labels[groups[name][0]] for name in ("vrm", "U1")]
    ov = board.sheets[CORE, "In8.Cu"].intersection(board.sheets[GND, "In7.Cu"])
    cells = sh.voronoi_polygons(sh.MultiPoint(power[:, :2]), extend_to=ov.envelope, ordered=True)
    areas = sh.area(sh.intersection(sh.convex_hull(sh.get_parts(cells)), ov))
    if not np.isclose(areas.sum(), ov.area) or min(areas) <= 0:
        raise ValueError("Incomplete plane capacitance")
    cp = np.bincount(labels, weights=areas) * (2e-6 * constants.epsilon_0 * board.dk / board.gap)
    return labels, src, port, cp, caps


def parts(caps, labels, case):
    c_scale, l_scale, esr_scale, override = CASES[case]
    for via, c, r, l, rm, polymer in caps:
        device = override if polymer and override else r
        yield labels[via], device * esr_scale * 1e-3 + rm, l * l_scale, c * c_scale * 1e-6


def sheet_ohm(board, freq):
    """Two mirror plane pairs in parallel, including finite-thickness skin effect."""
    jw = 2j * np.pi * freq
    gamma = np.sqrt(jw * constants.mu_0 * SIGMA)
    z = jw * constants.mu_0 * board.gap
    for layer in ("In8.Cu", "In7.Cu"):
        thickness = board.cu[layer] * 1e-3
        z += gamma / (SIGMA * np.tanh(gamma * thickness))
    return z / 2


def driving_point(transfer, source, zsheet, shunts, port):
    """Solve for shunt currents with a 1 A test input using complex symmetric LDLᵀ."""
    n = len(transfer)
    out = np.empty(len(zsheet), complex)
    for idx, z in enumerate(zsheet):
        # Every port shares the same regulator impedance. Open-circuit port
        # voltages are the test column of the resulting transfer matrix.
        system = transfer * z + source[idx]
        open_v = system[:, port].copy()
        system.flat[:: n + 1] += 1 / shunts[idx]
        _, _, amps, info = lapack.zsysv(system.T, open_v[:, None], overwrite_a=True, lwork=n * 64)
        if info:
            raise ValueError("Singular AC network")
        out[idx] = open_v[port] - open_v @ amps[:, 0]
    if not np.isfinite(out).all() or np.any(out.real < 0):
        raise ValueError("Non-passive or non-finite impedance")
    return out


def sweep(board, network, plane, spice):
    labels, src, port, cp, caps = network
    p = np.eye(len(cp))[labels]
    k = p.T @ plane @ p
    free = np.flatnonzero(np.arange(len(cp)) != src)
    transfer = np.zeros_like(k)
    transfer[np.ix_(free, free)] = np.linalg.inv(k[np.ix_(free, free)])
    zsheet = sheet_ohm(board, FREQ)
    jw = 2j * np.pi * FREQ
    curves = {}
    checks = {}
    for case in CASES:
        y = np.outer(jw * (1 - 1j * board.df), cp)
        components = list(parts(caps, labels, case))
        for node, r, l, c in components:
            y[:, node] += 1 / (r + jw * l + 1 / (jw * c))
        z = driving_point(transfer, 0.35e-3 + jw * 0.85e-9, zsheet, y, port)
        curves[case] = abs(z) * 1e3
        peak = int(np.argmax(abs(z)))
        print(case, curves[case][peak], FREQ[peak], flush=True)
        if spice:
            point = spice_peak(case, FREQ[peak], zsheet[peak], k, src, port, cp, board.df, components)
            checks[case] = dict(ngspice_mOhm=abs(point) * 1e3, complex_error_pct=100 * abs(point / z[peak] - 1))
    return curves, checks


def spice_peak(case, freq, z, k, src, port, cp, df, components):
    """Cross-check one frequency by stamping individual RLC branches in ngspice."""
    w = 2 * np.pi * freq
    deck = [f"NOVA Rev06 {case}, RL and dielectric losses frozen at {freq} Hz", f"Itest 0 n{port} DC 0 AC 1", f"Rvrm n{src} vrm .35m", "Lvrm vrm 0 .85n"]
    for idx, (node, r, l, c) in enumerate(components):
        deck.extend([f"Rc{idx} n{node} a{idx} {r}", f"Lc{idx} a{idx} b{idx} {l}", f"Cc{idx} b{idx} 0 {c}"])
    for i, c in enumerate(cp):
        deck.extend([f"Cp{i} n{i} 0 {c}", f"Rp{i} n{i} 0 {1 / (w * c * df)}"])
        for j in range(i):
            g = -k[i, j]
            if abs(g) < 1e-12:  # numerical zero in the dimensionless sheet
                continue
            if g < 0:
                raise ValueError("Sheet edge cannot be realized by passive R,L")
            name = f"{i}_{j}"
            deck.extend([f"Rs{name} n{i} e{name} {z.real / g}", f"Ls{name} e{name} n{j} {z.imag / (w * g)}"])
    deck.extend(
        [".options klu temp=85 tnom=85", ".control", "set numdgt=16", f"ac lin 1 {freq} {freq}", f"wrdata {case}.dat v(n{port})", "quit", ".endc", ".end"]
    )
    (OUT / f"{case}.cir").write_text("\n".join(deck) + "\n")
    point = OUT / f"{case}.dat"
    point.unlink(missing_ok=True)  # ngspice can exit successfully after a control command fails
    with (OUT / f"{case}.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", f"{case}.cir"], cwd=OUT, stdout=log, stderr=subprocess.STDOUT, check=True)
    hz, real, imag = np.loadtxt(point)
    if not math.isclose(hz, freq):
        raise ValueError("ngspice frequency mismatch")
    return complex(real, imag)


def ac_errors(values, reference):
    """Relative errors in percent on all samples, normalized by reference RMS."""
    if values.shape != FREQ.shape or reference.shape != FREQ.shape or not all(np.all(np.isfinite(v) & (v > 0)) for v in (values, reference)):
        raise ValueError("Expected 12001 positive, finite AC magnitudes")
    return dict(
        nrmse_pct=100 * np.linalg.norm(values - reference) / np.linalg.norm(reference),
        peak_pct=100 * abs(values.max() / reference.max() - 1),
        frequency_pct=100 * abs(FREQ[values.argmax()] / FREQ[reference.argmax()] - 1),
        max_sample_pct=100 * np.max(abs(values / reference - 1)),
    )


def dc_errors(values, reference):
    if not values or values.keys() != reference.keys() or not all(math.isfinite(v) and v > 0 for row in (values, reference) for v in row.values()):
        raise ValueError("Missing or invalid DC ball data")
    return dict(
        worst_pct=100 * abs(max(values.values()) / max(reference.values()) - 1), max_ball_pct=100 * max(abs(v / reference[p] - 1) for p, v in values.items())
    )


def compare(coarse, fine, checks):
    # Reading reference values only after both complete solutions prevents
    # using their sampled voltages or impedances as model inputs.
    dc_result, ac_result = {}, {}
    for net, filename, limit in [(CORE, "U1_85C.csv", 18), (DDR, "VDDQ_85C.csv", 8.5)]:
        rows = csv.DictReader(checked(PI + filename).splitlines())
        ref = {r["ball"]: float(r["drop_mV"]) for r in rows}
        coarse_mv, coarse_summary = coarse[net]
        mv, summary = fine[net]
        error, delta = dc_errors(mv, ref), dc_errors(mv, coarse_mv)
        dc_result[net] = dict(
            coarse=coarse_summary,
            fine=summary,
            reference_mV=max(ref.values()),
            error=error,
            mesh_change=delta,
            within_limit=bool(summary["worst_mV"] <= limit),
            matched=bool(max(error.values()) <= 5 and max(delta.values()) <= 3),
        )
        with (OUT / filename).open("w", newline="") as file:
            w = csv.writer(file)
            w.writerow(["ball", "load_A", "coarse_mV", "fine_mV", "reference_mV"])
            for ball in sorted(ref):
                w.writerow([ball, summary["current_A"] / len(mv), coarse_mv[ball], mv[ball], ref[ball]])
    ref = np.genfromtxt(checked(PI + "pdn_85C.csv").splitlines(), delimiter=",", names=True)
    if ref.shape != FREQ.shape or not np.allclose(ref["frequency_Hz"], FREQ, rtol=5e-11, atol=0):
        raise ValueError("Frequency grid mismatch")
    columns = {"frequency_Hz": FREQ}
    for case in CASES:
        values = fine["curves"][case]
        prior = coarse["curves"][case]
        reference = ref[case + "_mOhm"]
        columns[case + "_coarse_mOhm"] = prior
        columns[case + "_fine_mOhm"] = values
        columns[case + "_reference_mOhm"] = reference
        error, delta = ac_errors(values, reference), ac_errors(values, prior)
        matched = (
            error["nrmse_pct"] <= 10
            and error["peak_pct"] <= 10
            and error["frequency_pct"] <= 5
            and max(delta.values()) <= 3
            and checks[case]["complex_error_pct"] <= 1e-4
        )
        ac_result[case] = dict(
            peak_mOhm=values.max(),
            peak_Hz=FREQ[values.argmax()],
            band_edge=bool(values.argmax() in (0, len(FREQ) - 1)),
            reference_mOhm=reference.max(),
            reference_Hz=FREQ[reference.argmax()],
            error=error,
            mesh_change=delta,
            within_limit=bool(values.max() < 2.5),
            matched=bool(matched),
            **checks[case],
        )
    np.savetxt(OUT / "pdn_85C.csv", np.column_stack(list(columns.values())), delimiter=",", header=",".join(columns), comments="")
    return dc_result, ac_result


def main():
    from importlib.metadata import version

    OUT.mkdir(parents=True, exist_ok=True)
    board = Board()
    network = ac_model(board)
    results = []
    for level, inner, outer in [("coarse", 0.54, 0.104), ("fine", 0.32, 0.063)]:
        run = {}
        for net, layer in [(CORE, "In8.Cu"), (DDR, "In9.Cu")]:
            k, _, _, stats = sheet(board, net, layer, inner)
            plane = plane_matrix(k, len(board.vias[net]))
            mv, summary = dc(board, net, plane, outer)
            run[net] = mv, dict(summary, plane=stats, vias=len(plane))
            if net == CORE:
                run["curves"], checks = sweep(board, network, plane, level == "fine")
        results.append(run)
    dc_result, ac_result = compare(*results, checks)
    matched = all(item["matched"] for item in [*dc_result.values(), *ac_result.values()])
    report = dict(
        sha256=HASHES,
        matched=matched,
        dc=dc_result,
        ac=ac_result,
        versions={p: version(p) for p in ("sexpdata", "shapely", "triangle", "scikit-fem", "numpy", "scipy")},
        ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
        ac_points=len(FREQ),
        ac_ports=len(network[3]),
        capacitors=len(network[4]),
        plane_nF=sum(network[3]) * 1e9,
        scope="85 C. DC positive copper only. AC reduced plane pairs and assumed VRM/RLC loads. "
        "ngspice checks one frequency per case at its fine-grid maximum. No package or bench validation.",
    )
    (OUT / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print("Cross-check:", "PASS" if matched else "FAIL")
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
