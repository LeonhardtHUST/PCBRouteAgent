"""Named blind / buried / blind transitions on a frozen LCEDA copper stack."""
from __future__ import annotations

from collections import defaultdict

ViaChain = tuple[str, str, str] | list[str]


def check_options(chain: ViaChain | None, via_layer=None, blind_rule=None, manual_layer=None) -> None:
    if chain is None:
        return
    if any(x is not None for x in (via_layer, blind_rule, manual_layer)):
        raise ValueError("via_chain conflicts with via_layer, blind_rule or manualLayer")
    if (not isinstance(chain, (tuple, list)) or len(chain) != 3
            or any(not isinstance(s, str) or not s or s.strip() != s or not s.isprintable() for s in chain)
            or len(set(chain)) != 3):
        raise ValueError("expected three distinct named via rules")


def _trace(lines, layer, start):
    # extract_delta uses one coordinate grid for both lines and vias. A via
    # merely overlapping an unrelated segment is not proof of a routed link.
    edges = defaultdict(set)
    for line in lines:
        if line["layer"] == layer:
            a, b = (line["x1"], line["y1"]), (line["x2"], line["y2"])
            edges[a].add(b)
            edges[b].add(a)
    pending, visited = [start], set()
    while pending:
        point = pending.pop()
        if point not in visited:
            visited.add(point)
            pending.extend(edges[point] - visited)
    return visited, edges.keys()


def check_pad_order(delta: dict, chain: ViaChain, geometry: dict) -> None:
    """Verify direction against the two original pads, even with both pads on top."""
    lines = delta["plan"]["lines"]
    vias = {v["blindRule"]: v for v in delta["plan"]["vias"]}
    pads = [p for p in geometry["pads"] if p["net"] == lines[0]["net"]]
    for pad, rule in zip(pads, (chain[0], chain[2]), strict=True):
        via = vias[rule]
        layer = pad["layer"]
        if layer not in (1, 2) or layer not in via["layers"]:
            raise ValueError("via chain does not reach the requested pad layer")
        points, _ = _trace(lines, layer, (via["x"], via["y"]))
        # PNS starts at pad centers. Convert exchanged mil back to KiCad's nm grid.
        center = round(pad["x"] * 1e6), round(-pad["y"] * 1e6)
        if center not in {(round(x * 25400), round(y * 25400)) for x, y in points}:
            raise ValueError("via chain does not follow frozen pad order")


def check_chain(delta: dict, chain: ViaChain) -> tuple[int, int]:
    """The exchange carries two endpoints per via, sorted by stack order, not by route."""
    check_options(chain)
    stack = delta["report"]["copperLayers"]
    plan = delta["plan"]
    by_name = {v.get("blindRule"): v["layers"] for v in plan["vias"]}
    if (len(plan["vias"]) != 3 or by_name.keys() != set(chain)
            or any(len(pair) != 2 or any(type(i) is not int for i in pair) for pair in by_name.values())):
        raise ValueError("missing or unexpected named via")
    outer = {1, 2}
    inner = set(stack[1:-1])
    entry, middle, exit_via = (by_name[k] for k in chain)
    ends = []
    for pair in (entry, exit_via):
        if len(outer.intersection(pair)) != 1 or len(inner.intersection(pair)) != 1:
            raise ValueError("expected blind via at both ends of chain")
        ends.append(next(i for i in pair if i in inner))
    if (ends[0] == ends[1] or set(middle) != set(ends)
            or any(stack.index(a) >= stack.index(b) for a, b in by_name.values())):
        raise ValueError("disconnected or reversed via span")
    if (any(type(line["layer"]) is not int for line in plan["lines"])
            or {line["layer"] for line in plan["lines"]} != set(entry + exit_via)):
        raise ValueError("unexpected routing layers for via chain")
    sites = {v["blindRule"]: (v["x"], v["y"]) for v in plan["vias"]}
    if len(set(sites.values())) != 3:
        raise ValueError("stacked via sites are unsupported")
    for layer, left, right in zip(ends, chain[:2], chain[1:], strict=True):
        visited, points = _trace(plan["lines"], layer, sites[left])
        if sites[right] not in visited or visited != points:
            raise ValueError("disconnected inner layer trace")
    return ends[0], ends[1]
