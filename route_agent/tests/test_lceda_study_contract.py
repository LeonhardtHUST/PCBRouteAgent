"""Exercise the full Agent sidecar without any host or executable solver."""
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from route_agent.exec.gateway import ToolGateway, tools_schema
from route_agent.integrations.lceda import knowledge
from route_agent.integrations.lceda.evidence_gate import fingerprint, reconcile_readback
from route_agent.integrations.lceda.study import evaluate_candidates, run_study
from route_agent.loop.budget import Budget

FIXTURES = Path(__file__).parent / "fixtures/lceda/physics"


class Port:
    """A synchronous protocol double. The public schema and coupon are pinned fixtures."""

    def __init__(self):
        self.calls = []
        self.values = {"impedance": (49.5, .1), "voltageDrop": (.02, .001), "maxTemperature": (305.5, .1)}
        self.unconverged = set()

    def __call__(self, tool, args):
        self.calls.append(tool)
        if tool == "physics_prepare":
            r = self.req = args["request"]
            sha = fingerprint(r["ir"])
            if r["task"] == "insulation_geometry":
                return dict(status="blocked", code="UNSUPPORTED")
            exchange = "exchange" in r
            comparison = dict(drillCount=0, drillObservations=0, drillDigest=None,
                              exchangeDigest=fingerprint(r["exchange"]) if exchange else None,
                              tracks=dict(matched=1, issues=[], review=[]) if exchange else "not_supplied")
            self.binding = dict(jobId=f"{len(self.calls):032x}", revision="5"*64, requestDigest=fingerprint(r),
                                modelDigest=fingerprint(r["conditions"]), sourceDigest=sha, geometryDigest=sha,
                                processDigest=fingerprint(r["process"]), geometryGate="passed", ports=r["ports"],
                                backendIdentity={"id": r["backend"], "version": "test-v1", "build": "6"*64},
                                specDigest=r["study"]["specDigest"])
            return dict(**self.binding, status="prepared", evidence=dict(sourceDigest=sha, comparison=comparison),
                        pcbUuid=r["pcbUuid"], resourceBudget=r["resourceBudget"])
        if tool == "physics_run":
            r = self.req
            metrics, reports = [], []
            converged = r["fidelity"] not in self.unconverged
            for criterion in r["requirements"]:
                fields = {k: criterion[k] for k in ("quantity", "unit", "portId", "spatialSupport") if k in criterion}
                value, error = self.values[criterion["quantity"]]
                metric = dict(**fields, value=value, uncertainty=dict(kind="mesh_sensitivity", absolute=error))
                metrics.append(metric)
                viol = value - error > criterion["maximum"]
                reports.append(dict(id=criterion["id"], criterion=criterion, evidenceIds=[fingerprint(metric)],
                                    reason="fixture_comparison", bounds=[value-error, value+error],
                                    status="violation" if viol else "pass"))
            decision = "FAIL" if any(c["status"] == "violation" for c in reports) else "PASS"
            required = json.loads((FIXTURES / "artifacts-v1.json").read_bytes()).get(r["backend"] + ":" + r["task"], [])
            files = [dict(relativePath=name, bytes=3, sha256=fingerprint(name), kind="data",
                          mediaType="application/octet-stream") for name in required]
            self.result = dict(schemaVersion=1, **self.binding, attemptId=f"{len(self.calls):032x}",
                               task=r["task"], scenarioId=r["scenarioId"], domainIds=r["domainIds"], fidelity=r["fidelity"],
                               status="succeeded" if converged else "review", physicsGate="passed" if converged else "review",
                               metrics=metrics, requirements=reports, convergence={"passed": converged}, diagnostics=[],
                               assumptions=[], limitations=[], artifacts=files, decision=decision if converged else "HOLD",
                               coverage=dict(source="coupon", scenarioIds=[r["scenarioId"]], exclusions=["hardware", "product_approval"]),
                               proofStatus="not_checked", modelValidation="not_measured", humanReviewStatus="not_approved",
                               timingMs=1, peakRamKiB=None, peakVramKiB=None)
            return self.result
        if tool == "physics_result":
            return deepcopy(self.result)
        raise AssertionError("unexpected tool")


class ContractTests(TestCase):
    def setUp(self):
        mixed = json.loads((FIXTURES / "mixed.json").read_bytes())
        self.si = mixed["si"]
        self.heat = deepcopy(self.si) | mixed["heatOverrides"]
        self.port = Port()
        self.candidates = {"baseline": {"ir": self.si["ir"]}}

    def batch(self, studies=None, max_calls=3, **kwargs):
        return evaluate_candidates(studies or {"si": self.si}, self.candidates, invoke=self.port, contracts=FIXTURES,
                                   max_calls=max_calls, **kwargs)

    def test_gateway_only_accepts_frozen_digest_and_never_spends_recovery(self):
        received = []
        gateway = ToolGateway(None, physics=lambda key: received.append(key) or {"ok": True}, budget=Budget(executor_calls=2, reserve_calls=1))
        self.assertEqual(gateway.implemented(), ["evaluate_physics"])
        self.assertNotIn("evaluate_physics", [s["name"] for s in tools_schema()["tools"]])
        self.assertEqual([s["name"] for s in tools_schema(physics_only=True)["tools"]], gateway.implemented())
        key = "a"*64
        for args in ({"specDigest": "bad"}, {"specDigest": key, "command": "denied"}, {}, {"specDigest": key, "state_ref": 1}):
            self.assertFalse(gateway.call("evaluate_physics", **args)["ok"])
        self.assertFalse(gateway.call("save", output_path="unused")["ok"])
        self.assertTrue(gateway.call("evaluate_physics", specDigest=key)["ok"])
        self.assertTrue(gateway.call_recovery("evaluate_physics", specDigest=key)["budget_exhausted"])
        self.assertEqual(received, [key])

    def test_mixed_coupon_rejects_hotspot_despite_si_pass(self):
        record = self.batch({"si": self.si, "thermal": self.heat}, required_domains=("si", "power"))
        self.assertEqual(record["decision"], "FAIL")
        self.assertEqual(record["frontier"], [])
        branches = record["candidates"]["baseline"]["studies"]
        self.assertEqual(branches["si"]["decision"], "PASS")
        self.assertEqual([r["status"] for r in branches["thermal"]["requirements"]], ["violation", "pass"])
        self.assertEqual(record["knowledgeRelease"], knowledge.knowledge_digest())
        self.assertTrue(all(c["authority"] == "advisory_only" for c in record["knowledge"]["si"]["recalled"]))
        self.assertEqual(self.port.calls, ["physics_prepare", "physics_run", "physics_result"] * 2)
        self.assertEqual([set(t["args"]) for t in record["trace"]], [{"specDigest"}] * 2)

    def test_missing_domain_and_unsupported_insulation_do_not_erase_thermal_data(self):
        self.port.values["maxTemperature"] = (300, .1)
        for supplied in (False, True):
            studies = {"thermal": self.heat}
            if supplied:
                studies["insulation"] = {**self.heat, "task": "insulation_geometry"}
            record = self.batch(studies, required_domains=("power", "insulation"))
            self.assertEqual(record["decision"], "HOLD")
            self.assertIsNone(record["winner"])
            branches = record["candidates"]["baseline"]["studies"]
            self.assertEqual(branches["thermal"]["decision"], "PASS")
            if supplied:
                self.assertEqual(branches["insulation"]["event"], "request_review")
                self.assertEqual(branches["insulation"]["reason"], "UNSUPPORTED")
            else:
                self.assertEqual(record["missingDomains"], ["insulation"])
                self.assertEqual(record["reviewQueue"], [dict(candidate="baseline", study=None, domain="insulation",
                                                              reason="missing_insulation_evidence")])

    def test_coverage_comes_from_matching_hard_checks_not_labels_or_advice(self):
        self.port.values.update(maxTemperature=(300, .1), capacitance=(1e-12, 0), averageTemperature=(299, .1))
        peak, drop = self.heat["requirements"]
        examples = [
            ("capacitance", [dict(drop, quantity="capacitance", unit="F")], "si"),
            ("si", [drop], "si"),
            ("electrothermal", [drop], "thermal"),
            ("electrothermal", [peak], "power"),
            ("electrothermal", [drop, dict(peak, kind="preference")], "thermal"),
            ("electrothermal", [drop, dict(peak, kind="reportOnly")], "thermal"),
            ("electrothermal", [drop, dict(peak, quantity="averageTemperature")], "thermal"),
            ("electrothermal", [drop, dict(peak, unit="degC")], "thermal"),
            ("dc_ir", [drop], "load_step"),
            ("load_step", [drop], "power"),
            ("fault_scenario", [drop], "insulation"),
        ]
        for task, rules, domain in examples:
            req = dict(self.heat, task=task, requirements=rules, domainIds=[domain])
            if task == "capacitance":
                req.update(backend="palace", fidelity="L3")
            if task == "load_step":
                req.update(backend="ngspice", fidelity="L2")
            with self.subTest(task=task, rules=rules):
                result = self.batch({"sample": req}, required_domains=(domain,))
                self.assertEqual(result["missingDomains"], [domain])
                self.assertEqual(result["decision"], "HOLD")
                self.assertIsNone(result["winner"])
                branch = result["candidates"]["baseline"]["studies"]["sample"]
                self.assertEqual(branch["decision"], "HOLD" if task == "fault_scenario" else "PASS")
        result = self.batch({"heat": self.heat, "signal": self.si}, required_domains=("si", "power", "thermal"))
        self.assertEqual(result["hardDomains"], {"heat": ["dc_ir", "power", "thermal"], "signal": ["si"]})
        self.assertEqual(result["decision"], "PASS")
        self.port.values.update(rippleVpp=(.01, .001), undershoot=(.01, .001))
        dynamic = {name: dict(self.heat, task=name, backend="ngspice", fidelity="L2", requirements=[dict(drop, quantity=q, spatialSupport="differential")])
                   for name, q in (("power_ripple", "rippleVpp"), ("load_step", "undershoot"))}
        result = self.batch(dynamic, required_domains=("power_ripple", "load_step", "power"))
        self.assertEqual(result["decision"], "PASS")

    def test_stop_incompatible_backend_at_preflight(self):
        for backend, fidelity in (("analytic", "L3"), ("openems", "L1"), ("elmer", "L3"), ("ngspice", "L2")):
            with self.subTest(backend=backend, fidelity=fidelity):
                port = Port()
                report = run_study(dict(self.si, backend=backend, fidelity=fidelity), invoke=port, contracts=FIXTURES)
                self.assertEqual(report["decision"], "HOLD")
                self.assertEqual(port.calls, ["physics_prepare"])

    def test_never_dispatch_untrusted_scopes_or_versions(self):
        for edit in ({"schemaVersion": 2}, {"command": "no"}, {"root": "outside"}, {"study": {}}, {"riskClass": "unknown"}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                run_study(self.si | edit, invoke=self.port, contracts=FIXTURES)
        for edit in ({"process": {"id": "cheaper"}}, {"requirements": []}, {"conditions": {"currentA": 1}}):
            self.candidates["rogue"] = dict(ir=self.si["ir"], **edit)
            with self.subTest(edit=edit), self.assertRaisesRegex(ValueError, "project criteria"):
                self.batch()
        del self.candidates["rogue"]
        with self.assertRaisesRegex(ValueError, "frozen board"):
            self.batch({"si": self.si, "thermal": self.heat | {"revision": "changed"}})
        with self.assertRaisesRegex(ValueError, "unbound port"):
            self.si["ports"][1]["referenceLayer"] = 1
            self.batch()
        with self.assertRaisesRegex(ValueError, "authorized physics"):
            run_study(self.si, invoke=None, contracts=FIXTURES)
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "request-v1.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "unsupported"):
                run_study(self.si, invoke=self.port, contracts=Path(tmp))
        self.assertEqual(self.port.calls, [])

    def test_stale_preparation_or_replayed_attempt(self):
        for stage, field in (("prepare", "requestDigest"), ("prepare", "ports"), ("prepare", "exchangeDigest"),
                             ("run", "attemptId"), ("result", "specDigest"), ("result", "revision"), ("result", "backendIdentity")):
            self.port = Port()

            def changed(tool, args):
                ret = deepcopy(self.port(tool, args))
                if tool == "physics_" + stage:
                    if field == "exchangeDigest":
                        ret["evidence"]["comparison"][field] = "a"*64
                    elif field == "ports":
                        ret[field].reverse()
                    else:
                        ret[field] = "a" * (32 if field == "attemptId" else 64)
                return ret

            with self.subTest(stage=stage, field=field):
                checked = run_study(self.si, invoke=changed, contracts=FIXTURES)
                self.assertEqual(checked["decision"], "HOLD")
                self.assertIsNone(checked["observation"])
                if stage == "prepare":
                    self.assertEqual(self.port.calls, ["physics_prepare"])

    def test_distinct_specs_require_distinct_jobs_and_attempts(self):
        for key in ("jobId", "attemptId"):
            port = Port()
            port.values["maxTemperature"] = (300, .1)

            def reused(tool, args):
                answer = port(tool, args)
                if key in answer:
                    answer[key] = "c" * 32
                    if key == "jobId":
                        port.binding[key] = answer[key]
                return answer

            record = evaluate_candidates({"si": self.si, "heat": self.heat}, self.candidates,
                                         invoke=reused, contracts=FIXTURES, max_calls=2)
            self.assertEqual(record["decision"], "HOLD")
            self.assertIn("reused", record["candidates"]["baseline"]["studies"]["heat"]["reason"])
            self.assertEqual(port.calls.count("physics_run"), 1 if key == "jobId" else 2)
        cached = self.batch({"one": self.si, "two": self.si}, max_calls=1)
        self.assertTrue(cached["candidates"]["baseline"]["studies"]["two"]["cacheHit"])
        self.assertEqual(cached["decision"], "PASS")

    def test_refuse_incomplete_external_evidence_and_excess_resources(self):
        req = dict(self.si, backend="openems", fidelity="L3")
        for fault in ("missing", "empty", "duplicate", "ram", "time"):
            def incomplete(tool, args):
                answer = self.port(tool, args)
                if tool == "physics_run":
                    files = answer["artifacts"]
                    if fault == "missing":
                        files.clear()
                    elif fault == "empty":
                        files[0]["bytes"] = 0
                    elif fault == "duplicate":
                        files.append(files[0])
                    elif fault == "ram":
                        answer["peakRamKiB"] = 1024 * req["resourceBudget"]["memoryMiB"] + 1
                    else:
                        answer["timingMs"] = req["resourceBudget"]["timeoutMs"] + 1
                return answer

            checked = run_study(req, invoke=incomplete, contracts=FIXTURES)
            self.assertEqual(checked["decision"], "HOLD")
            self.assertIn("resource_budget_exceeded" if fault in ("ram", "time") else "artifact", checked["reason"])

    def test_knowledge_change_and_transport_loss_never_resubmit(self):
        release = knowledge.knowledge_digest()
        with patch.object(knowledge, "knowledge_digest", side_effect=[release, "0"*64]):
            outcome = run_study(self.si, invoke=self.port, contracts=FIXTURES)
        self.assertEqual(outcome["decision"], "HOLD")
        self.assertIn("stale knowledge", outcome["reason"])
        self.port = Port()

        def interrupted(tool, args):
            response = self.port(tool, args)
            if tool == "physics_run":
                raise TimeoutError("result unknown")
            return response

        record = evaluate_candidates({"si": self.si}, self.candidates, max_calls=2, invoke=interrupted, contracts=FIXTURES,
                                     refinements={"si": [{"fidelity": "L3", "backend": "openems"}]}, max_refinements=1)
        self.assertEqual(self.port.calls, ["physics_prepare", "physics_run"])
        self.assertEqual(record["decision"], "HOLD")
        self.assertIn("jobId", record["candidates"]["baseline"]["studies"]["si"])

    def test_refinement_requires_separate_budget_and_new_attempt(self):
        self.port.unconverged = {"L1"}
        schedule = {"si": [{"backend": "openems", "fidelity": "L3"}]}
        for total, extra, decision in ((0, 1, "HOLD"), (1, 1, "HOLD"), (2, 0, "HOLD"), (2, 1, "PASS")):
            with self.subTest(total=total, extra=extra):
                record = self.batch(max_calls=total, max_refinements=extra, refinements=schedule)
                self.assertEqual(record["decision"], decision)
                self.assertEqual(record["budget"]["spent_calls"], min(total, extra+1))
                self.assertEqual(record["refinementBudget"]["spent_calls"], int(decision == "PASS"))
        branch = record["candidates"]["baseline"]["studies"]["si"]
        coarse, = branch["attempts"]
        self.assertNotEqual(coarse["specDigest"], branch["specDigest"])
        self.assertNotEqual(coarse["observation"]["attemptId"], branch["observation"]["attemptId"])
        self.assertEqual(coarse["request"]["requirements"], branch["request"]["requirements"])
        with self.assertRaisesRegex(ValueError, "refinement"):
            self.batch(refinements={"si": [{"maximum": 100}]})

    def test_comparison_resolution(self):
        self.si.pop("exchange")
        self.si["requirements"].append(dict(self.si["requirements"][0], id="conversion", quantity="Scd21Magnitude",
                                            kind="preference", maximum=1, unit="1"))
        del self.si["requirements"][1]["minimum"]
        alt = deepcopy(self.si["ir"])
        alt["tracks"][0]["widthNm"] += 100
        self.candidates["alternative"] = {"ir": alt}
        with self.assertRaisesRegex(ValueError, "protected copper"):
            self.batch()
        for a, b, radius, expected in ((.0194, .02, .00103, None), (.015, .02, .00103, "alternative"),
                                       (.6, .8, .1, None), (.6, .8000000000000002, .1, "alternative")):
            def measured(tool, args):
                if tool == "physics_prepare":
                    changed = args["request"]["ir"] == alt
                    self.port.values["Scd21Magnitude"] = (a if changed else b, radius)
                return self.port(tool, args)

            record = evaluate_candidates({"si": self.si}, self.candidates, invoke=measured, contracts=FIXTURES,
                                         max_calls=2, mutable_tracks=("strip",))
            self.assertEqual(record["winner"], expected)
            if not expected:
                self.assertEqual(record["improvement"], "unresolved")
                self.assertEqual(record["frontier"], ["alternative", "baseline"])

        # Use the last, strictly separated pair, changing one observation and its evidence ID.
        for change in ({"uncertainty": dict(kind="step_sensitivity", absolute=.1)}, {"spatialSupport": "differential"}):
            def different(tool, args):
                result = measured(tool, args)
                if tool == "physics_run" and self.port.req["ir"] == alt:
                    metric = result["metrics"][1]
                    metric.update(change)
                    result["requirements"][1]["evidenceIds"] = [fingerprint(metric)]
                return result

            record = evaluate_candidates({"si": self.si}, self.candidates, invoke=different, contracts=FIXTURES,
                                         max_calls=2, mutable_tracks=("strip",))
            self.assertIsNone(record["winner"])
            self.assertEqual(record["reason"], "incomparable_evidence")

    def test_immutable_decision_and_independent_readback(self):
        record = self.batch()
        self.assertEqual(record["decision"], "PASS")
        selected = record["candidates"]["baseline"]
        binding = dict(project="a"*64, pcb=self.si["pcbUuid"], tab=self.si["pcbUuid"] + "@" + "a"*64)
        readback = dict(schemaVersion=1, decisionDigest=record["decisionDigest"], knowledgeRelease=record["knowledgeRelease"],
                        candidateDigest=selected["candidateDigest"],
                        models={"si": dict(backendIdentity=selected["models"]["si"]["backendIdentity"],
                                           modelDigest=selected["models"]["si"]["modelDigest"],
                                           request=dict(deepcopy(self.si), revision="r2", sourceSnapshotId="new"))},
                        saved=dict(session="one", renderer=1, binding=binding, sha256="c"*64),
                        reopened=dict(session="two", renderer=2, binding=binding, sha256="c"*64, revision="r2", sourceSnapshotId="new",
                                      projectUuid=self.si["projectUuid"], pcbUuid=self.si["pcbUuid"], ir=deepcopy(self.si["ir"]),
                                      protectedCopperUnchanged=True, drcAdded=0, ratsnestAdded=0, connectivityLost=0))
        frozen = json.dumps(record, sort_keys=True)
        check = lambda data: reconcile_readback(record, data, decision_digest=readback["decisionDigest"])
        self.assertTrue(check(readback)["inheritEvidence"])
        self.assertIsNone(check(readback)["hostAcceptance"])
        self.assertIsNone(check(readback)["productAcceptance"])
        for edit in (dict(session="one"), dict(session=" "), dict(session=2), dict(renderer=1), dict(renderer=True),
                     dict(renderer="2"), dict(renderer=0), dict(renderer=-1), dict(renderer=2.0), dict(binding=None),
                     dict(binding=dict(binding, pcb="other")), dict(binding=dict(binding, tab="other")),
                     dict(binding=dict(binding, project="b"*64)), dict(projectUuid=binding["project"]),
                     dict(sha256="d"*64), dict(revision="r1"),
                     dict(drcAdded=1), dict(ratsnestAdded=1), dict(connectivityLost=False), dict(protectedCopperUnchanged=False)):
            with self.subTest(edit=edit):
                self.assertTrue(check(readback | {"reopened": readback["reopened"] | edit})["replanRequired"])
        for edit in (dict(binding=dict(binding, project=self.si["projectUuid"])), dict(binding=dict(binding, tab="wrong")),
                     dict(binding=dict(binding, pcb="other")), dict(sha256=2**210)):
            same = {key: readback[key] | edit for key in ("saved", "reopened")}
            self.assertIn("independent_reopen_unverified", check(readback | same)["reasons"])
        for edit in (dict(saved=None), dict(reopened=None), dict(models=None), dict(models={"si": None})):
            self.assertTrue(check(readback | edit)["replanRequired"])
        self.assertFalse(check(readback | {"models": {}})["inheritEvidence"])
        for edit in (dict(ir=dict(self.si["ir"], schemaVersion=True)), dict(source={"kind": "coupon", "extra": 1})):
            changed = deepcopy(readback)
            changed["models"]["si"]["request"].update(edit)
            self.assertEqual(check(changed)["reasons"], ["model_changed:si"])
        changed = deepcopy(readback)
        changed["models"]["si"]["request"]["conditions"]["frequencyHz"] *= 2
        self.assertEqual(check(changed)["reasons"], ["model_changed:si"])
        readback["reopened"]["ir"]["planes"][0]["holesNm"].append([[1, 0], [2, 0], [1, 1]])
        self.assertTrue(check(readback)["replanRequired"])
        self.assertEqual(json.dumps(record, sort_keys=True), frozen)
        record["winner"] = "alternative"
        with self.assertRaisesRegex(ValueError, "unbound"):
            check(readback)
