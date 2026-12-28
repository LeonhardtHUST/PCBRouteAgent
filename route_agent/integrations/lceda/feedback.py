"""Select a non-dominated routing plan using comparable, lower-is-better measurements."""
import math


def _number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def optimize(candidates, *, weights, limits=None):
    """Hard budgets first, Pareto dominance next, then weighted normalized regret.

    Each stable key identifies a complete alternative, not one independent
    trace of a pair. All objectives are costs in their own physical units.
    Optional hard-only constraints do not change the preference weights.
    """
    limits = limits or {}
    if (not candidates or not weights or not all(isinstance(k, str) and k for k in candidates)
            or any(not _number(w) or not w for w in weights.values())
            or any(not _number(limit) for limit in limits.values())):
        raise ValueError("invalid candidates, weights or limits")
    metrics = weights.keys() | limits.keys()
    feasible, rejected = {}, {}
    for key, values in sorted(candidates.items()):
        if not metrics <= values.keys() or not all(_number(values[m]) for m in metrics):
            raise ValueError(f"missing or invalid cost in {key}")
        violated = sorted(m for m, threshold in limits.items() if values[m] > threshold)
        if violated:
            rejected[key] = violated
        else:
            feasible[key] = tuple(values[m] for m in weights)
    if not feasible:
        raise ValueError("no feasible plan within hard limits")
    front = [k for k, v in feasible.items() if not any(
        u != v and all(x <= y for x, y in zip(u, v, strict=True)) for u in feasible.values())]
    bounds = {m: (min(col), max(col)) for m, col in zip(weights, zip(*feasible.values()), strict=True)}
    scores = {}
    for key in front:
        losses = {m: (candidates[key][m]-lo)/(hi-lo)*weights[m] if hi > lo else 0.
                  for m, (lo, hi) in bounds.items()}
        scores[key] = dict(worst=max(losses.values()), total=math.fsum(losses.values()), normalized=losses)
    winner = min(front, key=lambda k: (scores[k]["worst"], scores[k]["total"], k))
    return dict(winner=winner, frontier=front, scores=scores, bounds=bounds,
                rejected=rejected, weights=weights, limits=limits, costs=candidates)
