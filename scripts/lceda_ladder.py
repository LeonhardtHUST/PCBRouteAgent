"""Single-frequency ngspice check using a chain of lumped pi sections per edge."""

import math
import subprocess
from collections import defaultdict
from numbers import Integral


def _series(deck, name, a, b, resistance, inductance):
    if resistance:
        tap = f"t{name}" if inductance else b
        deck.append(f"R{name} {a} {tap} {resistance}")
        a = tap
    if inductance:
        deck.append(f"L{name} {a} {b} {inductance}")
    elif not resistance:
        deck.append(f"V{name} {a} {b} DC 0")


def _check_graph(edges, ports):
    graph = defaultdict(set)
    for a, b, length in edges:
        if a == b or not math.isfinite(length) or length <= 0:
            raise ValueError("expected distinct nodes and positive edge length")
        graph[a].add(b)
        graph[b].add(a)
    if any(not isinstance(n, Integral) or isinstance(n, bool) or n < 0 for n in (*graph, *ports)):
        raise ValueError("expected nonnegative integer node IDs")
    if not set(ports) <= graph.keys():
        raise ValueError("missing port in ladder")
    seen = set()
    stack = [ports[0]]
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(graph[node] - seen)
    if seen != graph.keys():
        raise ValueError("disconnected ladder")


def solve(z, y, edges, ports, freq, load, segments, out):
    """Return [S11, S21, S12, S22] at 50 ohms, or PDN driving-point impedance.

    z and y are per metre at freq (Hz). Edge lengths are metres. Every edge
    gets 'segments' equal pi sections, sharing endpoint shunts at junctions.
    Each invocation keeps the deck, log and numeric row in a new directory.
    """
    if not isinstance(segments, Integral) or isinstance(segments, bool) or segments < 1:
        raise ValueError("expected positive integer segment count")
    if len(ports) != (2 if load is None else 3) or (load is None and ports[0] == ports[1]):
        raise ValueError("invalid ladder ports")
    _check_graph(edges, ports)
    freq = float(freq)
    if not z or not all(math.isfinite(v) and v >= 0 for v in (freq, z.real, z.imag, y.real, y.imag)):
        raise ValueError("expected passive RLGC line and nonnegative frequency")
    if not freq and (load is None or z.imag or y):
        raise ValueError("DC requires a resistive line with no shunts and a PDN load")

    omega = 2 * math.pi * freq
    deck = [f"* Line parameters frozen at {freq} Hz"]
    # n0 belongs to the graph. Node 0 is reserved for SPICE ground.
    shunts = defaultdict(float)
    for edge, (start, end, length) in enumerate(edges):
        step = float(length) / segments
        a = f"n{start}"
        for k in range(segments):
            name = f"{edge}_{k}"
            b = f"n{end}" if k + 1 == segments else f"p{name}"
            _series(deck, name, a, b, z.real * step, z.imag * step / omega if freq else 0)
            shunts[a] += step / 2
            shunts[b] += step / 2
            a = b
    for node, length in shunts.items():
        if y.real:
            deck.append(f"Rg{node} {node} 0 {1 / (y.real * length)}")
        if y.imag:
            deck.append(f"C{node} {node} 0 {y.imag * length / omega}")

    if load is None:
        for i, node in enumerate(ports, 1):
            deck.append(f"V{i} n{node} 0 DC 0 AC 1 portnum={i} z0=50")
        analysis = f"sp lin 1 {freq} {freq}"
        vectors = "s_1_1 s_2_1 s_1_2 s_2_2"
    else:
        source, branch, probe = ports
        divider = "dividerOhm" in load
        keys = ("sourceOhm", "sourceH") + (("dividerOhm",) if divider else ("esrOhm", "eslH", "capF"))
        if divider and set(load) != set(keys):
            raise ValueError("ambiguous divider load")
        values = [float(load[k]) for k in keys]
        if not all(math.isfinite(v) and v >= 0 for v in values) or not values[-1]:
            raise ValueError("expected passive source and positive capacitance or divider resistance")
        _series(deck, "source", f"n{source}", "0", *values[:2])
        if divider:
            deck.append(f"Rdivider n{branch} 0 {values[2]}")
        else:
            _series(deck, "dec", f"n{branch}", "dec", *values[2:4])
            deck.append(f"Cdec dec 0 {values[4]}")
        deck.append(f"Itest 0 n{probe} " + ("DC 0 AC 1" if freq else "DC 1"))
        # .op normally uses a node voltage as its scale. Label it explicitly as DC.
        analysis = f"ac lin 1 {freq} {freq}" if freq else "op\nlet hz = 0\nsetscale hz"
        vectors = f"v(n{probe})"

    deck.extend([".control", "set numdgt=16", "set wr_singlescale", analysis, f"wrdata result.dat {vectors}", "quit", ".endc", ".end"])
    out.mkdir(parents=True, exist_ok=False)
    (out / "ladder.cir").write_text("\n".join(deck) + "\n")
    with (out / "ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "ladder.cir"], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True)
    # A failed control command can leave ngspice's exit status at zero.
    row = [float(v) for v in (out / "result.dat").read_text().split()]
    columns = 9 if load is None else (3 if freq else 2)
    if len(row) != columns or not all(map(math.isfinite, row)) or not math.isclose(row[0], freq, rel_tol=1e-12):
        raise ValueError(f"invalid ngspice sample in {out}")
    if load is None:
        return [complex(re, im) for re, im in zip(row[1::2], row[2::2], strict=True)]
    return complex(*row[1:])
