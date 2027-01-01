"""Steady Joule heating of the verified V_LED coupon trace between pad centres."""
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.linalg import solve_banded

if __package__:
    from .lceda_coupon_sim import digest, require
else:
    from lceda_coupon_sim import digest, require

PINS = ("D1.2", "C1.1", "R1.1")
K = 400.0  # W/(m K), coupon assumption
ALPHA = .00393  # 1/K at 20 C, coupon assumption
MESHES = (64, 128)
MAX_ITER = 100
TOL = 1e-10


def _number(value):
    require(type(value) in (int, float) and math.isfinite(value), "invalid coupon thermal input")
    return float(value)


def _path(network):
    """KCL on a tree gives full current on the unique path and zero on all stubs."""
    require(tuple(network.get("pins", ())) == PINS, "unexpected V_LED pins")
    edges, ports = network.get("edges", ()), network.get("ports", ())
    graph = [[] for _ in range(len(edges) + 1)]

    def node(i):
        return type(i) is int and 0 <= i < len(graph)

    require(len(ports) == 3 and all(map(node, ports)) and len(set(ports)) == 3, "invalid V_LED ports")
    source, _, load = ports
    for i, (a, b, length) in enumerate(edges):
        require(node(a) and node(b) and a != b and _number(length) > 0, "invalid V_LED edge")
        graph[a].append((b, i))
        graph[b].append((a, i))
    parent = {source: None}
    stack = [source]
    while stack:
        a = stack.pop()
        for b, i in graph[a]:
            if b not in parent:
                parent[b] = (a, i)
                stack.append(b)
    # A connected graph with one more node than edges is a tree.
    require(len(parent) == len(graph), "expected a connected V_LED tree")
    path = []
    while load != source:
        load, i = parent[load]
        path.append(i)
    return path[::-1]


def _mesh(n, length, area, rho, current, factor):
    """Solve the 1-D heat equation with temperature-dependent nodal Joule loads."""
    dx = length / n
    conductance = K * area / dx
    laplacian = np.empty((3, n-1))
    laplacian[:] = np.array([[-1.], [2.], [-1.]]) * conductance
    rise = np.zeros(n+1)
    for iteration in range(1, MAX_ITER+1):
        resistance = (rho * dx / area) * (factor + ALPHA * rise)
        resistance[[0, -1]] *= .5  # half a control volume at each isothermal pad
        power = current * current * resistance
        updated = solve_banded((1, 1), laplacian, power[1:-1])
        change = float(np.max(abs(updated - rise[1:-1])))
        rise[1:-1] = updated
        if change <= TOL * float(rise.max()):
            break
    else:
        raise ValueError("coupon electrothermal iteration did not converge")
    loss = float(power.sum())
    sinks = [float(conductance * rise[i] + power[j]) for i, j in ((1, 0), (-2, -1))]
    drop = current * float(resistance.sum())
    require(math.isclose(sum(sinks), loss, rel_tol=1e-9) and math.isclose(current * drop, loss),
            "coupon electrothermal power imbalance")
    return dict(segments=n, iterations=iteration, lastChangeK=change, peakRiseK=float(rise.max()),
                lossW=loss, dropV=drop, sinkW=dict(zip((PINS[0], PINS[2]), sinks, strict=True)),
                balanceErrorW=abs(sum(sinks) - loss))


def solve(network, stack, *, current_a, ambient_c, limit_c):
    """Use an explicit coupon RMS load independent of the PDN step and product limits."""
    current, ambient, limit = map(_number, (current_a, ambient_c, limit_c))
    width, thickness, rho = (_number(stack.get(k)) for k in ("width_mm", "thickness_mm", "rho"))
    area = width * thickness * 1e-6
    factor = 1 + ALPHA * (ambient - 20)
    require(current >= 0 and limit > ambient and factor > 0 and min(width, thickness, rho, area) > 0
            and math.isfinite(area), "invalid coupon current, temperatures or material")
    path = _path(network)
    length = math.fsum(network["edges"][i][2] for i in path)

    # With insulated sides and open stubs, temperature depends only on path distance.
    # The exact solution for 1 + alpha*(T-20) is proportional to a centred cosine.
    angle = .5 * current * length / area * math.sqrt(ALPHA * rho / K)
    require(angle < math.pi / 2, "no stable steady state for coupon current")
    peak = factor / ALPHA * 2 * math.sin(angle / 2)**2 / math.cos(angle)
    resistance = rho * length / area * factor * (math.tan(angle) / angle if angle else 1)
    meshes = [_mesh(n, length, area, rho, current, factor) for n in MESHES]
    fine = meshes[-1]
    require(math.isclose(fine["peakRiseK"], peak, rel_tol=1e-4)
            and math.isclose(fine["dropV"], current * resistance, rel_tol=1e-4),
            "coupon mesh disagrees with analytic solution")
    ratios = [row["peakRiseK"] / (limit - ambient) for row in meshes]
    ratios.append(peak / (limit - ambient))
    model = dict(scope="V_LED coupon only, steady 1-D copper, uniform section, DC-equivalent RMS load",
                 source=PINS[0], load=PINS[2], openCap=PINS[1], isothermalAtAmbient=[PINS[0], PINS[2]],
                 insulated="all other boundaries including C1.1",
                 excluded="GND return, contacts, packages, board heat spreading, convection and radiation",
                 currentRmsA=current, ambientC=ambient, limitC=limit, rho20OhmM=rho,
                 conductivityWmK=K, alphaPerK=ALPHA, segments=list(MESHES), maxIterations=MAX_ITER,
                 relativeTolerance=TOL, bounds="mesh and analytic spread, not an uncertainty bound")
    return dict(model=model, pathEdges=path, lengthM=length, areaM2=area, hotspotFromSourceM=length/2,
                meshes=meshes, refinements=len(meshes)-1, analytic=dict(peakRiseK=peak, dropV=current * resistance),
                peakC=ambient + fine["peakRiseK"], lossW=fine["lossW"], dropV=fine["dropV"],
                riseRatio=ratios[-2], riseBounds=[min(ratios), max(ratios)], passed=max(ratios) <= 1)


def nominal_load(path, expected_sha256):
    """Transfer only the reviewed RMS test excitation from Connect's PWM fixture."""
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected_sha256, "different PWM report")
    case = json.loads(raw)["nominal"]
    require(case["status"] == "converged" and case["fixtureDecision"] == "PASS",
            "unqualified nominal PWM fixture")
    last = case["iterations"][-1]
    current = last["waves"]["fine"]["rmsA"]
    require(last["pwmDecision"] == last["barDecision"] == "PASS"
            and all(type(a) in (float, int) and math.isfinite(a) and a > 0
                    and math.isclose(a, current, rel_tol=1e-4)
                    for a in (current, last["waves"]["coarse"]["rmsA"], case["reference"]["rmsA"])),
            "unverified PWM current")
    return dict(resultsSha256=expected_sha256, case="nominal", currentRmsA=current)


def solve_loaded(result, load):
    """Apply the same excitation and thermal boundary before and after editor replay."""
    heat = solve(result["networks"]["V_LED"], result["sections"]["V_LED"], current_a=load["currentRmsA"],
                 ambient_c=25, limit_c=30)
    heat["model"]["excitation"] = load
    heat["model"]["solver"] = digest(Path(__file__))
    return heat
