"""Choose a board revision from verified static field, PEEC and copper-sheet results."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from route_agent.integrations.lceda.feedback import optimize

from .lceda_coupled_field import signature
from .lceda_coupon_sim import digest, require


def _costs(pair, via):
    si = via["si"]
    require(si["algebraAgreement"] is True and si["refinementAgreement"] is True,
            "unverified return solve")
    pdn = via["pdn"]
    require(pdn and len({r["pour"] for r in pdn}) == len(pdn), "missing or duplicate supply result")
    samples = [r["deltaMicroOhm"][axis] for r in pdn for axis in ("x", "y")]
    require(all(type(v) in (int, float) and math.isfinite(v) and v >= 0
                for v in [*samples, *si["scd21Abs"], via["distanceMm"], via["mateDistanceMm"]]),
            "invalid electrical sample")
    worst = max(samples)
    require(worst == via["pdnWorstDeltaMicroOhm"], "inconsistent supply cost")
    # Taking the less favourable discretization is a heuristic, not an error bound.
    imbalance, loading = [], []
    for level in ("coarse", "fine"):
        case = pair[level]
        a, b = case["before"], case["after"]
        require(a["meshSha256"] and a["meshSha256"] == b["meshSha256"]
                and all(type(x) in (int, float) and math.isfinite(x)
                        for row in (a, b) for x in (row["Cdd_fF"], row["Cdc_fF"]))
                and a["Cdd_fF"] > 0 and b["Cdd_fF"] > 0,
                "unmatched field mesh")
        imbalance.append(abs(b["Cdc_fF"]) / b["Cdd_fF"])
        loading.append(abs(b["Cdd_fF"] - a["Cdd_fF"]))
    return dict(imbalance=max(imbalance), deltaCddFf=max(loading),
                conversion=max(si["scd21Abs"]), resistanceMicroOhm=worst,
                distanceMm=max(via["distanceMm"], via["mateDistanceMm"]), skewMm=pair["skewMm"])


def _comparable(base, via, hz):
    si = via["si"]
    require(all(si[k] == base["si"][k] for k in ("pair", "paths", "marginMm", "dk"))
            and len(via["pdn"]) == len(base["pdn"])
            and all(a[k] == b[k] for a, b in zip(via["pdn"], base["pdn"], strict=True)
                    for k in ("pour", "net", "layer", "thicknessUm"))
            and len(si["scd21Abs"]) == len(hz), "incomparable ports or supply planes")


def choose(fields, vias, max_skew_mm, max_mm, *, weights=None, limits=None):
    source = fields["source"]
    require(all(source[k] == vias["source"][k] for k in ("board", "snapshot", "pcb", "copper"))
            and fields["reopened"] is None and vias["applied"] is False
            and fields["productAcceptance"] is None and vias["productAcceptance"] is None, "different baselines")
    x, y, u, v = fields["windowMil"]
    a, b, c, d = vias["windowMil"]
    require(x < u and y < v and a < c and b < d and (u < a or c < x or v < b or d < y),
            "invalid or overlapping optimization windows")
    hz = vias["frequenciesHz"]
    require(hz and all(math.isfinite(f) and f > 0 for f in hz) and hz == sorted(set(hz)), "bad frequency grid")
    proposals = {}
    costs = {}
    base = vias["baseline"]
    require(not set(base["si"]["pair"]).intersection(fields["nets"]), "dependent optimization windows")
    for via in vias["candidates"]:
        _comparable(base, via, hz)
        for pair in fields["candidates"]:
            key = pair["pairSha256"] + "/" + via["reviewSha256"]
            require(key not in costs, "duplicate proposal")
            costs[key] = _costs(pair, via)
            proposals[key] = dict(pairSha256=pair["pairSha256"], reviewSha256=via["reviewSha256"])
    preference = dict(imbalance=1., deltaCddFf=1., conversion=1., resistanceMicroOhm=1.)
    require(not weights or weights.keys() <= preference.keys(), "unknown objective")
    preference.update(weights or {})
    budgets = dict(limits or {})
    require(not {"skewMm", "distanceMm"}.intersection(budgets), "duplicate hard limits")
    budgets.update(skewMm=max_skew_mm, distanceMm=max_mm)
    result = optimize(costs, weights=preference, limits=budgets)
    return dict(source=source, gapMil=fields["gapMil"], selected=proposals[result["winner"]],
                optimization=result, productAcceptance=None)


def bind(fields, vias, proposals, reviews, *, max_skew_mm, max_mm, weights=None, limits=None):
    """Return only the frozen winner. The via must be rechecked after the pair has been saved."""
    report = choose(fields, vias, max_skew_mm, max_mm, weights=weights, limits=limits)
    report["inputs"] = dict(fields=signature(fields), vias=signature(vias))
    for f in fields["candidates"]:
        q = proposals[f["pairSha256"]]
        require(signature(q) == f["pairSha256"] and q.keys() == {"pcb", "board", "snapshot", "changes", "plan"}
                and all(q[k] == fields["source"][k] for k in ("board", "snapshot", "pcb")), "changed proposal")
    for v in vias["candidates"]:
        raw = reviews[v["reviewSha256"]]
        spec = json.loads(raw)
        src = fields["source"]
        p = spec["candidate"]
        require(hashlib.sha256(raw).hexdigest() == v["reviewSha256"] and
                (spec["savedSha256"], spec["reopenedSha256"], spec["pcb"]) ==
                (src["board"], src["snapshot"], src["pcb"]) and
                [spec["net"], spec["mate"]["net"]] == v["si"]["pair"] and
                sorted(spec["affectedPours"]) == sorted(row["pour"] for row in v["pdn"]) and
                (v["xMil"], v["yMil"], v["distanceMm"], v["mateDistanceMm"]) ==
                (p["xMil"], p["yMil"], p["distanceMm"], spec["mate"]["distanceMm"]), "changed via review")
    raw = json.dumps(report, sort_keys=True, allow_nan=False, indent=2).encode()
    key = report["selected"]
    request = dict(proposals[key["pairSha256"]], selectionSha256=hashlib.sha256(raw).hexdigest())
    return raw, json.dumps(request, sort_keys=True, allow_nan=False).encode(), reviews[key["reviewSha256"]]


def assess(decision, fields, vias, measured, verified):
    """Feed independently reopened geometry back into the winning candidate's budgets."""
    selection, request, _ = decision
    result = json.loads(selection)
    best = result["selected"]
    proposed, = [v for v in vias["candidates"] if v["reviewSha256"] == best["reviewSha256"]]
    pair, = measured["candidates"]
    final = measured["reopened"]
    via = verified["actualReview"]
    require(verified["pdnComplete"] is True, "incomplete electrodes require replanning")
    require(measured["productAcceptance"] is verified["productAcceptance"] is None
            and pair["pairSha256"] == signature(json.loads(request))
            and all(measured[k] == fields[k] for k in ("source", "windowMil", "nets", "gapMil"))
            and all(final[k] == verified["after"][k] for k in ("board", "snapshot", "pcb", "copper"))
            and final["repour"] == verified["binding"]
            and (via["status"], via["savedSha256"], via["reopenedSha256"]) ==
            ("reuse", final["board"], final["snapshot"])
            and via["nearestVia"] == via["mate"]["nearestVia"] == final["repour"]["viaId"]
            and all(abs(proposed[k]-via["candidate"][k]) < 1e-8 for k in ("xMil", "yMil"))
            and all(verified[k] == vias[k] for k in ("windowMil", "frequenciesHz", "wallUmAssumed", "rhoOhmMAssumed")),
            "unbound readback")
    _comparable(proposed, verified, vias["frequenciesHz"])
    worst = max(max(r["deltaMicroOhm"].values()) for r in verified["pdn"])
    actual = _costs(pair, dict(verified, pdnWorstDeltaMicroOhm=worst, distanceMm=via["candidate"]["distanceMm"],
                               mateDistanceMm=via["mate"]["distanceMm"]))
    opt = result["optimization"]
    predicted = opt["costs"][opt["winner"]]
    violated = sorted(k for k, v in opt["limits"].items() if actual[k] > v)
    return dict(selectionSha256=hashlib.sha256(selection).hexdigest(), board=final["board"], snapshot=final["snapshot"],
                predicted=predicted, actual=actual, error={k: actual[k]-v for k, v in predicted.items()},
                violated=violated, replanRequired=bool(violated), productAcceptance=None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("fields", "vias", "out"):
        p.add_argument("--"+name, required=True, type=Path)
    for name in ("max-skew-mm", "max-mm"):
        p.add_argument("--"+name, required=True, type=float)
    p.add_argument("--weights", type=json.loads)
    p.add_argument("--limits", type=json.loads)
    p.add_argument("--pairs", type=Path, nargs="+", required=True)
    p.add_argument("--readback", nargs=2, type=Path, metavar=("FINAL_FIELDS", "VERIFIED_VIA"))
    args = p.parse_args()
    fields, vias = [json.loads(path.read_bytes()) for path in (args.fields, args.vias)]
    proposals = {signature(q): q for q in (json.loads(f.read_bytes()) for f in args.pairs)}
    reviews = {}
    for row in vias["candidates"]:
        path = args.vias.parent/(str(int(row["id"]))+".json")
        reviews[digest(path)] = path.read_bytes()
    decision = bind(fields, vias, proposals, reviews, max_skew_mm=args.max_skew_mm, max_mm=args.max_mm,
                    weights=args.weights, limits=args.limits)
    if args.readback:
        check = assess(decision, fields, vias, *(json.loads(f.read_bytes()) for f in args.readback))
        with args.out.open("x") as stream:
            json.dump(check, stream, indent=2, allow_nan=False)
        require(not check["replanRequired"], "readback exceeds planning limits")
    else:
        args.out.mkdir(mode=0o700, exist_ok=False)
        for name, raw in zip(("selection", "request", "review"), decision, strict=True):
            (args.out/(name+".json")).write_bytes(raw)
            print(name, hashlib.sha256(raw).hexdigest())
