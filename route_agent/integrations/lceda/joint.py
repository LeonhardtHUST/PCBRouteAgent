"""Compare complete, independently reviewed multi-net additions on one frozen board."""

import hashlib
import json
import math
import re
from copy import deepcopy

from .electrical import FAST, _positive, layout_score, validate_intent
from .feedback import _number, optimize


def input_digest(plan: dict, geometry: dict) -> str:
    """Bind the entire workboard, including protected copper, and the exact mil plan."""
    raw = json.dumps([geometry, plan], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def power_retry(plan, rules, net, *, pdn, thermal):
    """Propose a uniform rail retry from worst-case ratios, never a qualification.

    Try removing one layer change when over budget. A failed attempt leaves
    earlier completions available. Frozen chains cannot accept this hint.
    """
    if not all(map(_number, (pdn, thermal))):
        raise ValueError("invalid power budget ratio")
    widths = [line["width"] for line in plan["lines"] if line["net"] == net]
    if not widths or not all(map(_positive, widths)):
        raise ValueError("missing power trace width")
    vias = sum(v["net"] == net for v in plan["vias"])
    width = max(widths)
    if max(pdn, thermal) > 1:
        # Bounded trial step for spreading inductance and Joule heating.
        # The next full solve must establish the actual response.
        scale = min(3, max(min(2, pdn)**2, math.sqrt(thermal)))
        width = math.ceil(width * scale)
        vias = max(0, vias - 1)
    mm = min(rules["max_track_width_mm"], max(rules["min_track_width_mm"], width * .0254))
    return dict(widthMm=round(mm, 6), maxVias=vias)


def _estimate(plan, geometry, targets, fast, power):
    if (set(plan) != {"unit", "lines", "vias"} or plan["unit"] != "mil"
            or any(type(plan[k]) is not list for k in ("lines", "vias"))
            or {r["net"] for k in ("lines", "vias") for r in plan[k]} != targets
            or not (fast | power) <= {r["net"] for r in plan["lines"]}):
        raise ValueError("expected a complete multi-net mil plan with traces on all electrical targets")
    layers = {layer["id"] for layer in geometry["copper_layers"]}
    for line in plan["lines"]:
        if (type(line["layer"]) is not int or line["layer"] not in layers or not _positive(line["width"])
                or any(type(line[k]) not in (int, float) for k in ("x1", "x2", "y1", "y2"))
                or (line["x1"], line["y1"]) == (line["x2"], line["y2"])):
            raise ValueError("invalid added trace")
    for via in plan["vias"]:
        if (not _positive(via["drill"]) or not _positive(via["diameter"]) or via["diameter"] <= via["drill"]
                or any(type(via[k]) not in (int, float) for k in ("x", "y"))
                or len(via["layers"]) != 2 or len(set(via["layers"])) != 2
                or any(type(layer) is not int or layer not in layers for layer in via["layers"])):
            raise ValueError("invalid added via")
    report = layout_score(plan, geometry)
    rows, specs = report["perNet"], geometry["electricalIntent"]["nets"]
    costs = dict(delayRatio=max(rows[n]["addedDelayPs"] / specs[n]["maxDelayPs"] for n in fast),
                 traceResistanceRatio=max(rows[n]["sumTraceOhm"] / rows[n]["targetOhm"] for n in power),
                 uncoveredMm=max(rows[n]["uncoveredMm"] for n in fast | power),
                 vias=len(plan["vias"]))
    pairs = [n for n in fast if specs[n]["role"] == "differential"]
    if pairs:
        costs["skewRatio"] = max(rows[n]["addedSkewPs"] / specs[n]["maxSkewPs"] for n in pairs)
    return costs, report


def _feedback(rows, digests, *, iterative, require_limits=False):
    if type(rows) is not dict or rows.keys() != digests.keys():
        raise ValueError("missing or unexpected feedback candidate")
    json.dumps(rows, allow_nan=False)
    costs, intervals, models = {}, {}, set()
    weights = dict(si=1, pdn=1)
    if iterative:
        weights["thermal"] = 1
    required = {"inputDigest", "modelDigest", *weights}
    rejected, unresolved = {}, []
    if require_limits:
        required.add("utilization")
    for name, row in sorted(rows.items()):
        if (type(row) is not dict or row.keys() - {"evidence"} != required
                or row["inputDigest"] != digests[name]):
            raise ValueError(f"unbound or incomplete feedback for {name}")
        if require_limits:
            usage = row["utilization"]
            if type(usage) is not dict or usage.keys() != weights.keys() or not all(map(_number, usage.values())):
                raise ValueError(f"invalid absolute utilization for {name}")
            violations = sorted(k for k, value in usage.items() if value > 1)
            if violations:
                rejected[name] = violations
        if type(row["modelDigest"]) is not str or not re.fullmatch("[0-9a-f]{64}", row["modelDigest"]):
            raise ValueError("missing model identity")
        models.add(row["modelDigest"])
        costs[name], intervals[name] = {}, {}
        for metric in weights:
            span = row[metric]
            intervals[name][metric] = span
            if span is None:
                costs[name][metric] = None
                unresolved.append([name, metric])
                continue
            if (type(span) not in (list, tuple) or len(span) != 2
                    or not all(map(_number, span)) or span[0] > span[1]):
                raise ValueError(f"invalid {metric} interval for {name}")
            lo, hi = span
            costs[name][metric] = lo + (hi - lo) / 2
    if len(models) != 1:
        raise ValueError("incomparable feedback models")
    feasible = {key: row for key, row in costs.items() if key not in rejected}
    if unresolved or not feasible:
        return dict(winner=None, frontier=sorted(feasible), costs=costs, rejected=rejected,
                    reason="missing_bounds" if unresolved else "no_feasible_plan", unresolved=unresolved)
    result = optimize(feasible, weights=weights, intervals=intervals)
    result.update(costs=costs, rejected=rejected)
    if result["winner"] is None:
        result["reason"] = "uncertain_comparison"
    return result


def choose(plans: dict[str, dict], geometry: dict, *, evaluate=None) -> dict:
    """Rank already reviewed additions. Default estimates cover added traces only.

    A trusted Python evaluate(plans, geometry) receives copies once. For each key
    it returns inputDigest, modelDigest, si and pdn, plus optional raw evidence.
    If evaluate.iterative is True, the router calls choose after each distinct
    completion. Each row also requires thermal. The callback may nominate a
    fast or power target for the next retry via evaluate.priority_net.
    Set evaluate.require_limits to True to require utilization for every
    metric. This is the worst absolute ratio to its limit, independent of
    relative ranking. Ratios above one disqualify the candidate.
    The shared model SHA-256 freezes ports, stack, materials, band, operating
    conditions, objectives and error definitions. Each cost is a nonnegative
    normalized worst-case [lower, upper] interval, or None if unresolved.
    The caller owns solver budgets and hard checks. This confers no acceptance.
    """
    if (type(geometry) is not dict or type(plans) is not dict or not plans
            or any(type(n) is not str or not n.strip() for n in plans)):
        raise ValueError("expected named multi-net plans")
    if evaluate is not None and not callable(evaluate):
        raise ValueError("expected a trusted evaluation callback")
    try:
        specs = validate_intent(geometry.get("electricalIntent"), geometry["nets"])
        fast = {n for n, s in specs.items() if s["role"] in FAST}
        power = {n for n, s in specs.items() if s["role"] == "power"}
        if not fast or not power:
            raise ValueError("joint ranking needs explicit fast signal and power targets")
        nets = [r["net"] for r in geometry["netRoutes"]] if "netRoutes" in geometry else list(specs)
        targets = set(nets)
        if len(nets) != len(targets) or not set(specs) <= targets <= set(geometry["nets"]):
            raise ValueError("invalid target nets")
        layers = [s["id"] for s in geometry["copper_layers"]]
        copper = [s for s in geometry["stackup"] if s["type"] == "copper"]
        if (len(layers) != len(set(layers)) or [s["id"] for s in copper] != layers
                or any(type(i) is not int for i in layers)
                or any(type(s["id"]) is not int or not _positive(s.get("thickness_mm")) for s in copper)):
            raise ValueError("invalid physical copper stack or thickness")
        digests = {name: input_digest(plan, geometry) for name, plan in plans.items()}
        costs, reports = {}, {}
        for name, plan in plans.items():
            costs[name], reports[name] = _estimate(plan, geometry, targets, fast, power)
    except (KeyError, TypeError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError("missing or invalid joint ranking input") from exc
    base = dict(inputDigests=digests, hostAcceptance=None, productAcceptance=None)
    if evaluate is None:
        estimates = optimize(costs, weights=dict.fromkeys(next(iter(costs.values())), 1))
        return dict(estimates, **base, mode="estimate", scope="added-copper", simulation=False, evidence=reports)
    iterative = getattr(evaluate, "iterative", False) is True
    require_limits = getattr(evaluate, "require_limits", False) is True
    rows = evaluate(deepcopy(plans), deepcopy(geometry))
    try:
        rows = deepcopy(rows)
        result = _feedback(rows, digests, iterative=iterative, require_limits=require_limits)
    except (TypeError, OverflowError) as exc:
        raise ValueError("invalid feedback data") from exc
    if iterative:
        target = getattr(evaluate, "priority_net", None)
        if target is not None and (type(target) is not str or target not in fast | power):
            raise ValueError("invalid feedback priority net")
        base["priorityNet"] = target
    return dict(result, **base, mode="feedback", simulation=None, evidence=rows)
