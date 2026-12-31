"""Branch decisions must survive numerical uncertainty, missing data and misleading status."""
from copy import deepcopy
from unittest import TestCase

from route_agent.integrations.lceda.evidence_gate import assess, fingerprint


def evidence(value=10, error=1, status="pass", *, kind="numerical_bound"):
    rule = dict(id="peak", kind="hard", quantity="maxTemperature", unit="K", portId="load",
                spatialSupport="field_max", minimum=8, maximum=11, source="test", owner="fixture")
    fixed = dict(task="electrothermal", scenarioId="nominal", domainIds=["power"], fidelity="L3", ports=[dict(id="load")])
    request = dict(**fixed, riskClass="R1", evidencePolicy="bounded", acceptanceProfileId="design", toleranceProfile="p1",
                   source={"kind": "coupon"}, requirements=[rule])
    metric = dict(quantity="maxTemperature", unit="K", portId="load", spatialSupport="field_max",
                  value=value, uncertainty={"kind": kind, "absolute": error})
    report = dict(id="peak", criterion=deepcopy(rule), evidenceIds=[fingerprint(metric)], bounds=[value-error, value+error], status=status)
    result = dict(**fixed, metrics=[metric], requirements=[report], coverage=dict(source="coupon", scenarioIds=["nominal"], exclusions=[]),
                  status="succeeded", geometryGate="passed", physicsGate="passed", convergence={"passed": True}, decision="HOLD")
    return request, result


class EvidenceTests(TestCase):
    def test_digest_matches_node_with_sorted_properties_and_floats(self):
        data = {"42": 1e-6, "9": 1e-7, "A": 0.000025, "网": -0.0, "🚥": 2.1e-8, "\uE000": [1e20, 1e21, 1.23e18, 0.001, 1, False, None, 5e-324]}
        self.assertEqual(fingerprint(data), "d09ba39a268587b3a4d6df14aba97aba8f2ea4d88d530208da189a85d8180746")
        for number in (float("inf"), float("nan"), 2**53 + 1):
            with self.assertRaises(ValueError):
                fingerprint(number)

    def test_interval_is_inclusive_and_two_sided(self):
        for value, status in ((9, "pass"), (10, "pass"), (7, "inconclusive"), (12, "inconclusive"), (6.99, "violation"), (13, "violation")):
            with self.subTest(value=value):
                checked = assess(*evidence(value, 1, status))
                self.assertEqual(checked["requirements"][0]["status"], status)
                self.assertEqual(checked["decision"], "FAIL" if status == "violation" else "HOLD")
        # The claimed binary64 sum rounds down to exactly 11.
        checked = assess(*evidence(11, 1e-16, "pass"))
        self.assertEqual(checked["requirements"][0]["status"], "inconclusive")

    def test_mesh_step_or_model_difference_is_not_a_verified_bound(self):
        for kind in ("mesh_sensitivity", "step_sensitivity", "model_estimate"):
            req, obs = evidence(kind=kind)
            obs["decision"] = "PASS"
            report = assess(req, obs)
            self.assertEqual(report["decision"], "HOLD")
            self.assertEqual(report["requirements"][0]["reason"], "no_verified_bound")

    def test_average_spot_wrong_unit_or_port_cannot_replace_field_max(self):
        for edit in ({"spatialSupport": "electrical_path_average"}, {"spatialSupport": "spot"}, {"unit": "degC"}):
            req, obs = evidence()
            obs["metrics"][0].update(edit)
            obs["requirements"][0]["evidenceIds"] = []
            with self.subTest(edit=edit):
                report = assess(req, obs)
                self.assertEqual(report["event"], "needs_inputs")
                self.assertEqual(report["requirements"][0]["status"], "not_evaluated")
        req, obs = evidence()
        obs["metrics"][0]["portId"] = "drive"
        with self.assertRaisesRegex(ValueError, "unbound"):
            assess(req, obs)

    def test_missing_sensitivity_is_not_zero(self):
        req, obs = evidence(10, 0)
        req.update(riskClass="R0", evidencePolicy="fixture", acceptanceProfileId="coupon-v1", toleranceProfile="coupon-v1")
        obs["decision"] = "PASS"
        metric = obs["metrics"][0]
        self.assertEqual(assess(req, obs)["decision"], "PASS")
        for kind in ("mesh_sensitivity", "step_sensitivity", "numerical_bound", "model_estimate"):
            metric["uncertainty"] = {"kind": kind}
            obs["requirements"][0]["evidenceIds"] = [fingerprint(metric)]
            report = assess(req, obs)
            self.assertEqual(report["decision"], "HOLD")
            self.assertEqual(report["requirements"][0]["reason"], "missing_uncertainty_magnitude")
        req["fidelity"] = obs["fidelity"] = "L1"
        obs["backendIdentity"] = {"id": "analytic"}
        self.assertEqual(assess(req, obs)["decision"], "PASS")

    def test_in_band_impedance_does_not_prove_transient_ripple(self):
        req, obs = evidence()
        for data in (req, obs):
            data["task"] = "power_ripple"
        impedance = dict(id="band", quantity="impedanceInBand", unit="ohm", kind="hard", maximum=.012, portId="load")
        ripple = dict(id="ripple", quantity="rippleVpp", unit="V", kind="hard", maximum=.02, portId="load")
        req["requirements"] = [impedance, ripple]
        err = {"kind": "numerical_bound", "absolute": 0}
        first, second = [dict(quantity=c["quantity"], portId="load", unit=c["unit"], value=v, uncertainty=err)
                         for c, v in ((impedance, .01), (ripple, .04))]
        obs["metrics"] = [first]
        obs["requirements"] = [dict(id="band", criterion=impedance, evidenceIds=[fingerprint(first)], bounds=[.01, .01], status="pass"),
                               dict(id="ripple", criterion=ripple, evidenceIds=[], status="not_evaluated")]
        self.assertEqual(assess(req, obs)["decision"], "HOLD")
        obs["metrics"].append(second)
        obs["requirements"][1].update(evidenceIds=[fingerprint(second)], bounds=[.04, .04], status="violation")
        report = assess(req, obs)
        self.assertEqual([c["status"] for c in report["requirements"]], ["pass", "violation"])
        self.assertEqual(report["decision"], "FAIL")

    def test_no_upgrades_from_partial_or_unapproved_evidence(self):
        for risk in ("R2", "unclassified"):
            req, obs = evidence()
            req["riskClass"] = risk
            obs["decision"] = "PASS"
            self.assertEqual(assess(req, obs)["event"], "request_review")
        req, obs = evidence()
        obs["convergence"]["passed"] = False
        self.assertEqual(assess(req, obs)["event"], "refine_mesh")
        obs["coverage"]["exclusions"] = ["load"]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            assess(req, obs)

    def test_reject_relabelled_evidence_and_weakened_limits(self):
        for change in (dict(status="violation"), dict(evidenceIds=["forged"]), dict(bounds=[10, 10]), dict(criterion={"maximum": 999})):
            req, obs = evidence()
            obs["requirements"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                assess(req, obs)
