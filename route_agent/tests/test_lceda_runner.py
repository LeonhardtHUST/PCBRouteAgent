"""Offline result invariants independent of a native build."""
import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from dataclasses import replace

from route_agent.integrations.lceda.cli import main
from route_agent.integrations.lceda.runner import BoardState, _check_result


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.before = BoardState({"sha256": "a"}, Counter({("GND", "line"): 1}), {"A": 2, "B": 2}, Counter(A=1, B=1), Counter())
        self.after = BoardState({"sha256": "a"}, self.before.copper + Counter({("A", "line"): 1}), {"A": 1, "B": 2}, Counter(B=1), Counter())
        self.report = {"per_net": [{"net_name": "A"}], "summary": {"score": {"drv_rule_errors": 0, "track_angle_drv": 0, "check_angle": 45}}}

    def test_target_only_with_unrelated_open_net(self):
        self.assertEqual(_check_result(self.before, self.after, "A", self.report), 1)

    def test_only_preserved_angles_are_allowed(self):
        joint = ("GND", 0, 1.0, 2.0, 90.0)
        second = ("GND", 0, 2.0, 2.0, 90.0)
        angles = Counter([joint, second])
        before = replace(self.before, angles=angles)
        after = replace(self.after, angles=angles.copy())
        score = self.report["summary"]["score"]
        score["track_angle_drv"] = 2
        self.assertEqual(_check_result(before, after, "A", self.report), 1)
        for changed in [("GND", 0, 1.000001, 2.0, 90.0), ("GND", 2, 1.0, 2.0, 90.0),
                        ("A", 0, 1.0, 2.0, 90.0), ("GND", 0, 1.0, 2.0, 91.0), second]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                _check_result(before, replace(after, angles=Counter([changed, second])), "A", self.report)
        with self.assertRaises(ValueError):
            _check_result(self.before, after, "A", self.report)
        for field, value in [("track_angle_drv", 0), ("track_angle_drv", 1), ("check_angle", 90),
                             ("drv_rule_errors", 1)]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                _check_result(before, after, "A", {"per_net": self.report["per_net"],
                                                  "summary": {"score": {**score, field: value}}})

    def test_reject_drift_and_incomplete_routes(self):
        for changes in [
            {"layers": ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")},
            {"identity": {}}, {"groups": {"A": 2, "B": 2}}, {"missing": Counter(A=1, B=1)},
            {"missing": Counter()}, {"groups": {"A": 1, "B": 1}},
            {"copper": Counter({("A", "line"): 1})}, {"copper": self.before.copper},
            {"copper": self.after.copper + Counter({("B", "via"): 1})},
            {"copper": self.after.copper + Counter({("A", "line"): 1})},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                _check_result(self.before, replace(self.after, **changes), "A", self.report)

    def test_reject_rule_errors_and_wrong_work_set(self):
        for score in ("drv_rule_errors", "track_angle_drv"):
            self.report["summary"]["score"][score] = 1
            with self.assertRaisesRegex(ValueError, "rule or angle"):
                _check_result(self.before, self.after, "A", self.report)
            self.report["summary"]["score"][score] = 0
        self.report["per_net"] = []
        with self.assertRaisesRegex(ValueError, "work set"):
            _check_result(self.before, self.after, "A", self.report)

    def test_rejected_request_has_no_plan(self):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["check-request", "missing-request.json"]), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "rejected")
        self.assertNotIn("plan", result)

    def test_multinet_requires_additive_copper_on_each_target(self):
        after = replace(self.after, groups={"A": 1, "B": 1}, missing=Counter(),
                        copper=self.after.copper + Counter({("B", "line"): 1}))
        report = self.report | dict(per_net=[{"net_name": "A"}, {"net_name": "B"}])
        self.assertEqual(_check_result(self.before, after, ("A", "B"), report), 2)
        for bad in (replace(after, missing=Counter(B=1)), replace(after, copper=self.after.copper),
                    replace(after, copper=after.copper + Counter({("C", "line"): 1}))):
            with self.assertRaises(ValueError):
                _check_result(self.before, bad, ("A", "B"), report)

    def test_source_spacing_requires_proven_exact_rule_and_matching_raw_score(self):
        after = replace(self.after, groups={"A": 1, "B": 1}, missing=Counter(),
                        copper=self.after.copper + Counter({("B", "line"): 1}))
        report = {"per_net": [{"net_name": "A"}, {"net_name": "B"}],
                  "summary": {"score": {**self.report["summary"]["score"], "drv_rule_errors": 2}}}
        row = dict(ruleSha256="a" * 64, trackTrackClearanceMm=0.102, conservativeClearanceMm=0.152,
                   conservativeRuleErrors=2, sourceRuleErrors=0, conservativeViolations=3,
                   sourceViolations=1, suppressedTrackTrackErrors=2, suppressedTrackTrackViolations=2)
        audit = {"before": dict(row, conservativeViolations=5, sourceViolations=3), "after": row}
        with self.assertRaises(ValueError):
            _check_result(self.before, after, ("A", "B"), report)
        self.assertEqual(_check_result(self.before, after, ("A", "B"), report, source_spacing=audit), 2)
        for changed in (
            dict(row, sourceRuleErrors=1, suppressedTrackTrackErrors=1),
            dict(row, ruleSha256="b" * 64),
            dict(row, conservativeRuleErrors=1, suppressedTrackTrackErrors=1),
            dict(row, suppressedTrackTrackViolations=1),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                _check_result(self.before, after, ("A", "B"), report,
                              source_spacing=dict(audit, after=changed))
