"""Cross-check NOVA AX16 Rev 0.6 differential pairs with a separate 2D FEM solver.

Run from the repository root using an environment with numpy, scipy, triangle
and scikit-fem. This reads only the frozen KiCad file, backdrill table and
published comparison data. No upstream Python is imported.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = os.environ["OMP_NUM_THREADS"] = "1"

import numpy as np
from scipy.constants import c, epsilon_0, mu_0

ROOT = Path(__file__).resolve().parents[1] / "runs/lceda/benchmarks"
SOURCE = ROOT / "nova"
OUT = ROOT / "independent-si"

BOARD = "hardware/rev06/pcie_accel_20l_rev06.kicad_pcb"
DRILL = "releases/rev06/manufacturing/BACKDRILL_TABLE.csv"
AUDIT = "audit/redteam_si_rev06.json"
HASHES = {
    BOARD: "c4d12155c0fea09c8331923563179463b254e6e4d38de32a03b1f8cdc459c93a",
    DRILL: "a4185ee6707773319ef0a3e571ef56b38d1fa042d4804e631a8585a14fd2cb40",
    AUDIT: "bee82a82d5d12eacdbfbd996cc83b9586394ea5133f81e7935b8d20d76100a68",
}
METRICS = ("mean_planar_trace_mm", "static_ohm", "flight_ps", "tdr_fixed_ohm", "tdr_route_ohm", "IL_15p25GHz_dB", "IL_16GHz_dB")


def frozen(relative: str) -> str:
    data = (SOURCE / relative).read_bytes()
    if hashlib.sha256(data).hexdigest() != HASHES[relative]:
        raise ValueError(f"changed NOVA Rev 0.6 input: {relative}")
    return data.decode()


@dataclass(frozen=True)
class Profile:
    """Odd-mode half section in µm, with the nearer return below the trace."""

    width: float
    pitch: float
    thickness: float
    near: float
    far: float  # zero on microstrip
    mask: float


@cache
def field(p: Profile, dk: float, refinement: int):
    """Return vacuum and loaded C [F/m] and surface loss geometry [1/m]."""
    import skfem as fem
    import triangle
    from skfem.helpers import dot, grad

    left = (p.pitch - p.width) / 2
    right = left + p.width
    t = p.thickness
    wall = right + (650 if p.far else 1600)
    ceiling = t + p.far if p.far else 1600
    points = [(0, -p.near), (wall, -p.near), (wall, ceiling), (0, ceiling), (left, 0), (right, 0), (right, t), (left, t)]
    edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4)]
    if p.mask:
        m = p.mask
        points += [(0, 0), (wall, 0), (0, m), (left - m, m), (left - m, t + m), (right + m, t + m), (right + m, m), (wall, m)]
        edges += [(8, 4), (5, 9), *[(i, i + 1) for i in range(10, 15)]]
    # Seed the singular corners on the metal boundary. Triangle fills in the
    # dielectric, honouring copper and material interfaces.
    for start, end in edges[4:8]:
        u, v = np.array(points[start]), np.array(points[end])
        direction = (v - u) / np.linalg.norm(v - u)
        for offset in np.geomspace(0.01, np.linalg.norm(v - u) / 3, 10):
            points.extend([u + offset * direction, v - offset * direction])
    data = triangle.triangulate(dict(vertices=points, segments=edges, holes=[[p.pitch / 2, t / 2]]), "pq29Q")
    mesh = fem.MeshTri(data["vertices"].T.copy(), data["triangles"].T.copy()).refined(refinement)
    basis = fem.Basis(mesh, fem.ElementTriP2())
    metal = mesh.facets_satisfying(lambda xy: (xy[0] >= left) & (xy[0] <= right) & (xy[1] >= 0) & (xy[1] <= t), boundaries_only=True)
    grounds = mesh.facets_satisfying(lambda xy: np.isclose(xy[1], -p.near) | (bool(p.far) & np.isclose(xy[1], ceiling)), boundaries_only=True)
    odd = mesh.facets_satisfying(lambda xy: xy[0] == 0, boundaries_only=True)
    fixed = basis.get_dofs(facets=np.r_[metal, grounds, odd]).all()
    potential = basis.zeros()
    potential[basis.get_dofs(facets=metal).all()] = 1.0

    @fem.BilinearForm
    def stiffness(u, v, w):
        return w.eps * dot(grad(u), grad(v))

    def solve(eps):
        a = stiffness.assemble(basis, eps=eps)
        v = fem.solve(*fem.condense(a, basis.zeros(), D=fixed, x=potential.copy()))
        return v @ (a @ v), v

    vacuum, v = solve(1.0)
    if p.mask:
        x, y = basis.global_coordinates()
        film = (y <= m) | ((x > left - m) & (x < right + m) & (y < t + m))
        loaded, _ = solve(np.where(y < 0, dk, np.where(film, 3.5, 1.0)))
    else:
        loaded = dk * vacuum

    # In vacuum TEM, the normalized surface current is |grad V| / ∫|grad V|² dA.
    # Integrate its square over trace and actual planes, excluding the odd-mode cut.
    boundary = fem.FacetBasis(mesh, fem.ElementTriP2(), facets=np.r_[metal, grounds])
    surface = np.sum(boundary.interpolate(v).grad ** 2 * boundary.dx)
    return vacuum * epsilon_0, loaded * epsilon_0, surface * 1e6 / vacuum**2, mesh.nelements


@dataclass(frozen=True)
class Track:
    a: complex
    b: complex
    width: float
    layer: str


@dataclass(frozen=True)
class Barrel:
    span: float
    stub: float
    uncut: float
    drill: float
    from_outer: bool


def sections(track: Track, mate: list[Track]):
    """Project parallel tracks onto the trace and take the closest at each cut."""
    length = abs(track.b - track.a)
    rotation = (track.b - track.a).conjugate() / length
    spans = [(0.0, length, 3.0)]  # published isolated-line convention, mm
    for other in mate:
        if other.layer != track.layer:
            continue
        u, v = (other.a - track.a) * rotation, (other.b - track.a) * rotation
        if abs((v - u).imag) > 1e-6 * abs(v - u):
            continue
        lo, hi = max(0.0, min(u.real, v.real)), min(length, max(u.real, v.real))
        pitch = round(abs(u.imag), 5)
        if hi - lo > 1e-5 and pitch < 1.5:
            spans.append((lo, hi, pitch))
    cuts = sorted({x for lo, hi, _ in spans for x in (lo, hi)})
    for a, b in zip(cuts, cuts[1:]):
        if b - a > 1e-10:
            yield b - a, min(p for lo, hi, p in spans if lo <= a and b <= hi)


def extract(board: str, drill: str, press: int):
    """Parse the hash-pinned export only. All series capacitors are ideal shorts."""
    names = dict(re.findall(r'\(net (\d+) "((?:PCIE|QSFP\d)_(?:[RT]X\d+(?:_AC)?|REFCLK_100M)_[PN])"\)', board))
    pairs = sorted({s[:-2] for s in names.values() if "_AC_" not in s})
    stack = re.findall(r'\(layer "([^"]+)" \(type "[^"]+"\) (?:\(color "[^"]+"\) )?\(thickness ([\d.]+)\)', board)
    planes = set(re.findall(r'\(zone \(net 1\) \(net_name "GND"\) \(layer "(In\d+\.Cu)"\)', board))
    materials = re.findall(r"\(epsilon_r ([\d.]+)\) \(loss_tangent ([\d.]+)\)", board)
    if len(pairs) != 49 or len(stack) != 41 or len(planes) != 6 or len(materials) != 19:
        raise ValueError("incomplete Rev 0.6 stack or serial nets")
    ((dk, df),) = set(materials)
    center, thickness = {}, {}
    height = 0.0
    for layer, raw in stack:
        t = float(raw) * (press / 100 if layer.startswith("dielectric") else 1.0)
        thickness[layer] = t
        center[layer] = height + t / 2
        height += t

    tracks = defaultdict(list)
    for x, y, a, b, w, layer, net in re.findall(
        r'\(segment \(start (\S+) ([\d.]+)\) \(end (\S+) ([\d.]+)\) \(width ([\d.]+)\) \(layer "([^"]+)"\) \(net (\d+)\)', board
    ):
        if net in names:
            tracks[names[net]].append(Track(complex(float(x), float(y)), complex(float(a), float(b)), float(w), layer))
    holes = {
        (names[net], complex(float(x), float(y))): float(d)
        for x, y, d, net in re.findall(r"\(via \(at (\S+) ([\d.]+)\) .*?\(drill ([\d.]+)\) .*?\(net (\d+)\)", board)
        if net in names
    }
    residuals = {(r["net"], complex(float(r["X_mm"]), float(r["Y_down_mm"]))): float(r["target_residual_mm"]) for r in csv.DictReader(io.StringIO(drill))}
    if sum(map(len, tracks.values())) != 5328 or len(holes) != 160 or len(residuals) != 102:
        raise ValueError("incomplete serial geometry")

    def profile(layer, width, pitch):
        distances = [
            min((abs(center[g] - center[layer]) - (thickness[g] + thickness[layer]) / 2 for g in planes if (center[g] > center[layer]) == side), default=0)
            for side in (False, True)
        ]
        near, far = sorted(distances) if all(distances) else (max(distances), 0)
        mask = thickness[layer.replace(".Cu", ".Mask")] if not far else 0
        return Profile(*(round(x * 1000, 7) for x in (width, pitch, thickness[layer], near, far, mask)))

    def leg(pair, side):
        for net in (f"{pair}_AC_{side}", f"{pair}_{side}"):
            if net not in tracks and "_AC_" in net:
                continue
            mate = tracks[net[:-1] + ("P" if side == "N" else "N")]
            path = tracks[net]
            for i, track in enumerate(path):
                if i and track.a != path[i - 1].b:
                    raise ValueError(f"{net} discontinuous")
                for length, pitch in sections(track, mate):
                    yield profile(track.layer, track.width, pitch), length
                # Each final via terminates at the top-side ASIC.
                destination = path[i + 1].layer if i + 1 < len(path) else "F.Cu"
                site = (net, track.b)
                if site in holes:
                    span = abs(center[track.layer] - center[destination])
                    stub = center["B.Cu"] - center["F.Cu"] - span
                    yield Barrel(span, residuals.pop(site, stub), stub, holes.pop(site), track.layer in ("F.Cu", "B.Cu"))
                elif destination != track.layer and "_AC_" not in net:
                    raise ValueError(f"{net} missing via")

    routes = {name: [list(leg(name, side)) for side in "PN"] for name in pairs}
    if holes or residuals:
        raise ValueError("unmatched via or backdrill")
    return routes, float(dk), float(df)


def line_scattering(gamma_d, z, port):
    """Symmetric two-port S11, S21 from a travelling wave and its reflections."""
    reflection = (z - port) / (z + port)
    wave = np.exp(-gamma_d)
    denom = 1 - (wave * reflection) ** 2
    return reflection * (1 - wave**2) / denom, wave * (1 - reflection**2) / denom


def join(left, right):
    """Look into a symmetric section terminated by a previously solved network."""
    r, t = left
    load, transfer = right
    fwd = t / (1 - r * load)
    return r + t * fwd * load, fwd * transfer


def solve_pair(legs, reference, dk, df, refinement, *, backdrill=True):
    # Keep the published TDR sampling and edge rate. Use a first-order logarithmic
    # dielectric, with constant loss tangent referenced to 13 GHz.
    freq = np.arange(4001) * 25e6
    freq[0] = 12.5e6
    jw = 2j * np.pi * freq
    dielectric = dk * (1 - df * (2 / np.pi * np.log(freq / 13e9) + 1j))
    port = reference / 2
    sigma = 58e6
    skin = np.sqrt(jw * mu_0 / sigma)

    @cache
    def line(p):
        vacuum, loaded, factor, _ = field(p, dk, refinement)
        inductance = 1 / (c**2 * vacuum)
        dc = 1e12 / (sigma * p.width * p.thickness)
        zskin = skin * factor
        series = jw * inductance + zskin / np.tanh(zskin / dc)
        shunt = jw * (vacuum + (loaded - vacuum) * (dielectric - 1) / (dk - 1))
        return (2 * math.sqrt(inductance / loaded), math.sqrt(inductance * loaded) * 1e9, np.sqrt(series * shunt) * 1e-3, np.sqrt(series / shunt))

    def leg(events):
        length = weighted = delay = 0.0
        network = (0.0, 1.0)
        for event in reversed(events):
            if isinstance(event, Barrel):
                delay += event.span * 1e9 * math.sqrt(dk) / c
                gamma = jw * np.sqrt(dielectric) * 1e-3 / c
                z = math.sqrt(mu_0 / epsilon_0) / (2 * np.pi) * math.log(0.7 / event.drill) / np.sqrt(dielectric)
                body = line_scattering(gamma * event.span, z, port)
                stub = event.stub if backdrill else event.uncut
                y = port * np.tanh(gamma * stub) / z
                tap = -y / (2 + y), 2 / (2 + y)
                for block in (tap, body) if event.from_outer else (body, tap):
                    network = join(block, network)
            else:
                profile, distance = event
                static, flight, gamma, z = line(profile)
                length += distance
                weighted += distance * static
                delay += distance * flight
                network = join(line_scattering(gamma * distance, z, port), network)
        return length, weighted / length, delay, *network

    length, static, delay, s11, s21 = ((a + b) / 2 for a, b in zip(*(leg(events) for events in legs)))
    loss = -20 * np.log10(np.abs(s21))
    n = 80000
    impulse = np.fft.irfft(s11 * np.exp(-0.5 * (freq * 2 * np.pi * 15e-12 / 2.563) ** 2), n)
    rho = np.cumsum(np.roll(impulse, n // 2))
    tdr = reference * (1 + rho) / (1 - rho)
    time = (np.arange(n) - n // 2) * 0.5
    fixed = np.median(tdr[(time > 200) & (time < 700)])
    route = np.median(tdr[(time > 0.4 * delay) & (time < 1.6 * delay)])
    return dict(
        mean_planar_trace_mm=length,
        static_ohm=static,
        flight_ps=delay,
        tdr_fixed_ohm=fixed,
        tdr_route_ohm=route,
        IL_15p25GHz_dB=loss[610],
        IL_16GHz_dB=loss[640],
    )


def compare(coarse, fine, reference):
    """Use absolute dB discrepancies and percent errors for time and impedance."""
    errors = {}
    convergence = {}
    passed = True
    for key in METRICS:
        if not all(key in row and math.isfinite(row[key]) and row[key] > 0 for row in (coarse, fine, reference)):
            raise ValueError(f"missing or invalid {key} for Rev 0.6")
        value = fine[key]
        diff = abs(value - reference[key])
        convergence[key] = 100 * abs(value - coarse[key]) / value
        if key.endswith("_dB"):
            errors[key] = diff
            passed &= diff <= 0.5
        elif key == "mean_planar_trace_mm":
            errors[key] = diff
            passed &= diff <= 1e-6
        else:
            errors[key + "_pct"] = 100 * diff / reference[key]
            passed &= errors[key + "_pct"] <= 5
        passed &= convergence[key] <= 3
    return dict(coarse=coarse, fine=fine, reference={k: reference[k] for k in METRICS}, absolute_error=errors, mesh_change_pct=convergence, passed=bool(passed))


def sweep(press: int, audit):
    routes, dk, df = extract(frozen(BOARD), frozen(DRILL), press)
    reference = audit["channel_evidence"]
    if set(routes) != set(reference["by_pair"]):
        raise ValueError("incomplete reference channels")
    channels = {}
    for pair, legs in routes.items():
        port = 85 if pair.startswith("PCIE") else 100
        expected = dict(zip(reference["columns"], reference["by_pair"][pair][str(press)], strict=True))
        coarse, fine = (solve_pair(legs, port, dk, df, k) for k in (0, 1))
        channels[pair] = compare(coarse, fine, expected)
        if len(channels) % 10 == 0:
            print(f"{press}% press: {len(channels)} pairs", flush=True)
    control = solve_pair(routes["QSFP2_RX1"], 100, dk, df, 1, backdrill=False)
    control_ref = audit["QSFP2_RX1"]["IL_15p25GHz_dB_by_press_pct"][str(press)]["no_backdrill"]
    control_error = abs(control["IL_15p25GHz_dB"] - control_ref)
    profiles = [event[0] for legs in routes.values() for leg in legs for event in leg if not isinstance(event, Barrel)]
    (neck,) = {p for p in profiles if p.pitch == 324}
    vacuum, loaded, *_ = field(neck, dk, 1)
    neck_z = 2 / (c * math.sqrt(vacuum * loaded))
    low = [name for name, row in channels.items() if name.startswith("QSFP") and row["fine"]["static_ohm"] < 95]
    tdr_misses = []
    for name, row in channels.items():
        lower, upper = (82, 88) if name.startswith("PCIE") else (95, 105)
        if not all(lower <= row["fine"][k] <= upper for k in ("tdr_route_ohm", "tdr_fixed_ohm")):
            tdr_misses.append(name)
    stats = dict(
        pairs=len(channels),
        sections=len(profiles),
        profiles=len(set(profiles)),
        triangles=[sum(field(p, dk, k)[-1] for p in set(profiles)) for k in (0, 1)],
        qsfp_below_95_ohm=low,
        neck_324_ohm=neck_z,
        tdr_median_misses=tdr_misses,
        no_backdrill_QSFP2_RX1=control,
        no_backdrill_reference_15p25GHz_dB=control_ref,
        no_backdrill_error_15p25GHz_dB=control_error,
    )
    for key in ("absolute_error", "mesh_change_pct"):
        stats[key + "_max"] = {k: max(row[key][k] for row in channels.values()) for k in channels["QSFP2_RX1"][key]}
    stats["passed"] = bool(
        all(r["passed"] for r in channels.values())
        and len(low) == (16 if press == 95 else 0)
        and (neck_z < 95) == (press == 95)
        and control_error <= 0.5
        and not tdr_misses
    )
    print(json.dumps(stats), flush=True)
    return dict(summary=stats, channels=channels)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    audit = json.loads(frozen(AUDIT))
    results = {}
    for press in (100, 95, 105):
        results[press] = sweep(press, audit)
        (OUT / f"press-{press}.json").write_text(json.dumps(results[press], indent=2, allow_nan=False))
    summary = {press: r["summary"] for press, r in results.items()}
    report = dict(
        inputs=HASHES,
        scope="Quasi-TEM odd mode, smooth copper, coax via approximation, ideal AC links. No package or connector.",
        method="Quadratic triangular FEM, surface current integration, recursive scattering",
        limits=dict(impedance_or_flight_pct=5, loss_dB=0.5, mesh_change_pct=3),
        press_pct=summary,
        passed=all(s["passed"] for s in summary.values()),
    )
    (OUT / "summary.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
