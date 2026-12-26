"""Verify the cumulative routing boundary without a native IPC engine."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.integrations.lceda import multi


class MultiProgressTests(unittest.TestCase):
    def test_bounded_additive_progress(self):
        before = {"A": (3, 2), "B": (2, 1), "GND": (1, 0)}
        multi._safe_progress(before, {"A": (2, 1), "B": (2, 1), "GND": (1, 0)}, "A")
        # Removing an airwire to a copper island can also be necessary before
        # joining another pad group.
        multi._safe_progress(before, {"A": (3, 1), "B": (2, 1), "GND": (1, 0)}, "A")
        for after in (
            before,
            {"A": (2, 3), "B": (2, 1), "GND": (1, 0)},
            {"A": (4, 1), "B": (2, 1), "GND": (1, 0)},
            {"A": (2, 1), "B": (1, 0), "GND": (1, 0)},
            {"A": (2, 1), "B": (2, 1)},
        ):
            with self.subTest(after=after), self.assertRaises(multi.RouteRejected):
                multi._safe_progress(before, after, "A")

    def test_manual_preferred_layer_before_direct_route(self):
        a = {"layer": 1}
        b = {"layer": 1}
        expected = ((1, 3, 1), (1,), (1, 4, 1))
        self.assertEqual(multi._paths(a, b, (1, 3, 4), 3, True), expected)
        self.assertEqual(multi._paths(a, b, (1, 3, 4), 3, False), (expected[1], expected[0], expected[2]))

    def test_stage_review_rejects_changed_geometry_evidence(self):
        before = dict(engine={"cpp_hash": "a"}, otherNets={"B": [2, 1]},
                      padGroups=2, airwires=1, angles=[], violations=[], copper={})
        after = {**before, "padGroups": 1, "airwires": 0}
        route = dict(net="A", manualLayer=15)
        with patch.object(multi, "_additive_delta") as delta, patch.object(multi, "_check_delta") as check:
            multi._review_stage(before, after, {}, route)
            delta.assert_called_once_with({}, {}, "A", {})
            check.assert_called_once_with(delta.return_value, {}, manual=15, chain=None, complete=True)
        for changes in (
            {"engine": {"cpp_hash": "b"}},
            {"otherNets": {"B": [1, 0]}},
            {"padGroups": 2},
            {"airwires": 1},
            {"angles": [("A", 1, 0, 0, 53)]},
            {"violations": [("short",)]},
        ):
            with self.subTest(changes=changes), self.assertRaises(multi.RouteRejected):
                multi._review_stage(before, {**after, **changes}, {}, route)

    def test_remove_only_newly_created_unwritable_segments(self):
        def track(uid, length, *, code=1, y=0):
            return SimpleNamespace(uuid=uid, x1_mm=0, y1_mm=y, x2_mm=length, y2_mm=y,
                                   width_mm=.254, layer=0, net_code=code)

        old = track("old", .001)
        # Generated UUIDs can repeat across seeded IPC runs. Geometry and
        # multiplicity still identify which segment is genuinely new.
        short = track("old", .001, y=1)
        normal = track("new-normal", .03, y=1)
        inventory = [old, short, normal]

        def delete(index):
            inventory.pop(index)
            return True

        engine = SimpleNamespace(get_tracks=lambda: list(inventory), delete_track_by_index=delete)
        multi._remove_unwritable_lines(engine, [old], 1)
        self.assertEqual(inventory, [old, normal])
        for invalid in (
            track("duplicate", .001),
            track("other-net", .001, code=2),
        ):
            inventory[:] = [old, invalid]
            with self.subTest(invalid=invalid), self.assertRaises(multi.RouteRejected):
                multi._remove_unwritable_lines(engine, [old], 1)
            self.assertEqual(inventory, [old, invalid])

        inventory[:] = [old, short, normal]
        engine.delete_track_by_index = lambda index: delete(0)
        with self.assertRaisesRegex(multi.RouteRejected, "other copper"):
            multi._remove_unwritable_lines(engine, [old], 1)

    def test_delta_rejects_unwritable_new_line(self):
        delta = {"report": {"empty": False},
                 "plan": {"lines": [{"x1": 0, "x2": .05, "y1": 0, "y2": 0}], "vias": []}}
        with patch.dict(sys.modules, {"pcb_world.lceda.effective_rules":
                                       SimpleNamespace(verify_plan_rules=lambda rules, plan: None)}):
            with self.assertRaisesRegex(multi.RouteRejected, "writeability floor"):
                multi._check_delta(delta, {"rules": {}})

    def test_near_cross_layer_requires_external_via_with_both_layer_fanouts(self):
        top = dict(x=0, y=0, width=1, height=1, layer=1)
        bottom = dict(top, x=.001, layer=4)
        self.assertTrue(multi._near_cross_layer(top, bottom))
        self.assertFalse(multi._near_cross_layer(top, dict(bottom, layer=1)))
        self.assertFalse(multi._near_cross_layer(top, dict(bottom, x=.01)))
        geometry = dict(copper_layers=[dict(id=n) for n in (1, 15, 16, 2)],
                        rules=dict(safe_clearance_mm=.15))
        center = round(2 / .0254, 5)
        via = dict(x=center, y=0, diameter=24, layers=[1, 2])
        line = dict(x1=0, x2=center, y1=0, y2=0)
        delta = dict(plan=dict(vias=[via], lines=[dict(line, layer=1), dict(line, layer=2)]))
        multi._require_external_links(delta, geometry, [(2, 0, 1, 4)], top, bottom)
        for lines in (
            [dict(line, layer=1)],
            [dict(line, layer=1), dict(line, layer=16)],
            [dict(line, layer=1), dict(line, layer=2, x2=center - 1)],
            [dict(line, layer=1), dict(line, layer=2, x1=center - .01)],
        ):
            with self.subTest(lines=lines), self.assertRaisesRegex(multi.RouteRejected, "both transition layers"):
                multi._require_external_links(dict(plan=dict(vias=[via], lines=lines)),
                                              geometry, [(2, 0, 1, 4)], top, bottom)
        near = dict(via, x=0, y=0)
        with self.assertRaisesRegex(multi.RouteRejected, "inside the pad fanout"):
            multi._require_external_links(dict(plan=dict(vias=[near], lines=delta["plan"]["lines"])),
                                          geometry, [(0, 0, 1, 4)], top, bottom)


class CumulativeRoutingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = self.root / "board.kicad_pcb"
        self.board.write_bytes(b"baseline")
        self.project = self.root / "board.kicad_pro"
        self.project.write_bytes(b"rules")
        self.routes = [
            dict(net="A", manualLayers=[15, 16], viaChain=["entry", "buried", "exit"]),
            dict(net="B", manualLayer=16),
        ]
        self.geometry = self.root / "board.geometry.json"
        self.geometry.write_text(json.dumps(dict(netRoutes=self.routes)))
        self.prepared = dict(geometry=str(self.geometry))
        self.stages = []
        self.reads = []

        def routing_geometry(geom, target):
            return dict(target=target)

        def read_board(board, project, geom, nets, *, baseline):
            self.assertEqual(project, self.project)
            self.assertFalse(baseline)
            self.assertEqual(nets, [geom["target"]])
            self.reads.append((geom["target"], board.read_bytes()))
            return board.read_bytes()

        def route_one(board, project, geom, net, *, via_chain, out):
            self.assertEqual(board, self.board)
            self.assertEqual(project, self.project)
            self.assertEqual(geom["netRoutes"], self.routes)
            self.assertEqual(via_chain, self.routes[0]["viaChain"])
            self.stages.append(net)
            out.write_bytes(board.read_bytes() + b"+A")
            return out

        self.enterContext(patch.dict(sys.modules, {
            "pcb_world.lceda.agent": SimpleNamespace(routing_geometry=routing_geometry),
            "pcb_world.lceda.readback": SimpleNamespace(read_board=read_board),
            "pcb_world.lceda.route_signal": SimpleNamespace(route_one=route_one),
        }))
        self.enterContext(patch.object(multi, "_review_stage", side_effect=self.review))
        self.enterContext(patch.object(multi, "_ordinary", side_effect=self.ordinary))

    def ordinary(self, board, project, geometry, route, stage):
        self.assertEqual(board.read_bytes(), b"baseline+A")
        self.assertEqual(project, self.project)
        self.assertEqual(geometry, dict(target="B"))
        self.stages.append(route["net"])
        candidate = stage / "step-0.kicad_pcb"
        candidate.write_bytes(board.read_bytes() + b"+B")
        return candidate

    def review(self, before, after, geometry, route):
        self.assertEqual(after, before + b"+" + route["net"].encode())
        self.assertEqual(geometry, dict(target=route["net"]))

    def test_route_in_frozen_order_and_leave_original_intact(self):
        result = multi.route_multi(self.prepared, self.board, self.project, self.routes)
        self.assertEqual(self.stages, ["A", "B"])
        self.assertEqual(result, self.root / "routed.kicad_pcb")
        self.assertEqual(result.read_bytes(), b"baseline+A+B")
        self.assertEqual(self.board.read_bytes(), b"baseline")
        self.assertEqual(self.project.read_bytes(), b"rules")
        # Ordinary routing does its own full final candidate review.
        self.assertEqual(self.reads, [("A", b"baseline"), ("A", b"baseline+A")])

    def test_failed_later_stage_publishes_no_partial_workboard(self):
        with patch.object(multi, "_ordinary", side_effect=multi.RouteRejected("blocked")):
            with self.assertRaisesRegex(multi.RouteRejected, "blocked"):
                multi.route_multi(self.prepared, self.board, self.project, self.routes)
        self.assertEqual(self.stages, ["A"])
        self.assertFalse((self.root / "routed.kicad_pcb").exists())
        self.assertEqual(self.board.read_bytes(), b"baseline")
        self.assertFalse(list(self.root.glob("multinet-*")))

    def test_reordered_intent_rejected_before_solving(self):
        with self.assertRaisesRegex(ValueError, "authorization mismatch"):
            multi.route_multi(self.prepared, self.board, self.project, list(reversed(self.routes)))
        self.assertFalse(self.stages)

    def test_oversized_frozen_work_set_rejected(self):
        routes = [dict(net=f"N{i}") for i in range(33)]
        self.geometry.write_text(json.dumps(dict(netRoutes=routes)))
        with self.assertRaisesRegex(ValueError, "authorization mismatch"):
            multi.route_multi(self.prepared, self.board, self.project, routes)
        self.assertFalse(self.stages)
        self.assertFalse(self.reads)


class OrdinaryReadbackTests(unittest.TestCase):
    def test_final_candidate_review_uses_independent_saved_readback(self):
        """Ordinary routing owns the stage review and cannot return an unchecked candidate."""
        for rejected in (False, True):
            with self.subTest(rejected=rejected), tempfile.TemporaryDirectory() as tmp:
                stage = Path(tmp)
                board = stage / "board.kicad_pcb"
                project = stage / "board.kicad_pro"
                board.write_bytes(b"baseline")
                project.write_bytes(b"rules")
                route = dict(net="A")
                before = dict(engine={"cpp_hash": "a"}, otherNets={"B": [1, 0]}, copper={},
                              padGroups=2, airwires=1, violations=[], angles=[])
                observed = {**before, "padGroups": 1, "airwires": 0}
                opened = []
                reads = []

                def open_engine(candidate, rules):
                    self.assertEqual(candidate, str(board))
                    self.assertEqual(rules, str(project))
                    opened.append(candidate)
                    return SimpleNamespace(get_net_names=lambda: {1: "A", 2: "B"},
                                           lock_net=lambda code: self.assertEqual(code, 2),
                                           get_tracks=lambda: [], close=lambda: None,
                                           save=lambda path: Path(path).write_bytes(b"baseline+A"))

                def read_board(candidate, rules, geometry, nets, *, baseline):
                    self.assertEqual(rules, project)
                    self.assertEqual(nets, ["A"])
                    self.assertFalse(baseline)
                    reads.append(candidate)
                    if candidate == board:
                        return before
                    self.assertEqual(candidate.read_bytes(), b"baseline+A")
                    return observed

                initial = {"A": (2, 1), "B": (1, 0)}
                complete = {"A": (1, 0), "B": (1, 0)}
                a, b = dict(x=0, y=0, layer=1), dict(x=3, y=0, layer=1)
                step = dict(report=dict(empty=False), plan=dict(lines=[]))
                with (
                    patch.dict(sys.modules, {
                        "pcb_world.lceda.readback": SimpleNamespace(read_board=read_board),
                        "pcb_world.engine.kicad_engine": SimpleNamespace(
                            KiCadEngine=SimpleNamespace(for_board_file=open_engine)),
                    }),
                    patch.object(multi, "_connectivity", side_effect=[
                        (initial, ()), (initial, ()), (complete, ())]),
                    patch.object(multi, "_proposals", return_value=iter([(a, b, (1,), ())])),
                    patch.object(multi, "_payload", return_value={}),
                    patch.object(multi, "_route_edge", return_value=[]),
                    patch.object(multi, "_remove_unwritable_lines"),
                    patch.object(multi, "_additive_delta", side_effect=[
                        step, dict(report=dict(empty=True))]),
                    patch.object(multi, "_check_delta"),
                    patch.object(multi, "_review_stage",
                                 side_effect=multi.RouteRejected("DRC regression") if rejected else None) as review,
                ):
                    if rejected:
                        with self.assertRaisesRegex(multi.RouteRejected, "no additive route"):
                            multi._ordinary(board, project, {}, route, stage)
                    else:
                        candidate = multi._ordinary(board, project, {}, route, stage)
                        self.assertEqual(candidate.read_bytes(), b"baseline+A")
                    review.assert_called_once_with(before, observed, {}, route)
                self.assertEqual(len(opened), 2)
                self.assertEqual(reads, [board, stage / "step-0-attempt-1.kicad_pcb"])
                self.assertEqual(board.read_bytes(), b"baseline")
