"""Pure checks on frozen Connect observations. No solver, file or host access."""
from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal
from fractions import Fraction


def _key(name: str):
    # JSON.stringify enumerates array-index keys first, then sorted UTF-16 keys.
    if re.fullmatch(r"0|[1-9][0-9]{0,9}", name) and int(name) < 2**32 - 1:
        return 0, int(name)
    return 1, name.encode("utf-16-be")


def _canonical(value) -> str:
    """Match Connect canonical JSON, including the exponent cutoffs in ECMAScript."""
    if isinstance(value, dict):
        return "{" + ",".join(_canonical(k) + ":" + _canonical(value[k]) for k in sorted(value, key=_key)) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(map(_canonical, value)) + "]"
    if type(value) is int and abs(value) > 2**53 - 1:
        if float(value) != value:
            raise ValueError("lossy JSON integer")
        value = float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite observation")
        if value == 0:
            return "0"
        if 1e-6 <= abs(value) < 1e21:
            number = format(Decimal(str(value)), "f")
            return number.removesuffix(".0")
        mantissa, exponent = repr(value).split("e")
        return f"{mantissa}e{int(exponent):+d}"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def fingerprint(value) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def fixture(request: dict) -> bool:
    return (request["source"]["kind"] == "coupon" and request["riskClass"] == "R0"
            and request["evidencePolicy"] == "fixture"
            and request["acceptanceProfileId"] == request["toleranceProfile"] == "coupon-v1")


def needs_review(request: dict) -> bool:
    return request["riskClass"] in {"R2", "unclassified"} or request["task"] in {"insulation_geometry", "fault_scenario"}


def scope_digest(request: dict) -> str:
    """Freeze all model inputs except separately verified source, copper and study IDs."""
    return fingerprint({k: v for k, v in request.items() if k not in {"ir", "study", "source", "revision", "sourceSnapshotId"}})


def _interval(criterion: dict, value: float, error: float) -> str:
    # Compare the recorded decimal inputs exactly. Rounding value + error down
    # onto the limit must not turn a straddling interval into a pass.
    center, radius = Fraction(str(value)), Fraction(str(error))
    lower, upper = center - radius, center + radius
    lo = Fraction(str(criterion["minimum"])) if "minimum" in criterion else -math.inf
    hi = Fraction(str(criterion["maximum"])) if "maximum" in criterion else math.inf
    if lower >= lo and upper <= hi:
        return "pass"
    if upper < lo or lower > hi:
        return "violation"
    return "inconclusive"


def assess(request: dict, result: dict) -> dict:
    """Recompute hard checks from schema-validated metrics and the original criteria."""
    if any(result[k] != request[k] for k in ("task", "scenarioId", "domainIds", "ports", "fidelity")):
        raise ValueError("observation scope changed")
    coverage = result["coverage"]
    if (coverage["source"] != request["source"]["kind"] or coverage["scenarioIds"] != [request["scenarioId"]]
            or set(coverage["exclusions"]) - {"hardware", "product_approval"}):
        raise ValueError("incomplete study coverage")
    metrics = result["metrics"]
    identities = {(m["quantity"], m["unit"], m.get("portId"), m.get("spatialSupport")) for m in metrics}
    if len(identities) != len(metrics) or not {m.get("portId") for m in metrics} <= {p["id"] for p in request["ports"]}:
        raise ValueError("duplicate or unbound observation")
    solved = (result["status"] == "succeeded" and result["geometryGate"] == result["physicsGate"] == "passed"
              and result["convergence"]["passed"] is True)
    sample = fixture(request)
    checks = []
    for rule, reported in zip(request["requirements"], result["requirements"], strict=True):
        hits = [m for m in metrics if all(rule[k] == m.get(k) for k in ("quantity", "unit", "portId"))
                and ("spatialSupport" not in rule or rule["spatialSupport"] == m.get("spatialSupport"))]
        ids = [fingerprint(m) for m in hits]
        if (fingerprint(rule) != fingerprint(reported["criterion"]) or reported["id"] != rule["id"]
                or reported["evidenceIds"] != ids):
            raise ValueError("changed criterion or metric identity")
        check = {"id": rule["id"], "criterion": rule, "evidenceIds": ids, "status": "inconclusive"}
        checks.append(check)
        if len(hits) != 1:
            check.update(status="not_evaluated", reason="missing_or_ambiguous_metric")
            continue
        metric = hits[0]
        err = metric["uncertainty"]
        check["metric"] = metric
        if rule["quantity"] == "maxTemperature" and metric.get("spatialSupport") != "field_max":
            check.update(status="not_evaluated", reason="peak_requires_field_max")
        elif not solved:
            check.update(reason="not_converged")
        elif not sample and (err["kind"] != "numerical_bound" or "absolute" not in err):
            check.update(reason="no_verified_bound")
        elif not {"minimum", "maximum"}.intersection(rule):
            check.update(status="not_evaluated", reason="report_only")
        elif "absolute" not in err and not (
                request["fidelity"] == "L1" and result.get("backendIdentity", {}).get("id") == "analytic"
                and err["kind"] == "model_estimate"):
            check.update(reason="missing_uncertainty_magnitude")
        else:
            value, delta = metric["value"], err.get("absolute", 0)
            status = _interval(rule, value, delta)
            bounds = [value - delta, value + delta]
            if bounds != reported.get("bounds"):
                raise ValueError("changed observation interval")
            if status != reported["status"]:
                if "inconclusive" not in (status, reported["status"]):
                    raise ValueError("inconsistent interval verdict")
                check.update(reason="interval_disagreement")
            else:
                check.update(status=status, bounds=bounds, reason="fixture_comparison" if sample else "verified_interval")

    hard = [c for c in checks if c["criterion"]["kind"] == "hard"]
    review = needs_review(request)
    if any(c["status"] == "violation" for c in hard):
        decision, event = "FAIL", "replanRequired"
    elif review:
        decision, event = "HOLD", "request_review"
    elif not solved:
        decision, event = "HOLD", "refine_mesh"
    elif not hard or any(c["status"] == "not_evaluated" for c in hard):
        decision, event = "HOLD", "needs_inputs"
    elif any(c["status"] != "pass" for c in hard):
        decision, event = "HOLD", "escalate_model"
    elif result["decision"] != "PASS" or not sample:
        decision, event = "HOLD", "request_review"
    else:
        decision, event = "PASS", "done"
    return dict(decision=decision, event=event, requirements=checks, reviewRequired=review or event == "request_review",
                scope="fixture" if sample else "bounded")


def _independent_reopen(saved: dict, reopened: dict, pcb: str) -> bool:
    """Match the intent fields checked by Connect project_route.check_sessions."""
    binding = saved.get("binding")
    if not isinstance(binding, dict):
        return False
    project, sha = binding.get("project"), saved.get("sha256")
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in (project, sha)):
        return False
    expected = {"project": project, "pcb": pcb, "tab": pcb + "@" + project}
    for intent in (saved, reopened):
        if (intent.get("binding") != expected or intent.get("sha256") != sha
                or not isinstance(intent.get("session"), str) or not intent["session"].strip()
                or type(intent.get("renderer")) is not int or intent["renderer"] <= 0):
            return False
    return saved["session"] != reopened["session"] and saved["renderer"] != reopened["renderer"]


def reconcile_readback(record: dict, readback: dict, *, decision_digest: str) -> dict:
    """Check consistency only. Connect must independently verify the project directory and host receipts."""
    data = {k: v for k, v in record.items() if k != "decisionDigest"}
    if (type(record.get("schemaVersion")) is not int or record["schemaVersion"] != 1
            or record.get("decisionDigest") != decision_digest
            or fingerprint(data) != decision_digest or record.get("decision") != "PASS" or not record.get("winner")):
        raise ValueError("unbound or unresolved decision")
    selected = record["candidates"][record["winner"]]
    reasons = []
    if (type(readback.get("schemaVersion")) is not int or readback["schemaVersion"] != 1
            or readback.get("decisionDigest") != decision_digest or readback.get("candidateDigest") != selected["candidateDigest"]):
        reasons.append("decision_mismatch")
    expected = next(iter(selected["studies"].values()))["request"]
    saved = readback["saved"] if isinstance(readback.get("saved"), dict) else {}
    reopened = readback["reopened"] if isinstance(readback.get("reopened"), dict) else {}
    if not _independent_reopen(saved, reopened, expected["pcbUuid"]):
        reasons.append("independent_reopen_unverified")
    for key in ("projectUuid", "pcbUuid"):
        if reopened.get(key) != expected[key]:
            reasons.append(key + "_mismatch")
    for key in ("sourceSnapshotId", "revision"):
        if not isinstance(reopened.get(key), str) or not reopened[key].strip() or reopened[key] == expected[key]:
            reasons.append("stale_" + key)
    if any(type(reopened.get(k)) is not int or reopened[k] != 0 for k in ("drcAdded", "ratsnestAdded", "connectivityLost")):
        reasons.append("drc_or_connectivity_unverified")
    if reopened.get("protectedCopperUnchanged") is not True or fingerprint(reopened.get("ir")) != fingerprint(expected["ir"]):
        reasons.append("copper_or_stack_changed")
    models = readback.get("models", {})
    if (readback.get("knowledgeRelease") != record["knowledgeRelease"] or not isinstance(models, dict)
            or models.keys() != selected["models"].keys()):
        reasons.append("model_or_policy_changed")
    else:
        for name, identity in selected["models"].items():
            actual = models[name]
            req = actual.get("request") if isinstance(actual, dict) else None
            source = req.get("source") if isinstance(req, dict) else None
            if (not isinstance(source, dict) or scope_digest(req) != identity["scopeDigest"] or "study" in req
                    or source.get("kind") != expected["source"]["kind"]
                    or (source.get("kind") == "coupon" and source != expected["source"])
                    or (source.get("kind") == "epcb2" and (set(source) != {"kind", "project", "sha256"}
                        or not isinstance(source["project"], str) or not source["project"].strip()
                        or source["sha256"] != saved.get("sha256")))
                    or fingerprint(req.get("ir")) != fingerprint(reopened.get("ir"))
                    or any(req.get(k) != reopened.get(k) for k in ("revision", "sourceSnapshotId"))
                    or any(actual.get(k) != identity[k] for k in ("modelDigest", "backendIdentity"))):
                reasons.append("model_changed:" + name)
    return {"schemaVersion": 1, "decisionDigest": decision_digest, "readbackDigest": fingerprint(readback),
            "decision": "HOLD" if reasons else "PASS", "inheritEvidence": not reasons,
            "replanRequired": bool(reasons), "reasons": reasons, "hostAcceptance": None, "productAcceptance": None}
