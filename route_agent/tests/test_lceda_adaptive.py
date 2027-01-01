"""Exercise iterative width and via choices without starting IPC or a solver."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.integrations.lceda import joint, multi


def geometry():
    ref = dict(referenceNet="GND", referenceLayers=[2])
    specs = dict(C=dict(**ref, role="clock", delayPsPerMm=6, maxDelayPs=30, impedanceOhm=50),
                 V=dict(**ref, role="power", voltageV=1, rippleV=.04, stepA=2,
                        bandHz=[1e4, 3e7], resistivityOhmM=1.75e-8))
    return dict(nets=["C", "V", "GND"], netRoutes=[dict(net=n) for n in "CV"],
                rules=dict(template="fixture", track_width_mm=.254, min_track_width_mm=.127, max_track_width_mm=.508),
                electricalIntent=dict(nets=specs), copper_layers=[dict(id=i) for i in (1, 2)],
                stackup=[dict(type="copper", id=i, thickness_mm=.035) for i in (1, 2)],
                zones=[dict(net="GND", layer=2, points_nm=[
                    [0, 0], [4000000, 0], [4000000, -3000000], [0, -3000000]])])


class AdaptiveTests(unittest.TestCase):
    def test_feedback_replays_only_the_required_suffix_in_frozen_order(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        board = root / "board"
        board.write_text("[]")
        geom = geometry()
        request = root / "geometry.json"
        request.write_text(json.dumps(geom))
        stages = []
        widths = []
        profiles = {}

        def ordinary(current, project, view, route, stage, *, profile=None, **kwargs):
            net = route["net"]
            self.assertIn(route, geom["netRoutes"])
            stages.append(net)
            width = (profile or {}).get("widthMm", .254) / .0254
            y = 25 if net == "C" else 80
            line = dict(net=net, layer=1, x1=10, x2=100, y1=y, y2=y, width=width)
            candidate = stage / net
            candidate.write_text(json.dumps([*json.loads(current.read_bytes()), line]))
            return candidate, dict(lines=[line], vias=[])

        def extract(base, path, mapping, nets):
            return dict(plan=dict(unit="mil", lines=json.loads(path.read_bytes()), vias=[]))

        def evaluate(plans, view):
            self.assertEqual(view, geom)
            widths.append([round(line["width"]) for line in plans[str(len(plans)-1)]["lines"]])
            profiles.setdefault("V", dict(maxVias=0))["widthMm"] = .381 if len(plans) == 1 else .508
            if len(plans) >= 2:
                profiles["C"] = dict(widthMm=.2032)
            evaluate.priority_net = "C" if len(plans) == 1 else "V"
            evaluate.route_profiles = profiles
            return {k: dict(inputDigest=joint.input_digest(plan, view), modelDigest="a"*64,
                            si=[0, 0], pdn=[0, 0], thermal=[2-int(k)]*2) for k, plan in plans.items()}

        evaluate.iterative = True
        api = SimpleNamespace(read_board=None, route_one=None, extract_delta=extract, routing_geometry=lambda g, n: g)
        with patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": api}), \
                patch.object(multi, "_ordinary", ordinary), patch.object(multi, "_MAX_BACKTRACKS", 2), \
                redirect_stdout(io.StringIO()) as log:
            final = multi.route_multi(dict(geometry=request, baseline=board, mapping=None), board,
                                      root / "rules", geom["netRoutes"], evaluate=evaluate)
        result = json.loads(log.getvalue())["jointRouting"]
        self.assertEqual(stages, list("CVVCV"))
        self.assertEqual(widths, [[10, 10], [10, 15], [8, 20]])
        self.assertEqual(result["iterations"][0]["routeProfiles"], dict(V=dict(maxVias=0, widthMm=.381)))
        self.assertEqual(result["winner"], "2")
        self.assertEqual([round(r["width"]) for r in json.loads(final.read_bytes())], [8, 20])
        self.assertEqual(board.read_text(), "[]")

    def test_old_utilization_cannot_change_appear_or_disappear(self):
        def extract(base, i, mapping, nets):
            lines = [dict(net=n, layer=1, x1=10, x2=100+i, y1=y, y2=y, width=10)
                     for n, y in zip(nets, (25, 80), strict=True)]
            return dict(plan=dict(unit="mil", lines=lines, vias=[]))

        def evaluate(plans, view):
            rows = {k: dict(inputDigest=joint.input_digest(plan, view), modelDigest="a"*64,
                            si=[0, 0], pdn=[0, 0], thermal=[0, 0]) for k, plan in plans.items()}
            if evaluate.require_limits:
                for row in rows.values():
                    row["utilization"] = dict(si=.8, pdn=.5, thermal=.6)
                if change and len(rows) > 1:
                    rows["0"]["utilization"]["si"] = .9
            evaluate.require_limits = after
            return rows

        evaluate.iterative = True
        api = SimpleNamespace(extract_delta=extract)
        prepared = dict(baseline=None, mapping=None)
        with patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": api}):
            for before, after, change in ((True, True, True), (False, True, False), (True, False, False)):
                evaluate.require_limits = before
                with self.subTest(before=before, after=after), self.assertRaisesRegex(ValueError, "utilization changed"):
                    multi._select(iter([0, 1]), prepared, geometry(), evaluate)

    def test_bad_profiles_or_frozen_chain_targets_are_rejected(self):
        geom = geometry()
        geom["netRoutes"][0]["viaChain"] = ["entry", "middle", "exit"]
        invalid = [None, [], dict(C=dict(maxVias=1)), dict(GND=dict(widthMm=.254)), dict(V={}),
                   dict(V=dict(manualLayer=15)), dict(V=dict(widthMm=None))]
        invalid += [dict(V=dict(widthMm=x)) for x in (True, 0, .1, .6, .1524001, float("nan"), float("inf"))]
        invalid += [dict(V=dict(maxVias=x)) for x in (True, -1, 1., None)]
        geom["netRoutes"].append(dict(net="GND"))
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                multi._route_profiles(SimpleNamespace(route_profiles=value), geom)
        geom["rules"].pop("template")
        with self.assertRaisesRegex(ValueError, "widthMm"):
            multi._route_profiles(SimpleNamespace(route_profiles=dict(V=dict(widthMm=.381))), geom)

    def test_width_must_be_calibrated_on_every_traversed_layer(self):
        geom = geometry()
        spec = geom["electricalIntent"]["nets"]["C"]
        spec.update(impedanceToleranceOhm=2, impedanceCalibration=[
            dict(layer=1, widthMm=.127, impedanceOhm=51), dict(layer=2, widthMm=.127, impedanceOhm=53),
            dict(layer=1, widthMm=.254, impedanceOhm=50), dict(layer=2, widthMm=.254, impedanceOhm=50)])
        choices = [(None, None, layers, (), None) for layers in ((1,), (1, 2))]
        variants = list(multi._width_choices(choices, geom, spec, .127))
        self.assertEqual([v[-1] for v in variants], [{1: .127}])
        with self.assertRaisesRegex(ValueError, "uncalibrated"):
            multi._route_profiles(SimpleNamespace(route_profiles=dict(C=dict(widthMm=.381))), geom)

    def test_set_width_after_each_start_including_the_far_side_of_a_via(self):
        events, vias = [], []
        engine = SimpleNamespace(
            start_route=lambda x, y, layer: events.append(("start", layer)) is None,
            get_current_layer=lambda: events[-1][1], get_current_net_code=lambda: 1,
            set_track_width=lambda width: events.append(("width", width)),
            get_vias=lambda: vias, is_routing=lambda: False)

        def make_via(engine, x, y, *, routing_mode):
            vias.append(SimpleNamespace(net_code=1, x_mm=x, y_mm=y, diameter_mm=.6,
                                        drill_mm=.3, top_layer=0, bottom_layer=2))
            return True, None

        action = SimpleNamespace(make_via=make_via, finish=lambda *args, **kwargs: (True, None))
        choice = (dict(x=0, y=0), None, (1, 2), ((2, 0),), None)
        a, _, path, sites, _, widths = next(multi._width_choices([choice], geometry(), {}, .381))
        with patch.dict(sys.modules, {"pcb_world.core": SimpleNamespace(action=action)}):
            transitions = multi._route_edge(engine, 1, a, path, sites, widths=widths)
        self.assertEqual(events, [("start", 1), ("width", .381), ("start", 2), ("width", .381)])
        self.assertEqual(transitions, [(2, 0, 1, 2)])

    def test_via_only_change_replays_earlier_net_even_when_priority_is_later(self):
        geom = geometry()
        calls = []

        def stage(current, project, view, route, folder, paired, tried, *, conflicts, profile=None):
            net = route["net"]
            calls.append((net, profile))
            vias = [dict(net=net)] if net == "C" and not profile else []
            return folder / net, dict(lines=[], vias=vias)

        with tempfile.TemporaryDirectory() as tmp, patch.object(multi, "_route_stage", stage):
            search = multi._search(Path(tmp), Path("base"), None, geom, geom["netRoutes"], True)
            next(search)
            search.send(("V", dict(C=dict(maxVias=0))))
            search.close()
        self.assertEqual(calls, [("C", None), ("V", None), ("C", dict(maxVias=0)), ("V", None)])

    def test_via_allowance_preserves_alternate_sites_and_excludes_longer_paths(self):
        engine = SimpleNamespace(get_net_names=lambda: {1: "V"}, close=lambda: None)
        a, b = dict(x=0, y=0, layer=1), dict(x=5, y=0, layer=2)
        c = dict(b, layer=1)
        proposals = [(a, c, (1, 2, 1), ((1, 0), (4, 0))), (a, b, (1, 2), ((2, 0),)),
                     (a, b, (1, 2), ((3, 0),)), (a, c, (1,), ())]
        with patch.dict(sys.modules, {"pcb_world.engine.kicad_engine": SimpleNamespace(
                KiCadEngine=SimpleNamespace(for_board_file=lambda *_: engine))}), \
                patch.object(multi, "_connectivity", return_value=({"V": (2, 1)}, [])), \
                patch.object(multi, "_proposals", return_value=proposals):
            for limit, sites in ((0, [()]), (1, [(), ((2, 0),), ((3, 0),)])):
                *_, choices = multi._step_choices("board", "rules", {}, "V", None, False, 20, via_budget=limit)
                self.assertEqual([row[3] for row in choices if row[4] is None], sites)

    def test_delta_checks_actual_width_and_cumulative_new_vias_per_net(self):
        profile = dict(widthMm=.381, maxVias=2)
        plan = dict(lines=[dict(net="C", width=10), dict(net="V", width=15)],
                    vias=[dict(net="C"), dict(net="V")])
        self.assertTrue(multi._matches_profile(plan, "V", profile, 1))
        self.assertFalse(multi._matches_profile(plan, "V", profile, 2))
        plan["lines"][1]["width"] -= 1 / 25400
        self.assertFalse(multi._matches_profile(plan, "V", profile))
