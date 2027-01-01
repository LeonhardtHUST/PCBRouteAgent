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
    def test_uniform_rules_bind_layer_and_new_copper_dimensions(self):
        geometry = dict(copper_layers=[dict(id=1), dict(id=2)],
                        rules=dict(routing_layers=[1, 2], track_width_mm=.1524,
                                   via_diameter_mm=.6096, via_drill_mm=.3048))
        line = dict(layer=1, width=6)
        via = dict(layers=[1, 2], diameter=24, drill=12)
        multi.check_uniform_rules(geometry, dict(lines=[line], vias=[via]))
        for change in (dict(layer=15), dict(width=6.00004)):
            with self.subTest(change=change), self.assertRaises(multi.RouteRejected):
                multi.check_uniform_rules(geometry, dict(lines=[line | change], vias=[via]))
        for change in (dict(layers=[1, 15]), dict(blindRule="unknown"), dict(diameter=25), dict(drill=11)):
            with self.subTest(change=change), self.assertRaises(multi.RouteRejected):
                multi.check_uniform_rules(geometry, dict(lines=[line], vias=[via | change]))
        # 6.0001 mil maps to 152403 nm, serialized by World as 6.00012 mil.
        geometry["rules"]["track_width_mm"] = 6.0001 * .0254
        multi.check_uniform_rules(geometry, dict(lines=[dict(line, width=6.00012)], vias=[]))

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

    def test_native_collinear_join_preserves_existing_lines(self):
        def line(x1, y1, x2, y2, **overrides):
            return dict(net="+5V", layer="F.Cu", width=0.254,
                        startX=x1, startY=y1, endX=x2, endY=y2) | overrides

        old = line(50, 51, 29, 51)
        for join in (line(28, 51, 29, 51), line(29, 51, 28, 51)):
            with self.subTest(join=join), self.assertRaisesRegex(multi.RouteRejected, "protected copper"):
                multi._check_native_line_joins([old], [old, join])
        for join in (
            line(28, 52, 29, 51),
            line(28, 51, 29, 51, width=0.3),
            line(28, 51, 29, 51, layer="B.Cu"),
            line(28, 51, 29, 51, net="B"),
            line(27, 51, 28, 51),
        ):
            with self.subTest(join=join):
                multi._check_native_line_joins([old], [old, join])
        multi._check_native_line_joins([old], [old])

    def test_cluster_alternative_uses_verified_pad_center_and_authorized_layer(self):
        geometry = dict(copper_layers=[dict(id=n) for n in (1, 15, 16, 2)],
                        rules=dict(routing_layers=[1, 16, 2]))
        layers = {0: 1, 4: 2, 6: 3, 2: 4}
        edge = SimpleNamespace(x1_mm=1, y1_mm=2, layer1=6, x2_mm=2.000025,
                               y2_mm=3.000025, layer2=-2, net_code=1)
        left = [(1, 2, 3), (1, 1.5, 3)]
        right = [(2, 3, i) for i in range(1, 5)]
        queries = {(1, 2, 3): left}
        queries.update({(edge.x2_mm, edge.y2_mm, i): right for i in (1, 3, 4)})
        engine = SimpleNamespace(
            layer_map=SimpleNamespace(board_to_human=layers.__getitem__),
            get_tracks=lambda: [SimpleNamespace(net_code=1, layer=6, x1_mm=1, y1_mm=2,
                                                 x2_mm=1, y2_mm=1.5)],
            get_vias=lambda: [],
            get_pads=lambda: [SimpleNamespace(net_code=1, pad_type="thru_hole", width_mm=1,
                                               height_mm=1, layer=-2, x_mm=2, y_mm=3)],
            get_connected_points=lambda x, y, layer: queries.get((x, y, layer), []))
        with patch.object(multi, "_landing_options", return_value=((),)):
            proposals = list(multi._cluster_proposals(engine, geometry, 1, [edge],
                                                       manual=16, already_used=False))
            self.assertTrue(proposals)
            a, b, path, _ = proposals[0]
            self.assertEqual((a["x"], a["y"], a["layer"]), (1, 2, 3))
            self.assertEqual((b["x"], b["y"], b["layer"]), (2, 3, 3))
            self.assertEqual(path, (3,))
            self.assertEqual(b["width"], 1)
            for start, finish, path, _ in proposals:
                self.assertTrue({start["layer"], finish["layer"], *path} <= {1, 3, 4})
                self.assertIn(3, path)
                self.assertNotEqual((finish["x"], finish["y"]), (edge.x2_mm, edge.y2_mm))
            for points in queries.values():
                points.reverse()
            self.assertEqual(proposals, list(multi._cluster_proposals(engine, geometry, 1, [edge],
                                                                      manual=16, already_used=False)))
            # A lookup that includes an anchor not on the target copper or
            # a point shared with the other cluster is not a trusted bridge.
            for bad in ([(9, 9, 4)], [(1, 2, 3), *right]):
                for i in (1, 3, 4):
                    queries[edge.x2_mm, edge.y2_mm, i] = bad
                self.assertEqual(list(multi._cluster_proposals(engine, geometry, 1, [edge],
                                                               manual=16, already_used=False)), [])

    def test_fallback_is_lazy_bounded_and_rejects_reopened_drift(self):
        a = dict(x=0, y=0, layer=1)
        b = dict(x=3, y=0, layer=1)
        c = dict(x=3, y=2, layer=1)
        original = (a, b, (1,), ())
        alternate = (a, c, (1,), ())
        engine = SimpleNamespace(get_net_names=lambda: {1: "A"}, close=lambda: None)
        before = {"A": (2, 1)}
        edges = [SimpleNamespace(net_code=1)]
        with (
            patch.dict(sys.modules, {"pcb_world.engine.kicad_engine": SimpleNamespace(
                KiCadEngine=SimpleNamespace(for_board_file=lambda *_: engine))}),
            patch.object(multi, "_connectivity", return_value=(before, edges)) as read,
            patch.object(multi, "_cluster_proposals", return_value=iter([original, alternate, alternate])) as search,
        ):
            choices = multi._fallback_choices(Path("board"), Path("rules"), {}, 1, {1: "A"},
                                               before, edges, [original],
                                               manual=None, already_used=False, budget=1)
            read.assert_not_called()
            search.assert_not_called()
            self.assertEqual(list(choices), [(*alternate, c)])
            read.assert_called_once()
            search.assert_called_once()
            read.return_value = ({"A": (1, 0)}, edges)
            with self.assertRaisesRegex(multi.RouteRejected, "connectivity changed"):
                list(multi._fallback_choices(Path("board"), Path("rules"), {}, 1, {1: "A"},
                                             before, edges, [original],
                                             manual=None, already_used=False, budget=1))
            self.assertEqual(list(multi._fallback_choices(Path("board"), Path("rules"), {}, 1, {1: "A"},
                                                         before, edges, [original],
                                                         manual=None, already_used=False, budget=0)), [])

    def test_cluster_via_anchors_only_use_the_proven_physical_span(self):
        layers = {0: 1, 4: 2, 6: 3, 2: 4}
        engine = SimpleNamespace(
            layer_map=SimpleNamespace(board_to_human=layers.__getitem__),
            get_tracks=lambda: [],
            get_pads=lambda: [],
            get_vias=lambda: [
                SimpleNamespace(net_code=1, top_layer=4, bottom_layer=6, x_mm=1, y_mm=2),
                SimpleNamespace(net_code=2, top_layer=0, bottom_layer=2, x_mm=3, y_mm=4),
            ])
        anchors = multi._target_anchors(engine, 1, 4)
        self.assertEqual(set(anchors), {(1000000, 2000000, 2), (1000000, 2000000, 3)})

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
        with patch.dict(sys.modules, {
            "pcb_world.lceda": SimpleNamespace(),
            "pcb_world.lceda.effective_rules": SimpleNamespace(verify_plan_rules=lambda rules, plan: None),
        }):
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
            "pcb_world.lceda": SimpleNamespace(),
            "pcb_world.lceda.agent": SimpleNamespace(routing_geometry=routing_geometry),
            "pcb_world.lceda.readback": SimpleNamespace(read_board=read_board),
            "pcb_world.lceda.route_signal": SimpleNamespace(route_one=route_one),
        }))
        self.enterContext(patch.object(multi, "_review_stage", side_effect=self.review))
        self.enterContext(patch.object(multi, "_ordinary", side_effect=self.ordinary))

    def ordinary(self, board, project, geometry, route, stage, *, paired=None, tried=None, conflicts=()):
        self.assertFalse(conflicts)
        self.assertEqual(board.read_bytes(), b"baseline+A")
        self.assertEqual(project, self.project)
        self.assertEqual(geometry, dict(target="B"))
        self.stages.append(route["net"])
        candidate = stage / "step-0.kicad_pcb"
        candidate.write_bytes(board.read_bytes() + b"+B")
        return candidate, {}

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
        for rejected, ranked, retry, drift in (
            (False, False, False, False), (True, False, False, False),
            (False, True, False, False), (False, False, True, False), (False, True, False, True),
        ):
            twice = rejected or ranked or retry
            with self.subTest(rejected=rejected, ranked=ranked, retry=retry), tempfile.TemporaryDirectory() as tmp:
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
                    if drift and len(reads) == 3:
                        return dict(observed, engine={"cpp_hash": "changed"})
                    return observed

                initial = {"A": (2, 1), "B": (1, 0)}
                complete = {"A": (1, 0), "B": (1, 0)}
                a, b = dict(x=0, y=0, layer=1), dict(x=3, y=0, layer=1)
                step = dict(report=dict(empty=False), plan=dict(lines=[]))
                with (
                    patch.dict(sys.modules, {
                        "pcb_world.lceda": SimpleNamespace(),
                        "pcb_world.lceda.readback": SimpleNamespace(read_board=read_board),
                        "pcb_world.engine.kicad_engine": SimpleNamespace(
                            KiCadEngine=SimpleNamespace(for_board_file=open_engine)),
                    }),
                    patch.object(multi, "_connectivity", side_effect=[
                        (initial, ()), (initial, ()), (complete, ()),
                        *(((initial, ()), (complete, ())) if twice else ())]),
                    patch.object(multi, "_proposals", return_value=iter([(a, b, (1,), ())])),
                    patch.object(multi, "_payload", return_value={}),
                    patch.object(multi, "_route_edge", return_value=[]) as edge,
                    patch.object(multi, "_remove_unwritable_lines"),
                    patch.object(multi, "_additive_delta", side_effect=[
                        step, dict(report=dict(empty=True))] * (2 if twice else 1)),
                    patch.object(multi, "_check_delta"),
                    patch.object(multi, "layout_score", side_effect=[dict(cost=7), dict(cost=3)]) as score,
                    patch.object(multi, "_review_stage",
                                 side_effect=multi.RouteRejected("DRC regression") if rejected else None) as review,
                ):
                    if rejected:
                        with self.assertRaisesRegex(multi.RouteRejected, "no additive route"):
                            multi._ordinary(board, project, dict(copper_layers=[dict(id=1)]), route, stage)
                    else:
                        geometry = {"electricalIntent": {"nets": {"A": {"mate": "B"}}}} if ranked else {}
                        first, second = [dict(lines=[dict(net="A", layer=k, width=6, x1=0, y1=0, x2=3, y2=0)],
                                              vias=[]) for k in (1, 2)]
                        review.side_effect = [first, second]
                        paired = {"B": [{"net": "B"}]}
                        tried = {multi._route_signature(first)} if retry else set()
                        if drift:
                            with self.assertRaisesRegex(multi.RouteRejected, "changed on reopen"):
                                multi._ordinary(board, project, geometry, route, stage, paired=paired, tried=tried)
                            self.assertEqual(tried, set())
                            continue
                        candidate, _ = multi._ordinary(board, project, geometry, route, stage, paired=paired, tried=tried)
                        self.assertIn(multi._route_signature(second if twice else first), tried)
                        if ranked:
                            self.assertEqual(score.call_args.args[0]["lines"], paired["A"] + paired["B"])
                        if twice:
                            self.assertEqual(candidate.name, "step-0-attempt-2.kicad_pcb")
                        self.assertEqual(candidate.read_bytes(), b"baseline+A")
                    if twice:
                        self.assertEqual(review.call_count, 2)
                        self.assertEqual(edge.call_args.args[-1], b)
                    else:
                        review.assert_called_once_with(before, observed, {}, route)
                        self.assertIsNone(edge.call_args.args[-1])
                self.assertEqual(len(opened), 3 if twice else 2)
                expected_reads = [board, stage / "step-0-attempt-1.kicad_pcb"]
                if twice:
                    expected_reads.append(stage / "step-0-attempt-2.kicad_pcb")
                self.assertEqual(reads, expected_reads)
                self.assertEqual(board.read_bytes(), b"baseline")

    def test_dead_end_on_three_pad_net_can_replace_first_edge(self):
        stage = Path(self.enterContext(tempfile.TemporaryDirectory()))
        board = stage / "input.kicad_pcb"
        board.write_text("")
        names = {1: "A"}
        attempts = []

        def open_engine(path, project):
            engine = SimpleNamespace(get_net_names=lambda: names, get_tracks=list, close=lambda: None,
                                     state=Path(path).read_text())
            engine.save = lambda output: Path(output).write_text(engine.state)
            return engine

        def edge(engine, code, a, path, *args, **kwargs):
            attempts.append((engine.state, path))
            engine.state += str(path[0])
            return []

        def options(current, project, geometry, target, manual, used, remaining):
            state = current.read_text()
            self.assertEqual(used, state == "1")
            choices = {"": [1, 2], "1": [], "2": [1]}[state]
            return names, 1, [], [(dict(layer=i), dict(layer=i), (i,), (), None) for i in choices]

        def read(current, *args, **kwargs):
            n = len(current.read_text())
            return dict(copper=current.read_text(), engine=1, angles=[], otherNets={}, airwires=2-n, padGroups=3-n)

        def delta(old, new, *args):
            return dict(report=dict(empty=old == new), plan=dict(lines=[dict(layer=int(new[-1]))]))

        with (
            patch.dict(sys.modules, {
                "pcb_world.engine.kicad_engine": SimpleNamespace(KiCadEngine=SimpleNamespace(for_board_file=open_engine)),
                "route_agent.integrations.lceda.world_api": SimpleNamespace(read_board=read),
            }),
            patch.object(multi, "_step_choices", options),
            patch.object(multi, "_route_edge", edge),
            patch.object(multi, "_connectivity", lambda e: ({"A": (3-len(e.state), 2-len(e.state))}, [])),
            patch.object(multi, "_payload", lambda e, g: e.state),
            patch.object(multi, "_remove_unwritable_lines"),
            patch.object(multi, "_additive_delta", delta),
            patch.object(multi, "_check_delta"),
            patch.object(multi, "_review_stage", return_value={"lines": [], "vias": []}) as review,
        ):
            path, _ = multi._ordinary(board, None, {}, dict(net="A", manualLayer=1), stage)
        self.assertEqual(attempts, [("", (1,)), ("", (2,)), ("2", (1,))])
        self.assertEqual(path.read_text(), "21")
        self.assertEqual(board.read_text(), "")
        review.assert_called_once()
