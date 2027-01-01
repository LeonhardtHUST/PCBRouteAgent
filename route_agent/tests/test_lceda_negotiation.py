"""Deterministic multi-net conflicts on private, independently reopened boards."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from shapely import LineString

from route_agent.integrations.lceda import multi


def trace(net, layer, x, y=100):
    return dict(net=net, layer=layer, width=10, x1=x, y1=0, x2=x, y2=y)


class NegotiationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.board = self.root / "board.kicad_pcb"
        self.base = [trace("GND", 1, -200)]
        self.board.write_text(json.dumps(self.base))
        self.final = self.root / "routed.kicad_pcb"
        self.routes = [dict(net=n) for n in "ABC"]
        self.geometry = self.root / "board.geometry.json"
        self.geometry.write_text(json.dumps(dict(
            netRoutes=self.routes, copper_layers=[dict(id=1), dict(id=2)],
            rules=dict(track_width_mm=.254, safe_clearance_mm=.127, routing_layers=[1, 2]))))
        self.names = {1: "A", 2: "B", 3: "C", 4: "GND"}
        self.crossing = dict(net="C", layer=1, width=10, x1=0, y1=50, x2=100, y2=50)
        self.calls = []
        self.drift = False

        def opened(path, project):
            e = SimpleNamespace(lines=json.loads(Path(path).read_bytes()), get_net_names=lambda: self.names,
                                lock_net=lambda code: None, get_tracks=list, close=lambda: None)
            e.save = lambda out: Path(out).write_text(json.dumps(e.lines))
            return e

        def connectivity(e):
            done = {r["net"] for r in e.lines}
            return {n: (1, 0) if n in done else (2, 1) for n in self.names.values()}, []

        def read(path, project, view, nets, *, baseline):
            e = opened(path, project)
            state, _ = connectivity(e)
            groups, wires = state.pop(nets[0])
            changed = self.drift and [line["layer"] for line in e.lines] == [1, 2, 2]
            return dict(copper=e.lines, engine=int(changed), angles=[], violations=[],
                        otherNets=state, padGroups=groups, airwires=wires)

        def delta(old, new, net, view):
            self.assertEqual(new[:len(old)], old)
            self.assertTrue(all(line["net"] == net for line in new[len(old):]))
            return dict(report=dict(empty=old == new), plan=dict(lines=new[len(old):], vias=[]))

        def choices(current, project, view, target, manual, used, remaining):
            self.calls.append(target)
            code, = [k for k, name in self.names.items() if name == target]
            r = self.crossing if target == "C" else trace(target, 1, 30 * code)
            layers = [1] if target == "C" else [1, 2]
            proposals = [(dict(x=r["x1"]*.0254, y=-r["y1"]*.0254, layer=layer),
                          dict(x=r["x2"]*.0254, y=-r["y2"]*.0254, layer=layer),
                          (layer,), ()) for layer in layers]
            return self.names, code, proposals, ((*row, None) for row in proposals)

        def route(e, code, a, path, *args, **kwargs):
            if code == 3:
                if any(r["layer"] == 1 for r in e.lines[1:]):
                    raise multi.RouteRejected("crossing occupied")
                e.lines.append(self.crossing)
            else:
                e.lines.append(trace(self.names[code], path[0], 30 * code))

        self.enterContext(patch.dict(sys.modules, {
            "pcb_world.engine.kicad_engine": SimpleNamespace(KiCadEngine=SimpleNamespace(for_board_file=opened)),
            "route_agent.integrations.lceda.world_api": SimpleNamespace(
                read_board=read, route_one=None, verify_plan_rules=None, routing_geometry=lambda g, n: g),
        }))
        for name, func in dict(_step_choices=choices, _route_edge=route, _connectivity=connectivity,
                               _payload=lambda e, g: e.lines.copy(), _remove_unwritable_lines=lambda *args: None,
                               _additive_delta=delta).items():
            self.enterContext(patch.object(multi, name, func))

    def solve(self, retries):
        with patch.object(multi, "_MAX_BACKTRACKS", retries):
            return multi.route_multi(dict(geometry=str(self.geometry)), self.board, self.root / "rules", self.routes)

    def tearDown(self):
        self.assertEqual(json.loads(self.board.read_bytes()), self.base)
        self.assertFalse(list(self.root.glob("multinet-*")))

    def test_suffix_replay_avoids_reintroducing_a_second_blocker(self):
        result = json.loads(self.solve(2).read_bytes())
        self.assertEqual(self.calls, list("ABCBCABC"))
        self.assertEqual(result, [*self.base, trace("A", 2, 30), trace("B", 2, 60), self.crossing])

    def test_without_history_same_budget_reintroduces_first_route(self):
        with patch.object(multi, "_pressure", return_value=0), self.assertRaisesRegex(multi.SearchExhausted, "C"):
            self.solve(2)
        self.assertEqual(self.calls, list("ABCBCABC"))
        self.assertFalse(self.final.exists())

    def test_pressure_can_never_veto_the_only_reviewed_alternative(self):
        with patch.object(multi, "_pressure", return_value=1):
            result = json.loads(self.solve(3).read_bytes())
        self.assertEqual(result, [*self.base, trace("A", 2, 30), trace("B", 2, 60), self.crossing])

    def test_budget_does_not_expand_when_both_nets_need_replacement(self):
        with self.assertRaisesRegex(multi.SearchExhausted, "C"):
            self.solve(1)
        self.assertEqual(self.calls, list("ABCBC"))
        self.assertFalse(self.final.exists())

    def test_alternative_drift_aborts_even_with_a_valid_fallback(self):
        self.drift = True
        with self.assertRaisesRegex(multi.RouteRejected, "changed on reopen"):
            self.solve(16)
        self.assertEqual(self.calls, list("ABCBCAB"))
        self.assertFalse(self.final.exists())


class FairnessTests(unittest.TestCase):
    def test_two_corridor_blocker_does_not_starve_single_corridor_blocker(self):
        routes = [dict(net=n) for n in "ABC"]
        geom = dict(copper_layers=[dict(id=1)], rules=dict(track_width_mm=.254, safe_clearance_mm=.127))
        corridors = [(LineString([(0, y), (100, y)]), {1}) for y in (20, 80)]
        calls = []

        def solve(board, project, geometry, route, stage, paired, seen, *, conflicts):
            net = route["net"]
            calls.append(net)
            if net == "C":
                if board.name == "B1":
                    raise multi.SearchExhausted("blocked C", corridors)
                return stage / net, {}
            attempt = len(seen) + 1
            seen.add(attempt)
            if net == "A":
                line = trace(net, 1, 20 + attempt)
            else:
                line = trace(net, 1, 55 if attempt == 1 else 150, 35)
                if attempt == 2:
                    self.assertEqual(conflicts, [corridors[0], corridors[0]])
            return stage / f"{net}{attempt}", dict(lines=[line], vias=[])

        with tempfile.TemporaryDirectory() as tmp, patch.object(multi, "_route_stage", solve), \
                patch.object(multi, "_MAX_BACKTRACKS", 2):
            self.assertEqual(next(multi._search(Path(tmp), Path("in"), None, geom, routes, False)).name, "C")
        self.assertEqual(calls, list("ABCABCBC"))
