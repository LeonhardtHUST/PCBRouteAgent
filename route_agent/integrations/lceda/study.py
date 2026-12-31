"""Frozen physics studies over a caller-supplied Connect port, independent of route v1."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

from jsonschema import Draft202012Validator

from route_agent.exec.gateway import ToolGateway
from route_agent.loop.budget import Budget
from route_agent.loop.router import route_study

from . import knowledge
from .evidence_gate import assess, fingerprint, needs_review, scope_digest
from .feedback import optimize
from .request import parse_object

Invoke = Callable[[str, dict], dict]
CONNECT_ROOT = Path(__file__).resolve().parents[4] / "lceda-connect"
CONTRACTS = CONNECT_ROOT / "integrations/pcbphysics/contracts"
SCHEMAS = {
    "request": "81459225ca4c7396db007b600270aa2dc7be1ee005cc9142eeb7b9349321571e",
    "artifacts": "232c26b4205742e377fd562f9db388704737b61a131ae4de12739644e6095b5b",
    "observation": "8ef4ec61ba093eb558e1bb256c2a85e753404fdce3f4c4028bafe6e19f49f5a1",
}
_BOARD = ("source", "projectUuid", "pcbUuid", "revision", "sourceSnapshotId", "ir", "process", "exchange", "drills")
_DIGEST = re.compile("[0-9a-f]{64}")
_ID = re.compile("[0-9a-f]{32}")


def _schemas(root: Path | None) -> dict:
    validators = {}
    for key, digest in SCHEMAS.items():
        schema = parse_object(((root or CONTRACTS) / f"{key}-v1.json").read_bytes())
        if fingerprint(schema) != digest:
            raise ValueError(f"unsupported {key} schema")
        validators[key] = schema if key == "artifacts" else Draft202012Validator(schema)
    return validators


def _validate(validator: Draft202012Validator, data: dict) -> None:
    error = next(validator.iter_errors(data), None)
    if error:
        raise ValueError(f"invalid v1 data at {error.json_path} ({error.validator})")
    fingerprint(data)  # Reject nonfinite numbers and lossy encodings before handoff.


def _validate_request(validator: Draft202012Validator, data: dict) -> None:
    _validate(validator, data)
    if "study" in data:
        raise ValueError("only the planner may issue study identities")
    ports = {p["id"] for p in data["ports"]}
    tracks = {t["id"]: t["net"] for t in data["ir"]["tracks"]}
    references = {(p["layer"], p["net"]) for p in data["ir"]["planes"]}
    if (len(tracks) != len(data["ir"]["tracks"]) or len({(p["trackId"], p["end"]) for p in data["ports"]}) != len(ports)
            or any(tracks.get(p["trackId"]) != p["net"] or p["referenceNet"] == p["net"]
                   or (p["referenceLayer"], p["referenceNet"]) not in references for p in data["ports"])):
        raise ValueError("unbound port or reference plane")
    if data["source"]["kind"] != "coupon" and (data["riskClass"] == "R0" or data["evidencePolicy"] == "fixture"):
        raise ValueError("fixture policy requires a coupon")
    rules = data["requirements"]
    if (len(ports) != len(data["ports"]) or len({rule["id"] for rule in rules}) != len(rules)
            or len(set(data["domainIds"])) != len(data["domainIds"])):
        raise ValueError("ambiguous port, domain or requirement identity")
    for rule in rules:
        limits = rule.keys() & {"minimum", "maximum"}
        if (rule["portId"] not in ports or (rule["kind"] == "hard" and not limits)
                or (rule["kind"] == "preference" and len(limits) != 1)
                or (len(limits) == 2 and rule["maximum"] < rule["minimum"])):
            raise ValueError("missing or ambiguous criterion")


def _knowledge_domains(request: dict) -> list[str]:
    task = request["task"]
    if task in ("insulation_geometry", "fault_scenario"):
        return ["insulation"]
    if task in ("si", "capacitance", "inductance"):
        return ["si"]
    if task == "thermal":
        return ["thermal"]
    return ["power", "thermal"] if task == "electrothermal" else ["power"]


_SI = {"impedance": "ohm", "delay": "s", "phaseDelay": "s", "differentialPhaseDelay": "s",
       "s11Magnitude": "1", "s21Magnitude": "1", "sdd11Magnitude": "1", "sdd21Magnitude": "1", "scd21Magnitude": "1"}
_DC = {"voltageDrop": "V", "resistance": "ohm", "loss": "W"}
_POWER = {"dc_ir": _DC, "electrothermal": _DC,
          "power_ripple": {"rippleVpp": "V", "rippleRms": "V", "rawVpp": "V", "fundamentalPeak": "V"},
          "load_step": {"undershoot": "V", "overshoot": "V", "finalVoltage": "V", "recoveryTime": "s"}}


def _hard_domains(request: dict) -> set[str]:
    """Count supported hard checks only. Every study still has to pass independently."""
    task = request["task"]
    domains = set()
    for rule in request["requirements"]:
        if rule["kind"] != "hard":
            continue
        quantity, unit = rule["quantity"], rule["unit"]
        if task == "si" and _SI.get(quantity) == unit:
            domains.add("si")
        if _POWER.get(task, {}).get(quantity) == unit:
            domains.add("power")
            domains.add("dc_ir" if task == "electrothermal" else task)
        if (task in ("thermal", "electrothermal") and quantity == "maxTemperature" and unit == "K"
                and "maximum" in rule and rule.get("spatialSupport", "field_max") == "field_max"):
            domains.add("thermal")
        if task == "capacitance" and quantity in ("capacitance", "mutualCapacitance") and unit == "F":
            domains.add("capacitance")
    # No verified clearance/creepage backend in v1. Fault and field tasks cannot cover insulation.
    return domains


def _candidate_digest(request: dict) -> str:
    return fingerprint({k: request.get(k) for k in _BOARD})


def _freeze(request: dict, release: str) -> dict:
    study = dict(schemaVersion=1, candidateDigest=_candidate_digest(request), knowledgeRelease=release)
    digest = fingerprint({"request": request, **study})
    return {**request, "study": {**study, "specDigest": digest}}


def _prepared(req: dict, receipt: dict, artifacts: dict) -> dict:
    """Bind the preflight before authorizing even an offline solve."""
    who = receipt["backendIdentity"]
    if (not _ID.fullmatch(receipt["jobId"]) or not _DIGEST.fullmatch(receipt["revision"])
            or not _DIGEST.fullmatch(receipt["modelDigest"]) or not _DIGEST.fullmatch(who["build"])
            or not who["version"] or who["id"] not in ("analytic", "ngspice", "openems", "elmer", "palace")
            or req["backend"] not in ("auto", who["id"])):
        raise ValueError("invalid solver or job identity")
    backend, task = who["id"], req["task"]
    expected = {"analytic": "L1", "ngspice": "L2", "openems": "L3", "elmer": "L3", "palace": "L3"}
    supported = task in ("si", "dc_ir", "electrothermal") if backend == "analytic" else backend + ":" + task in artifacts
    if (not supported or req["fidelity"] != expected[backend]
            or (req["backend"] == "auto" and backend == "palace" and task == "si")):
        raise ValueError("incompatible solver, fidelity or task")
    # Connect resolves auto before computing the request digest.
    geometry = fingerprint(req["ir"])
    expected = dict(geometryGate="passed", specDigest=req["study"]["specDigest"], ports=req["ports"],
                    sourceDigest=req["source"].get("sha256", geometry), geometryDigest=geometry,
                    processDigest=fingerprint(req["process"]), requestDigest=fingerprint({**req, "backend": who["id"]}))
    if (any(receipt.get(k) != v for k, v in expected.items()) or receipt.get("pcbUuid") != req["pcbUuid"]
            or receipt.get("resourceBudget") != req["resourceBudget"]):
        raise ValueError("stale preparation")
    evidence = receipt["evidence"]
    comparison = evidence["comparison"]
    if (evidence["sourceDigest"] != expected["sourceDigest"]
            or comparison["exchangeDigest"] != (fingerprint(req["exchange"]) if "exchange" in req else None)
            or comparison["drillDigest"] != (fingerprint(req["drills"]) if "drills" in req else None)
            or comparison["drillCount"] != len(req["ir"]["vias"]) or comparison["drillObservations"] != len(req.get("drills", []))
            or (req["ir"]["vias"] and not req.get("drills"))):
        raise ValueError("unbound artwork or drill evidence")
    tracks = comparison["tracks"]
    if "exchange" in req:
        if (req["exchange"]["review"] or tracks["matched"] != len(req["ir"]["tracks"]) or tracks["issues"] or tracks["review"]):
            raise ValueError("unresolved artwork review")
    elif tracks != "not_supplied":
        raise ValueError("unexpected artwork evidence")
    return expected | {k: receipt[k] for k in ("jobId", "revision", "modelDigest", "backendIdentity")}


def _execute(req: dict, invoke: Invoke, schemas: dict, jobs: set[str], attempts: set[str]) -> dict:
    receipt = {}
    stage = "prepare"
    try:
        prep = deepcopy(invoke("physics_prepare", {"request": deepcopy(req)}))
        if prep.get("status") != "prepared":
            return dict(ok=False, reason=prep.get("code", "prepare_failed"), jobId=prep.get("jobId"))
        bound = _prepared(req, prep, schemas["artifacts"])
        receipt = {k: bound[k] for k in ("jobId", "revision")}
        if receipt["jobId"] in jobs:
            raise ValueError("job reused for a different specification")
        jobs.add(receipt["jobId"])
        stage = "run"
        completed = deepcopy(invoke("physics_run", receipt.copy()))
        if (any(completed.get(k) != v for k, v in receipt.items()) or not _ID.fullmatch(completed["attemptId"])):
            raise ValueError("unbound attempt")
        receipt["attemptId"] = completed["attemptId"]
        if receipt["attemptId"] in attempts:
            raise ValueError("attempt reused for a different specification")
        attempts.add(receipt["attemptId"])
        if completed.get("status") not in {"succeeded", "review"}:
            return dict(ok=False, reason=completed.get("status", "unknown"), **receipt)
        stage = "result"
        result = deepcopy(invoke("physics_result", {"jobId": receipt["jobId"]}))
        _validate(schemas["observation"], result)
        if (any(result.get(k) != v for k, v in bound.items()) or result["attemptId"] != completed["attemptId"]
                or result["status"] != completed["status"]
                or fingerprint(result) != (completed.get("resultDigest") or fingerprint(completed))):
            raise ValueError("stale observation or attempt")
        if knowledge.knowledge_digest() != req["study"]["knowledgeRelease"]:
            raise ValueError("stale knowledge release")
        budget = req["resourceBudget"]
        ram = result["peakRamKiB"]
        if (result["timingMs"] > budget["timeoutMs"] or (ram is not None and ram > 1024 * budget["memoryMiB"])
                or sum(file["bytes"] for file in result["artifacts"]) > 1024**2 * budget["diskMiB"]):
            return dict(ok=False, reason="resource_budget_exceeded", observation=result, **receipt)
        backend = bound["backendIdentity"]["id"]
        files = {a["relativePath"]: a["bytes"] for a in result["artifacts"]}
        if (len(files) != len(result["artifacts"]) or any(
                "\\" in name or ":" in name or "\0" in name or any(part in ("", ".", "..") for part in name.split("/"))
                for name in files)):
            raise ValueError("invalid solver artifact path")
        if backend != "analytic":
            required = schemas["artifacts"].get(backend + ":" + req["task"])
            if not required or any(not files.get(name) for name in required):
                raise ValueError("missing or empty solver artifact")
        return dict(ok=True, observation=result, geometryEvidence=prep["evidence"], **assess(req, result))
    except Exception as exc:  # The transport may have failed after dispatch. Never resubmit.
        return dict(ok=False, reason=f"{stage}: {type(exc).__name__}: {exc}"[:320], **receipt)


def _budget(count: int) -> Budget:
    if type(count) is not int or count < 0:
        raise ValueError("expected a non-negative study budget")
    return Budget(executor_calls=count, reserve_calls=0)


class _Batch:
    """Own the independent simulation budget and the immutable dispatch table for this batch."""

    def __init__(self, invoke: Invoke, contracts: Path | None, calls: int, refinements: int):
        if not callable(invoke):
            raise ValueError("no authorized physics port")
        self.schemas = _schemas(contracts)
        self.invoke = invoke
        self.release = knowledge.knowledge_digest()
        self.refinements = _budget(refinements)
        self.calls = _budget(calls)
        self.gateway = ToolGateway(None, budget=self.calls, physics=self._dispatch)
        self.pending = {}
        self.cache = {}
        self.jobs: set[str] = set()
        self.attempts: set[str] = set()

    def _dispatch(self, digest: str) -> dict:
        return _execute(self.pending.pop(digest), self.invoke, self.schemas, self.jobs, self.attempts)

    def run(self, template: dict) -> dict:
        req = _freeze(template, self.release)
        key = req["study"]["specDigest"]
        if key in self.cache:
            return {**self.cache[key], "cacheHit": True}
        _validate(self.schemas["request"], req)
        self.pending[key] = req
        outcome = self.gateway.call("evaluate_physics", specDigest=key)
        self.pending.pop(key, None)
        data = dict(schemaVersion=1, request=req, specDigest=key, cacheHit=False, decision="HOLD",
                    requirements=[], observation=None, reviewRequired=needs_review(req),
                    event="request_review" if needs_review(req) else "needs_inputs")
        data.update(outcome)
        self.cache[key] = data
        return data


def _knowledge(study: dict, release: str) -> dict:
    domains = _knowledge_domains(study) + ["numerics"]
    if "power" in domains:
        domains.append("pi")
    return knowledge.recall(domains=domains, release=release, tags=["task:" + study["task"], "phase:assess", "phase:compare"], limit=4)


def run_study(request: dict, *, invoke: Invoke, contracts: Path | None = None) -> dict:
    """Evaluate a trusted, complete Connect request once. Root and executable stay with the transport."""
    template = deepcopy(request)
    batch = _Batch(invoke, contracts, 1, 0)
    _validate_request(batch.schemas["request"], template)
    cards = _knowledge(template, batch.release)
    return {**batch.run(template), "knowledge": cards, "trace": batch.gateway.trace}


def _refine(before: dict, change: dict) -> dict:
    if set(change) == {"backend", "fidelity"} and change["fidelity"] in ("L2", "L3", "L4") and change["fidelity"] > before["fidelity"]:
        return {**before, **change}
    if set(change) == {"maxStepS"} and before["task"] in ("power_ripple", "load_step"):
        circuit = before["conditions"]["circuit"]
        if type(change["maxStepS"]) in (int, float) and 0 < change["maxStepS"] < circuit["maxStepS"]:
            return {**before, "conditions": {**before["conditions"], "circuit": circuit | change}}
    raise ValueError("refinement must increase fidelity or reduce the circuit time step")


def _candidate(base: dict, change: dict, mutable_tracks: set[str]) -> dict:
    if not isinstance(change, dict) or set(change) != {"ir"}:
        raise ValueError("candidate cannot replace project criteria, conditions or scope")
    ir = change["ir"]
    if not isinstance(ir, dict) or not isinstance(ir.get("tracks"), list):
        raise ValueError("expected a candidate IR with tracks")
    expected = deepcopy(base["ir"])
    for old, new in zip(expected["tracks"], ir["tracks"], strict=True):
        if old["id"] in mutable_tracks and base["source"]["kind"] == "coupon":
            if not isinstance(new, dict) or "widthNm" not in new:
                raise ValueError("missing candidate track width")
            old["widthNm"] = new["widthNm"]
    if fingerprint(ir) != fingerprint(expected):
        raise ValueError("candidate changed protected copper or stack")
    return ir


def _branch(batch: _Batch, steps: list[dict], ir: dict) -> dict:
    history = []
    for i, request in enumerate(steps):
        result = batch.run({**request, "ir": ir})
        if result["cacheHit"] and i + 1 < len(steps):
            next_key = _freeze({**steps[i + 1], "ir": ir}, batch.release)["study"]["specDigest"]
            if next_key in batch.cache and result["event"] in ("refine_mesh", "escalate_model"):
                history.append(result)
                continue
        route = route_study(result["event"], batch.calls, batch.refinements, has_next=i + 1 < len(steps))
        if route.kind != "retry":
            return {**result, "attempts": history, "stopReason": route.reason}
        batch.refinements.charge(1, result["event"])
        history.append(result)
    raise ValueError("missing study")


def _model(study: dict) -> dict:
    req, obs = study["request"], study["observation"]
    return dict(scopeDigest=scope_digest(req), backendIdentity=obs["backendIdentity"], modelDigest=obs["modelDigest"])


def _rank(rows: dict) -> dict:
    feasible = {k: c for k, c in rows.items() if c["decision"] == "PASS"}
    if not feasible:
        return dict(winner=None, frontier=[], reason="no_confirmed_candidate")
    if len(feasible) == 1:
        return dict(winner=next(iter(feasible)), frontier=list(feasible), reason="only_confirmed_candidate")
    scopes = {fingerprint({name: [m["scopeDigest"], m["backendIdentity"]] for name, m in c["models"].items()}) for c in feasible.values()}
    if len(scopes) != 1:
        return dict(winner=None, frontier=[], reason="incomparable_evidence")
    costs, intervals, weights = ({k: {} for k in feasible}, {k: {} for k in feasible}, {})
    for name, branch in next(iter(feasible.values()))["studies"].items():
        for i, check in enumerate(branch["requirements"]):
            rule = check["criterion"]
            if rule["kind"] != "preference":
                continue
            objective = json.dumps([name, rule["id"]], ensure_ascii=False)
            weights[objective] = 1
            signed = {}
            evidence_types = set()
            for key, row in feasible.items():
                item = row["studies"][name]["requirements"][i]
                if "metric" not in item or "bounds" not in item:
                    return dict(winner=None, frontier=list(feasible), reason="unresolved_preference")
                # Display bounds use binary floats. Compare the recorded decimals directly.
                metric = item["metric"]
                evidence_types.add((metric["uncertainty"]["kind"], metric.get("spatialSupport")))
                if len(evidence_types) > 1:
                    return dict(winner=None, frontier=list(feasible), reason="incomparable_evidence")
                mid = Fraction(str(metric["value"]))
                radius = Fraction(str(metric["uncertainty"].get("absolute", 0)))
                if "maximum" not in rule:
                    mid = -mid
                signed[key] = (mid - radius, mid, mid + radius)
            # optimize works with nonnegative costs. Translation preserves regret and ordering.
            offset = min(v[0] for v in signed.values())
            for key, (lo, mid, hi) in signed.items():
                costs[key][objective] = float(mid - offset)
                metric = feasible[key]["studies"][name]["requirements"][i]["metric"]
                intervals[key][objective] = [lo - offset, hi - offset] if "absolute" in metric["uncertainty"] else None
    if not weights:
        return dict(winner=None, frontier=list(feasible), reason="no_ordering_preference")
    ranking = optimize(costs, weights=weights, intervals=intervals)
    return dict(winner=ranking["winner"], frontier=ranking["frontier"], ranking=ranking,
                reason="separated_fixture_estimates" if ranking["winner"] else "uncertain_comparison")


def evaluate_candidates(studies: dict[str, dict], candidates: dict[str, dict], *, invoke: Invoke, max_calls: int,
                        contracts: Path | None = None, mutable_tracks: tuple[str, ...] = (),
                        required_domains: tuple[str, ...] = (),
                        refinements: dict[str, list[dict]] | None = None, max_refinements: int = 0) -> dict:
    """Require every named study independently on each frozen board candidate."""
    studies, candidates, refinements = deepcopy((studies, candidates, refinements or {}))
    if (not studies or not candidates or refinements.keys() - studies.keys()
            or any(not isinstance(k, str) or not k for k in (*studies, *candidates))):
        raise ValueError("invalid studies or candidates")
    batch = _Batch(invoke, contracts, max_calls, max_refinements)
    plans, cards, rows = {}, {}, {}
    baseline = next(iter(studies.values()))
    for name, template in studies.items():
        _validate_request(batch.schemas["request"], template)
        if _candidate_digest(template) != _candidate_digest(baseline):
            raise ValueError("studies do not share a frozen board and process")
        cards[name] = _knowledge(template, batch.release)
        plans[name] = [template]
        for change in refinements.get(name, []):
            step = _refine(plans[name][-1], change)
            _validate_request(batch.schemas["request"], step)
            plans[name].append(step)
    hard_domains = {name: sorted(_hard_domains(req)) for name, req in studies.items()}
    missing = sorted(set(required_domains).difference(*hard_domains.values()))
    allowed = set(mutable_tracks)
    if allowed and (baseline["source"]["kind"] != "coupon" or allowed - {t["id"] for t in baseline["ir"]["tracks"]}):
        raise ValueError("only existing coupon track widths may change")
    boards = {k: _candidate(baseline, c, allowed) for k, c in candidates.items()}
    for ir in boards.values():
        _validate_request(batch.schemas["request"], {**baseline, "ir": ir})
    for key, ir in sorted(boards.items()):
        branches = {name: _branch(batch, plan, ir) for name, plan in plans.items()}
        decisions = {b["decision"] for b in branches.values()}
        decision = "FAIL" if "FAIL" in decisions else "HOLD" if missing or "HOLD" in decisions else "PASS"
        rows[key] = dict(decision=decision, studies=branches, candidateDigest=_candidate_digest({**baseline, "ir": ir}),
                         models={name: _model(b) for name, b in branches.items() if b["observation"] is not None},
                         excluded={n: b["event"] for n, b in branches.items() if b["decision"] != "PASS"})
    ranking = _rank(rows)
    if knowledge.knowledge_digest() != batch.release:
        ranking = dict(winner=None, frontier=[], reason="stale_knowledge_release")
    decision = "PASS" if ranking["winner"] else "FAIL" if all(c["decision"] == "FAIL" for c in rows.values()) else "HOLD"
    review = [{"candidate": k, "study": name} for k, row in rows.items()
              for name, branch in row["studies"].items() if branch["reviewRequired"]]
    if "insulation" in missing and not any(s["task"] == "insulation_geometry" for s in studies.values()):
        review.extend({"candidate": k, "study": None, "domain": "insulation", "reason": "missing_insulation_evidence"}
                      for k in rows)
    record = dict(schemaVersion=1, knowledgeRelease=batch.release, knowledge=cards, candidates=rows,
                  contracts=SCHEMAS.copy(), baselineDigest=_candidate_digest(baseline), mutableTracks=sorted(set(mutable_tracks)),
                  refinements=refinements,
                  hardDomains=hard_domains, requiredDomains=sorted(set(required_domains)), missingDomains=missing,
                  reviewQueue=review,
                  budget=batch.calls.snapshot(), refinementBudget=batch.refinements.snapshot(),
                  trace=batch.gateway.trace, decision=decision, improvement=ranking["reason"] if "ranking" in ranking and ranking["winner"] else "unresolved",
                  hostAcceptance=None, productAcceptance=None, **ranking)
    return {**record, "decisionDigest": fingerprint(record)}
