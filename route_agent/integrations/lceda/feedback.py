"""Select a non-dominated routing plan using comparable, lower-is-better measurements."""
import math
from fractions import Fraction


def _number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def optimize(candidates, *, weights, limits=None, intervals=None):
    """Hard budgets first, Pareto dominance next, then weighted normalized regret.

    Each stable key identifies a complete alternative, not one independent
    trace of a pair. All objectives are costs in their own physical units.
    Optional hard-only constraints do not change the preference weights.
    For physical estimates, prove dominance over the supplied cost intervals.
    A missing radius or overlapping intervals cannot establish an improvement.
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
    if intervals is not None:
        for key in feasible:
            for m in weights:
                span = intervals[key][m]
                if span is not None and not (len(span) == 2 and all(_number(v) or
                                             (isinstance(v, Fraction) and v >= 0) for v in span)
                                             and span[0] <= span[1]
                                             and float(span[0]) <= candidates[key][m] <= float(span[1])):
                    raise ValueError("invalid cost interval")

    def dominates(a, b):
        if intervals is None:
            return feasible[a] != feasible[b] and all(x <= y for x, y in zip(feasible[a], feasible[b], strict=True))
        strict = False
        for m in weights:
            x, y = intervals[a][m], intervals[b][m]
            if x is None or y is None or x[1] > y[0]:
                return False
            strict |= x[1] < y[0]
        return strict

    front = [k for k in feasible if not any(dominates(other, k) for other in feasible if other != k)]
    bounds = {m: (min(col), max(col)) for m, col in zip(weights, zip(*feasible.values()), strict=True)}
    scores = {}
    for key in front:
        losses = {m: (candidates[key][m]-lo)/(hi-lo)*weights[m] if hi > lo else 0.
                  for m, (lo, hi) in bounds.items()}
        scores[key] = dict(worst=max(losses.values()), total=math.fsum(losses.values()), normalized=losses)
    winner = min(front, key=lambda k: (scores[k]["worst"], scores[k]["total"], k))
    if intervals is not None and len(front) != 1:
        winner = None
    return dict(winner=winner, frontier=front, scores=scores, bounds=bounds,
                rejected=rejected, weights=weights, limits=limits, costs=candidates)
