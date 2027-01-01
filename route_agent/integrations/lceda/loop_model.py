"""Reduce a verified added-copper tree to ordered two-port sections and a bypass stub."""
import math
from collections import defaultdict

import numpy as np
from shapely import LineString

from . import via_loop
from .constraints import _point


def _tap(pad, port, lines):
    """Locate one unambiguous inline bypass contact using the inscribed pad disk."""
    anchored = any(port in (a, b) for a, b, _ in lines)
    if pad["shape"] not in {"RECT", "ROUND", "ROUNDRECT", "CIRCLE", "OVAL", "ELLIPSE"}:
        raise ValueError("unsupported bypass pad")
    hits = []
    for a, b, row in lines:
        if a[0] != port[0] or port in (a, b):
            continue
        dx, dy = b[1]-a[1], b[2]-a[2]
        t = ((port[1]-a[1])*dx+(port[2]-a[2])*dy)/(dx*dx+dy*dy)
        t = min(1, max(0, t))
        point = (a[0], a[1]+t*dx, a[2]+t*dy)
        offset = math.dist(point[1:], port[1:])
        if offset < min(pad["width"], pad["height"])*5e5 + row["width"]*12700:
            if anchored or t in (0, 1):
                raise ValueError("ambiguous bypass contact")
            hits.append((row, point, offset/1e6))
    if anchored:
        return None
    if len(hits) != 1:
        raise ValueError("missing or ambiguous bypass contact")
    return hits[0]


def _check_contacts(lines):
    """Reject hidden same-net bridges. Adjacent bends may share their end caps."""
    axes = []
    for a, b, row in lines:
        axis = LineString([a[1:], b[1:]])
        radius = row["width"]*12700
        for c, d, other, width in axes:
            if a[0] != c[0] or axis.distance(other) > radius+width:
                continue
            shared = {a, b} & {c, d}
            if shared and axis.intersection(other).geom_type == "Point":
                continue
            # Short chamfers can be narrower than the trace. Allow only
            # end-cap contact at the ends of the intervening segment.
            if not shared and axis.disjoint(other):
                distance = axis.distance(other)
                ends = [{x, y} for x, y, _ in lines]
                if any({x, y} in ends and math.isclose(math.dist(x[1:], y[1:]), distance)
                       and (x[1]-u[1])*(v[1]-y[1]) + (x[2]-u[2])*(v[2]-y[2]) >= 0
                       for x, u in ((a, b), (b, a)) for y, v in ((c, d), (d, c))):
                    continue
            raise ValueError("unmodelled bridge or overlapping tree edges")
        axes.append((a, b, axis, radius))


def paths(plan, geometry, net, pins, line_section, *, plating_mm, max_distance_mm):
    """Order one two-pin path and optionally one shunt branch by physical layer and nm.

    pins are (reference, pad number) pairs, load first for a rail. This model
    requires pad-centre endpoints for main ports, no pre-existing branches or
    hidden stubs. An inline bypass is de-embedded at the projected contact.
    """
    if len(pins) not in (2, 3) or len(set(pins)) != len(pins):
        raise ValueError("expected two terminals and at most one bypass")
    if any(row["net"] == net for k in ("lines", "vias", "zones") for row in geometry.get(k, [])):
        raise ValueError("existing target copper cannot be omitted")
    pads = [p for p in geometry["pads"] if p["net"] == net]
    ports = {(p["reference"], p["number"]): (p["layer"], *_point(p)) for p in pads if not p.get("hole")}
    if ports.keys() != set(pins) or len(pads) != len(pins) or len(set(ports.values())) != len(pins):
        raise ValueError("ambiguous loop terminals")
    graph = defaultdict(list)

    def add(a, b, section):
        if a == b or not all(math.isfinite(section[k]) and section[k] > 0 for k in
                             ("lengthMm", "areaMm2", "resistanceOhm", "inductanceH", "capacitanceF")):
            raise ValueError("invalid passive section")
        graph[a].append((b, section))
        graph[b].append((a, section))

    lines = []
    for row in plan["lines"]:
        if row["net"] != net:
            continue
        a, b = [(row["layer"], round(row["x"+i]*25400), -round(row["y"+i]*25400)) for i in ("1", "2")]
        if a == b:
            raise ValueError("zero length loop edge")
        lines.append((a, b, row))
    contact = None
    if len(pins) == 3:
        pad, = [p for p in pads if (p["reference"], p["number"]) == pins[2]]
        contact = _tap(pad, ports[pins[2]], lines)
    _check_contacts(lines)
    for a, b, row in lines:
        if contact and row is contact[0]:
            _, point, offset = contact
            ports[pins[2]] = point
            for end in (a, b):
                section = line_section(row, math.dist(end[1:], point[1:])/1e6)
                add(end, point, dict(section, tapOffsetMm=offset))
        else:
            add(a, b, line_section(row, math.dist(a[1:], b[1:])/1e6))
    for row in via_loop.extract(plan, geometry, net, plating_mm=plating_mm, max_distance_mm=max_distance_mm):
        a, b = [(layer, *row["signalNm"]) for layer in row["layers"]]
        add(a, b, row)

    # Common path from the root to both destinations ends at the shunt tap.
    root = ports[pins[0]]
    parent = {root: None}
    queue = [root]
    for a in queue:
        for b, section in graph[a]:
            if b not in parent:
                parent[b] = (a, section)
                queue.append(b)
    if len(parent) != len(graph) or sum(map(len, graph.values())) != 2*(len(graph)-1):
        raise ValueError("loop model requires one connected tree")

    def chain(pin):
        n = ports[pin]
        if n not in parent:
            raise ValueError("terminal is not a trace endpoint")
        result = []
        while n != root:
            n, section = parent[n]
            result.append(section)
        return result[::-1]

    main = chain(pins[1])
    branch = chain(pins[2]) if len(pins) == 3 else []
    tap = 0
    while tap < min(len(main), len(branch)) and main[tap] is branch[tap]:
        tap += 1
    if len(main) + len(branch) - tap != len(graph)-1:
        raise ValueError("unmodelled branch")
    return main, tap, branch[tap:]


def _cascade(sections, s):
    """ABCD product of symmetric pi sections with series RL and shunt C."""
    a, b, c, d = 1., 0., 0., 1.
    for r in sections:
        z = r["resistanceOhm"] + s*r["inductanceH"]
        y = .5*s*r["capacitanceF"]
        g = 1 + z*y
        h = y*(1+g)
        a, b, c, d = a*g+b*h, a*z+b*g, c*g+d*h, c*z+d*g
    return a, b, c, d


def _input(sections, s, load):
    a, b, c, d = _cascade(sections, s)
    return (a*load+b)/(c*load+d)


def channel(signal, hz, reference):
    a, b, c, d = _cascade(signal, 2j*np.pi*hz)
    den = a+b/reference+c*reference+d
    return (a+b/reference-c*reference-d)/den, 2/den


def impedance(power, device, hz, *, source_ohm, source_h):
    lo, hi = device["bandHz"]
    tap = device["tapIndex"]
    if not (type(tap) is int and 0 <= tap <= len(power) and np.all((lo <= hz) & (hz <= hi))):
        raise ValueError("invalid tap or outside biased model band")
    s = 2j*np.pi*hz
    z = device["esrOhm"] + s*device["eslH"] + 1/(s*device["capacitanceF"])
    shunt = _input(device["stub"], s, z)
    rail = _input(power[tap:], s, source_ohm+s*source_h)
    return _input(power[:tap], s, 1/(1/shunt+1/rail))
