"""Tally recorded model usage of PCBRouteAgent runs (no network).

Walks RUNS_DIR for ``bench_report.json`` files, de-duplicates identical reports, and sums the
Global provider's recorded calls and tokens per run directory. Historical rates (when known) are estimates in
$ per 1M tokens and are easy to edit below.

Usage: python scripts/api_spend.py RUNS_DIR
"""
import collections
import glob
import hashlib
import json
import os
import sys

# model family -> [(max prompt tokens of the tier or None, $ per 1M input, $ per 1M output)]
PRICES = {
    "haiku": [(100_000, 0.10, 0.50), (None, 0.50, 2.50)],
    "sonnet": [(None, 2.0, 10.0)],
    "opus": [(None, 4.0, 20.0)],
}


def family(model: str) -> str:
    m = (model or "").lower()
    return next((f for f in PRICES if f in m), "other")


def price(model: str, tokens_in: int, tokens_out: int) -> float | None:
    for limit, p_in, p_out in PRICES.get(family(model), []):
        if limit is None or tokens_in <= limit:
            return tokens_in / 1e6 * p_in + tokens_out / 1e6 * p_out
    return None


def cost_text(known: float, unknown: int) -> str:
    if not unknown:
        return f"${known:.2f}"
    suffix = f"; priced subtotal ${known:.2f}" if known else ""
    return f"unknown ({unknown} unpriced calls{suffix})"


def main(root: str) -> None:
    seen = set()
    runs = collections.defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "cost": 0.0, "unpriced": 0, "models": set()})
    for path in glob.glob(os.path.join(root, "**", "bench_report.json"), recursive=True):
        with open(path, "rb") as report:
            raw = report.read()
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        try:
            usage = json.loads(raw)["execution"].get("global_usage") or []
        except (ValueError, KeyError):
            continue
        run = os.path.relpath(path, root).split(os.sep)[0]
        for u in usage:
            t_in, t_out = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
            model = u.get("model") or u.get("provider") or "?"
            r = runs[run]
            r["calls"] += 1
            r["in"] += t_in
            r["out"] += t_out
            estimate = price(model, t_in, t_out)
            if estimate is None:
                r["unpriced"] += 1
            else:
                r["cost"] += estimate
            r["models"].add(model)
    total = 0.0
    unpriced = 0
    for run, r in sorted(runs.items(), key=lambda kv: -kv[1]["cost"]):
        total += r["cost"]
        unpriced += r["unpriced"]
        print(f"{run:40} {','.join(sorted(r['models'])):22} calls {r['calls']:4}  in {r['in'] / 1e6:7.2f}M  "
              f"out {r['out'] / 1e6:6.3f}M  {cost_text(r['cost'], r['unpriced'])}")
    print(f"total {cost_text(total, unpriced)}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
