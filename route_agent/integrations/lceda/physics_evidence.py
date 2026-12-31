"""Read-only comparison of independently scoped BOARD model observations.

This is not a simulator, a certificate checker or physical safety sign-off.
A caller must pin a policy whose study applicability and error bounds were
independently reviewed. No observation can create or relax that policy.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from .feedback import optimize
from .request import task_file

BASE_FILES = {"sourceSha256": "source/board.bin", "snapshotSha256": "source/snapshot.json",
              "rulesSha256": "source/rules.json", "stackupSha256": "source/stackup.json",
              "electricalIntentSha256": "source/electrical-intent.json", "fabricationSha256": "source/fabrication.json"}
# All objectives mean *smaller is better*. Do not rank impedance itself, or
# return-loss dB of the opposite sign, as a minimization objective.
METRICS = {
    "impedanceErrorOhm": ("SI", "ohm", "frequency"),
    "insertionLossDb": ("SI", "dB", "frequency"),
    "crosstalkMagnitude": ("SI", "1", "frequency"),
    "skewS": ("SI", "s", "time"),
    "pdnImpedanceOhm": ("PI", "ohm", "frequency"),
    "rippleVpp": ("PI", "V", "time"),
    "voltageDropV": ("DC", "V", "dc"),
    "currentDensityApm2": ("DC", "A/m^2", "dc"),
    "peakTemperatureK": ("THERMAL", "K", "thermal"),
}
# Actual quantities and budgets here are model quantities. Clearance,
# creepage, insulation withstand and protection certification require other
# evidence; a power coupon or model alone cannot establish those.
_COMPONENTS = ("numericalAbs", "inputAbs", "modelAbs")
_MAX_JSON = 16 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def exact(obj, keys):
    require(type(obj) is dict and set(obj) == set(keys), "missing or extra evidence fields")


def sha(value):
    require(type(value) is str and bool(HEX.fullmatch(value)), "invalid SHA-256")
    return value


def valid_key(value):
    require(type(value) is str and bool(KEY.fullmatch(value)) and not value.endswith("."), "invalid key")
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical(obj):
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def number(x):
    # Fractions allow exact upper/lower decisions on decimal inputs instead
    # of a floating-point sum accidentally rounding a limit crossing down.
    require(type(x) in (int, float, Decimal), "invalid nonnegative finite quantity")
    if type(x) is int:
        dec=Decimal(x)
    else:
        dec=Decimal(str(x))
    require(dec.is_finite() and 0 <= dec <= Decimal("1e100") and abs(dec.adjusted()) <= 300 and len(dec.as_tuple().digits) <= 80, "invalid nonnegative finite quantity")
    return Fraction(dec)


def upward(x):
    y = float(x)
    if Fraction.from_float(y) < x:
        y = math.nextafter(y, math.inf)
    require(math.isfinite(y), "overflow")
    return y


def downward(x):
    y = float(x)
    return math.nextafter(y, -math.inf) if Fraction.from_float(y) > x else y


def _range(value, *, positive=False):
    require(type(value) is list and len(value) == 2, "missing interval")
    a,b = map(number, value)
    require(a < b and (not positive or a > 0), "invalid interval")


def _condition(c, kind):
    # Readable, typed comparison conditions alongside exact digest binding.
    extra = {"frequency": "bandHz", "time": "windowS", "dc": "loadStateSha256", "thermal": "thermalBoundarySha256"}
    exact(c, ("kind", "targetIds", "loadSha256", "boundarySha256", "portMapSha256", extra[kind]))
    require(c["kind"] == kind, "wrong study domain")
    targets = c["targetIds"]
    require(type(targets) is list and targets and all(type(t) is str and t and t == t.strip() and t.isprintable() for t in targets)
            and len(set(targets)) == len(targets), "missing/ambiguous target identity")
    for key in ("loadSha256", "boundarySha256", "portMapSha256"):
        sha(c[key])
    k = extra[kind]
    if kind in ("frequency","time"):
        _range(c[k], positive=kind=="frequency")
    else:
        sha(c[k])


def policy_info(p):
    exact(p, ("schema", "baseline", "metrics", "candidates"))
    require(p["schema"] == "PhysicsRankPolicy@1", "unsupported policy schema")
    exact(p["baseline"], BASE_FILES)
    for val in p["baseline"].values():
        sha(val)
    metrics = p["metrics"]
    require(type(metrics) is dict and metrics, "empty metric policy")
    weights, limits = {}, {}
    for name,m in metrics.items():
        require(name in METRICS, "unrecognised metric")
        exact(m, ("domain","unit","condition","weight","maximum"))
        domain,unit,kind = METRICS[name]
        require((m["domain"],m["unit"]) == (domain,unit), "metric domain or unit differs")
        _condition(m["condition"],kind)
        if m["weight"] is not None:
            require(number(m["weight"]) > 0, "invalid preference weight")
            weights[name]=upward(number(m["weight"]))
        if m["maximum"] is not None:
            limits[name]=number(m["maximum"])
        require(name in weights or name in limits, "unused metric")
    require(weights, "no declared preference")
    require(type(p["candidates"]) is dict and p["candidates"], "no candidates")
    seen = set()
    models = set()
    for label,row in p["candidates"].items():
        valid_key(label)
        exact(row, ("candidateSha256","studySha256","modelSha256","observationSha256","receiptSha256"))
        for value in row.values():
            sha(value)
        require(row["candidateSha256"] not in seen, "duplicate alternative board")
        seen.add(row["candidateSha256"])
        models.add(row["modelSha256"])
    require(len(models)==1,"alternatives use incomparable model implementations or assumptions")
    # Common condition + units digest for comparisons. Candidate-specific
    # study and exact geometry IDs are independent bindings.
    conditions = {name:{k:m[k] for k in ("domain","unit","condition")} for name,m in metrics.items()}
    for row in conditions.values():
        c=dict(row["condition"])
        for key in ("bandHz","windowS"):
            if key in c:
                # Hash exact numeric rational values independent of spelling.
                c[key]=[[str(number(v).numerator),str(number(v).denominator)] for v in c[key]]
        row["condition"]=c
    return weights, limits, digest(canonical(conditions))


def _load(root, rel, binary=False):
    path = task_file(root, rel, Path(rel).suffix)
    if binary:
        require(path.stat().st_size > 0, "empty immutable input")
        return file_digest(path), None
    with path.open("rb") as stream:
        raw=stream.read(_MAX_JSON+1)
    require(0 < len(raw) <= _MAX_JSON, "evidence exceeds JSON size limit")
    def unique(pairs):
        obj=dict(pairs)
        require(len(obj)==len(pairs),"duplicate JSON field")
        return obj
    def nonfinite(_):
        raise ValueError("non-finite JSON constant")
    return digest(raw), json.loads(raw.decode("utf-8"),parse_float=Decimal,object_pairs_hook=unique,parse_constant=nonfinite)


def _candidate(root, label, expected, baseline, metrics, scope):
    prefix=f"alternatives/{label}/"
    candidate_sha,_ = _load(root,prefix+"board.bin",True)
    study_sha,study = _load(root,prefix+"study.json")
    ob_sha,ob = _load(root,prefix+"observation.json")
    rc_sha,receipt = _load(root,prefix+"receipt.json")
    require((candidate_sha,study_sha,ob_sha,rc_sha) == tuple(expected[k] for k in
            ("candidateSha256","studySha256","observationSha256","receiptSha256")), "stale or changed candidate evidence")
    identity = {"baseline":baseline,"candidateSha256":candidate_sha,"studySha256":study_sha,
                "modelSha256":expected["modelSha256"],"conditionSha256":scope}
    exact(study, ("schema","scope","binding","parameters","unknowns"))
    require(study["schema"]=="BoardPhysicsStudy@1" and study["scope"]=="bounded-board-model"
            and study["binding"]=={k:v for k,v in identity.items() if k!="studySha256"}
            and type(study["parameters"]) is dict and study["parameters"]
            and study["unknowns"]==[], "study does not describe the frozen applicable board model")
    exact(ob, ("schema","identity","scope","metrics","unknowns"))
    require(ob["schema"] == "BoardPhysicsObservation@1" and ob["scope"] == "bounded-board-model"
            and ob["identity"] == identity and ob["unknowns"] == [], "not a bound board-model observation or stale/nonapplicable identity")
    # The separate trusted receipt is intentionally different from a solver's
    # self-reported status, from the coupon replay, and from a Lean grid proof.
    exact(receipt, ("schema","identity","observationSha256","scope","review","bounds"))
    require(receipt["schema"] == "PhysicsBoundReceipt@1" and receipt["scope"] == "bounded-board-model"
            and receipt["review"] == "independent-applicability-and-error-bounds" and receipt["identity"] == identity
            and receipt["observationSha256"] == ob_sha, "missing independent applicable bound receipt")
    exact(ob["metrics"],metrics)
    exact(receipt["bounds"],metrics)
    costs={}
    intervals={}
    for name,m in metrics.items():
        sample=ob["metrics"][name]
        bound=receipt["bounds"][name]
        exact(sample,("value","unit"))
        exact(bound,("unit",*_COMPONENTS))
        require(sample["unit"] == bound["unit"] == m["unit"], "unit mismatch")
        centre=number(sample["value"])
        error=sum((number(bound[k]) for k in _COMPONENTS), Fraction(0))
        lo,hi=max(Fraction(0),centre-error),centre+error
        costs[name]=upward(hi)
        intervals[name]=(lo,hi)
    # Recheck all files read at entry before returning anything derived.
    for kind,filename in (("candidateSha256","board.bin"),("studySha256","study.json"),("observationSha256","observation.json"),("receiptSha256","receipt.json")):
        require(file_digest(task_file(root,prefix+filename,Path(filename).suffix)) == expected[kind], "candidate evidence changed during ingestion")
    return costs, intervals


def rank(root: Path, expected_policy_sha256: str):
    """The explicit expected hash comes from the controller/reviewer, not the observation.

    Callers own a private immutable rank directory, no links or aliases. This
    function checks ordinary digests and typed consistency, not the truth or
    signature/authenticity of a researcher's bound receipt.
    """
    root=root.resolve(strict=True)
    sha(expected_policy_sha256)
    policy_sha,p = _load(root,"policy.json")
    require(policy_sha == expected_policy_sha256, "policy digest mismatch")
    weights,limits,scope=policy_info(p)
    def check_baseline():
        actual={k:_load(root,path,True)[0] for k,path in BASE_FILES.items()}
        require(actual==p["baseline"], "stale frozen baseline")
    check_baseline()
    costs, all_intervals, verdicts = {},{},{}
    for label,expected in sorted(p["candidates"].items()):
        cost,intervals=_candidate(root,label,expected,p["baseline"],p["metrics"],scope)
        all_intervals[label]=intervals
        violated=[m for m,b in limits.items() if intervals[m][0]>b]
        uncertain=[m for m,b in limits.items() if intervals[m][0]<=b<intervals[m][1]]
        verdicts[label]={"modelBudget":"violated" if violated else ("unresolved" if uncertain else "within-bounds"),
                         "violated":sorted(violated),"unresolved":sorted(uncertain)}
        if not violated and not uncertain:
            costs[label]=cost
    check_baseline()
    require(file_digest(task_file(root,"policy.json",".json"))==expected_policy_sha256,"changed rank policy")
    # Check the complete alternative set again just before ranking (not just
    # the last alternative). Callers must still obtain a new receipt after
    # committing/reopening a board.
    for label,expected in p["candidates"].items():
        for k,name in (("candidateSha256","board.bin"),("studySha256","study.json"),("observationSha256","observation.json"),("receiptSha256","receipt.json")):
            require(file_digest(task_file(root,f"alternatives/{label}/{name}",Path(name).suffix))==expected[k],"stale evidence after ranking inputs")
    result={"schema":"PhysicsRankResult@1","policySha256":policy_sha,"conditionSha256":scope,
            "baseline":p["baseline"],"scope":"bounded-board-model","productionDecision":"HOLD",
            "modelBudgets":verdicts,"comparisonResolvedAmongFeasible":False,"comparisonResolved":False,
            "intervals":{label:{m:[downward(a),upward(b)] for m,(a,b) in values.items()}
                                                  for label,values in all_intervals.items()}}
    if not costs:
        return result|{"selectionStatus":"HOLD","preferredCandidate":None,"reason":"no candidate satisfies every upper-bound model budget"}
    decision=optimize(costs,weights=weights)
    preferred=decision["winner"]
    # Conservative upper bound is a ranking preference; robust superiority
    # requires every objective interval of the chosen design to dominate.
    selected=all_intervals[preferred]
    robust=[]
    for other in costs.keys()-{preferred}:
        alt=all_intervals[other]
        if all(selected[m][1] <= alt[m][0] for m in weights) and any(selected[m][1]<alt[m][0] for m in weights):
            robust.append(other)
    comparison_feasible = len(costs)>1 and len(robust)==len(costs)-1
    # A candidate definitely violating any hard budget cannot win; its
    # other unresolved budgets are immaterial to its eligibility. But a
    # candidate whose *eligibility* is unresolved may still be superior.
    all_eligibility_resolved = all(v["modelBudget"]!="unresolved" for v in verdicts.values())
    return result|{"selectionStatus":"model-preference-only","preferredCandidate":preferred,
                   "independentlyBoundDominance":sorted(robust),
                   "comparisonResolvedAmongFeasible":comparison_feasible,
                   "comparisonResolved":comparison_feasible and all_eligibility_resolved,
                   "pessimisticRanking":decision}
