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
        self.before = BoardState({"sha256": "a"}, Counter({("GND", "line"): 1}), {"A": 2, "B": 2}, Counter(A=1, B=1))
        self.after = BoardState({"sha256": "a"}, self.before.copper + Counter({("A", "line"): 1}), {"A": 1, "B": 2}, Counter(B=1))
        self.report = {"per_net": [{"net_name": "A"}], "summary": {"score": {"drv_rule_errors": 0, "track_angle_drv": 0}}}

    def test_target_only_with_unrelated_open_net(self):
        self.assertEqual(_check_result(self.before, self.after, "A", self.report), 1)

    def test_reject_drift_and_incomplete_routes(self):
        for changes in [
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
