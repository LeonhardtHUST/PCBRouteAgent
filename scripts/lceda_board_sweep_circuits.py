"""Exact distributed-tree cascades versus nodal analysis of discretized pi sections."""

import math
import subprocess
from collections import defaultdict

import numpy as np

if __package__:
    from .lceda_coupon_sim import require, series_shunt
    from .lceda_native_sim import FP, FS
else:
    from lceda_coupon_sim import require, series_shunt
    from lceda_native_sim import FP, FS


def parameters(grids, profiles, power):
    freqs = FP if power else FS
    return {(key, method): np.array([series_shunt(dict(profiles[key[0]], width_mm=grid["widthMm"]), grid[method][-1], f)
                                    for f in freqs]).T for key, grid in grids.items() for method in ("fem", "fd")}


def compact(path, branches):
    """Combine runs of identical sections without crossing any junction."""
    junctions = {a for a, _, _ in branches}
    edges = []
    for a, b, line in path:
        key = line["layer"], line["widthMil"]
        length = line["lengthMm"] / 1000
        if edges and edges[-1][2] == key and a not in junctions:
            start, _, _, previous = edges.pop()
            edges.append((start, b, key, previous+length))
        else:
            edges.append((a, b, key, length))
    return edges, [(a, b, (line["layer"], line["widthMil"]), line["lengthMm"]/1000) for a, b, line in branches]


def distributed(path, branches, params, power):
    def section(key, length):
        z, y = params[key, "fem"]
        phase = np.sqrt(z*y)*length
        a = np.cosh(phase)
        factor = np.ones_like(phase)
        np.divide(np.sinh(phase), phase, out=factor, where=phase != 0)
        return a, z*length*factor, y*length*factor

    # Each open leaf starts with zero shunt admittance. Visit children first.
    shunt = defaultdict(complex)
    for src, dst, key, length in branches:
        m, n, p = section(key, length)
        shunt[src] += (p + m*shunt[dst]) / (m + n*shunt[dst])
    a, b, c, d = 1, 0, 0, 1
    for src, dst, key, length in path:
        a, c = a + b*shunt[src], c + d*shunt[src]
        m, n, p = section(key, length)
        a, b, c, d = a*m+b*p, a*n+b*m, c*m+d*p, c*n+d*m
    a, c = a + b*shunt[dst], c + d*shunt[dst]
    if power:
        return b/d  # Driving-point impedance with the far port shorted.
    den = a + b/50 + 50*c + d
    return np.column_stack(((a+b/50-50*c-d)/den, 2/den, 2/den, (-a+b/50-50*c+d)/den))


def subdivisions(length, fine):
    # Each cell is <= 0.5 mm on the coarse grid, <= 0.25 mm on the fine grid.
    return max(1, math.ceil(length/.0005)) * (2 if fine else 1)


def nodal(path, branches, params, power, fine):
    """Reduce a repeated pi ladder to endpoint admittances, then stamp the graph."""
    nodes = {path[0][0]: 0, path[-1][1]: 1}
    edges = path + branches
    for a, b, _, _ in edges:
        nodes.setdefault(a, len(nodes))
        nodes.setdefault(b, len(nodes))
    n = len(nodes)
    matrix = np.zeros((len(FP if power else FS), n, n), complex)
    for a, b, key, length in edges:
        count = subdivisions(length, fine)
        z, y = params[key, "fd"] * (length/count)
        m = 1 + z*y/2
        cell = np.array([[m, z], [y*(1+z*y/4), m]]).transpose(2, 0, 1)
        line = np.linalg.matrix_power(cell, count)
        off = -1/line[:, 0, 1]
        u, v = nodes[a], nodes[b]
        matrix[:, u, u] -= off*line[:, 1, 1]
        matrix[:, v, v] -= off*line[:, 0, 0]
        matrix[:, u, v] += off
        matrix[:, v, u] += off
    if power:
        matrix[:, 1, :] = 0
        matrix[:, 1, 1] = 1
        return np.linalg.solve(matrix, np.eye(n)[:, 0])[:, 0]
    matrix[:, :2, :2] += np.eye(2)/50
    s = np.linalg.solve(matrix, np.eye(n)[:, :2]*(2/50))[:, :2, :] - np.eye(2)
    return s.transpose(0, 2, 1).reshape(-1, 4)


def check(response, power):
    require(np.isfinite(response).all(), "nonfinite circuit result")
    exact, coarse, fine = response

    def error(a, b):
        if power:
            return float(np.linalg.norm(a-b)/np.linalg.norm(a))
        return float(np.max(abs(a-b)))

    delta, refinement = error(exact, fine), error(fine, coarse)
    ok = delta <= .02 and refinement <= .01
    if power:
        dc = float(abs(fine[0]/exact[0]-1))
        ok = ok and dc <= .02 and np.all(response.real >= 0)
        result = dict(nrmse=delta, relativeDc=dc)
    else:
        result = dict(maxAbsComplexS=delta)
    for key, curve in (("fem", exact), ("fd", fine)):
        if power:
            peak = 1 + np.argmax(abs(curve[1:]))
            result[key] = dict(dcOhm=curve[0].real, peakOhm=abs(curve[peak]), peakHz=FP[peak], bandEdge=bool(peak in (1, len(FP)-1)))
        else:
            peak = np.argmax(abs(curve[:, 0]))
            loss = -20*np.log10(abs(curve[:, 1]))
            result[key] = dict(maxAbsS11=abs(curve[peak, 0]), maxAbsS11Hz=FS[peak],
                               il5GHzDb=loss[-1], worstIlDb=loss.max(), worstIlHz=FS[np.argmax(loss)])
    return dict(**result, refinement=refinement, numericalAgreement=bool(ok))


def spice(path, branches, params, power, index, out):
    """Independently stamp each pi cell in ngspice at one selected frequency."""
    f = float((FP if power else FS)[index])
    omega = 2*math.pi*f
    nodes = {path[0][0]: "p1", path[-1][1]: "0" if power else "p2"}
    deck = [f"* FD pi network at {f} Hz"]
    for i, (a, b, key, length) in enumerate(path + branches):
        count = subdivisions(length, True)
        z, y = params[key, "fd"][:, index]*(length/count)
        u = nodes.setdefault(a, f"n{len(nodes)}")
        for j in range(count):
            name = f"{i}_{j}"
            v = nodes.setdefault(b, f"n{len(nodes)}") if j == count-1 else "x"+name
            tap = "t"+name if f else v
            deck.append(f"R{name} {u} {tap} {z.real}")
            if f:
                deck.append(f"L{name} {tap} {v} {z.imag/omega}")
                for side, pin in enumerate((u, v)):
                    if pin == "0":
                        continue
                    deck.append(f"C{name}_{side} {pin} 0 {y.imag/(2*omega)}")
                    if y.real:
                        deck.append(f"Rg{name}_{side} {pin} 0 {2/y.real}")
            u = v
    if power:
        deck.append("Itest 0 p1 " + ("DC 0 AC 1" if f else "DC 1"))
        analysis = f"ac lin 1 {f} {f}" if f else "op\nlet hz = 0\nsetscale hz"
        vectors = "v(p1)"
    else:
        for n in (1, 2):
            deck.append(f"V{n} p{n} 0 DC 0 AC 1 portnum={n} z0=50")
        analysis = f"sp lin 1 {f} {f}"
        vectors = "s_1_1 s_2_1 s_1_2 s_2_2"
    deck.extend([".control", "set numdgt=16", "set wr_singlescale", analysis, f"wrdata result.dat {vectors}", "quit", ".endc", ".end"])
    out.mkdir(parents=True, exist_ok=False)
    (out / "pi.cir").write_text("\n".join(deck) + "\n")
    with (out / "ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "pi.cir"], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
    row = [float(x) for x in (out / "result.dat").read_text().split()]
    require(len(row) == (9 if not power else 3 if f else 2) and all(map(math.isfinite, row))
            and math.isclose(row[0], f, rel_tol=1e-12), "invalid ngspice row")
    return complex(*row[1:]) if power else np.array(row[1::2])+1j*np.array(row[2::2])
