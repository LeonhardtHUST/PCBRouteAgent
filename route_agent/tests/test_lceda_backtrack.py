"""Exercise cumulative route retries on private workboards without native IPC."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.integrations.lceda import multi


class RouteSignatureTests(unittest.TestCase):
    def test_ignore_trace_direction_and_order_but_preserve_layers_and_multiplicity(self):
        top = dict(net="A", layer=1, width=6, x1=0, y1=0, x2=100, y2=100)
        bottom = dict(top, layer=2, x1=100, y1=100, x2=200)
        entry = dict(net="A", layers=[1, 2], x=100, y=100, diameter=24, drill=12)
        exit_via = dict(entry, x=200)
        plan = dict(unit="mil", lines=[top, bottom], vias=[entry, exit_via])
        signatures = {multi._route_signature(plan)}
        reverse = dict(top, x1=100, y1=100, x2=0, y2=0)
        reordered = dict(plan, lines=[bottom, reverse], vias=[exit_via, entry])
        self.assertIn(multi._route_signature(reordered), signatures)
        for change in (
            dict(lines=[dict(top, layer=15), bottom]),
            dict(vias=[dict(entry, layers=[1, 15]), exit_via]),
            dict(lines=[top, bottom, top]),
            dict(vias=[entry, exit_via, entry]),
        ):
            with self.subTest(change=change):
                self.assertNotIn(multi._route_signature(plan | change), signatures)


class BacktrackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = self.root / "board.kicad_pcb"
        self.project = self.root / "board.kicad_pro"
        self.geometry = self.root / "board.geometry.json"
        self.final = self.root / "routed.kicad_pcb"
        self.board.write_bytes(b"baseline")
        self.project.write_bytes(b"rules")
        self.routes = [dict(net="A", manualLayer=15), dict(net="B", manualLayer=16)]
        self.frozen = json.dumps(dict(netRoutes=self.routes,
                                      electricalIntent=dict(nets={"A": {"mate": "B"}, "B": {"mate": "A"}})))
        self.geometry.write_text(self.frozen)
        self.calls = []
        self.signatures = []
        api = SimpleNamespace(routing_geometry=lambda geometry, target: dict(target=target),
                              read_board=None, route_one=None)
        self.enterContext(patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": api}))
        self.enterContext(patch.object(multi, "layout_score"))
        self.enterContext(patch.object(multi, "_ordinary", self.ordinary))

    def ordinary(self, board, project, geometry, route, stage, *, paired=None, tried=None):
        target = route["net"]
        self.calls.append(target)
        self.assertFalse(self.final.exists())
        self.assertEqual(project, self.project)
        self.assertEqual(geometry, dict(target=target))
        self.assertIn(route, json.loads(self.frozen)["netRoutes"])
        candidate = stage / "step-0.kicad_pcb"
        if target == "A":
            self.assertEqual(board.read_bytes(), b"baseline")
            self.assertEqual(paired, {})
            self.assertEqual(tried, set(self.signatures))
            attempt = len(self.signatures) + 1
            self.assertLessEqual(attempt, multi._MAX_BACKTRACKS + 1)
            lines = [dict(net="A", layer=15, width=6, x1=0, y1=attempt, x2=100, y2=attempt)]
            signature = multi._route_signature(dict(unit="mil", lines=lines, vias=[]))
            self.assertNotIn(signature, tried)
            self.signatures.append(signature)
            tried.add(signature)
            paired["A"] = lines
            candidate.write_bytes(board.read_bytes() + f"+A{attempt}".encode())
        else:
            self.assertIsNone(tried)
            attempt = len(self.signatures)
            self.assertEqual(board.read_bytes(), f"baseline+A{attempt}".encode())
            self.assertEqual(paired["A"][0]["y2"], attempt)
            candidate.write_bytes(board.read_bytes() + b"+B")
            if attempt == 1 or self.always_blocked:
                raise self.failure("blocked B")
        return candidate

    def solve(self, failure, *, always_blocked=False):
        self.failure = failure
        self.always_blocked = always_blocked
        return multi.route_multi(dict(geometry=str(self.geometry)), self.board, self.project, self.routes)

    def tearDown(self):
        self.assertEqual(self.board.read_bytes(), b"baseline")
        self.assertEqual(self.project.read_bytes(), b"rules")
        self.assertEqual(self.geometry.read_text(), self.frozen)
        self.assertEqual(self.routes, json.loads(self.frozen)["netRoutes"])
        self.assertFalse(list(self.root.glob("multinet-*")))

    def test_retry_replaces_blocking_copper_and_mate_in_frozen_order(self):
        result = self.solve(multi.SearchExhausted)
        self.assertEqual(self.calls, ["A", "B", "A", "B"])
        self.assertEqual(result, self.final)
        self.assertEqual(result.read_bytes(), b"baseline+A2+B")

    def test_permanently_blocked_net_stops_without_publishing(self):
        with self.assertRaises(multi.SearchExhausted):
            self.solve(multi.SearchExhausted, always_blocked=True)
        self.assertGreater(len(self.signatures), 1)
        self.assertEqual(self.calls, ["A", "B"] * len(self.signatures))
        self.assertFalse(self.final.exists())

    def test_non_search_errors_propagate_without_retry(self):
        for error in (multi.RouteRejected, ValueError):
            with self.subTest(error=error):
                self.calls.clear()
                self.signatures.clear()
                with self.assertRaisesRegex(error, "blocked B"):
                    self.solve(error)
                self.assertEqual(self.calls, ["A", "B"])
                self.assertFalse(self.final.exists())
