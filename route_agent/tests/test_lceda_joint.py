"""Joint comparisons use one reviewed addition per board and preserve uncertainty."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from route_agent.integrations.lceda import multi
from route_agent.integrations.lceda.joint import choose, input_digest, power_retry


class JointTests(unittest.TestCase):
    def setUp(self):
        ref = dict(referenceNet="GND", referenceLayers=[2])
        clock = dict(**ref, role="clock", delayPsPerMm=6, maxDelayPs=30, impedanceOhm=50)
        power = dict(**ref, role="power", voltageV=1, rippleV=.04, stepA=2,
                     bandHz=[1e4, 3e7], resistivityOhmM=1.75e-8)
        self.specs = {"C": clock, "V": power}
        self.geom = dict(nets=["C", "V", "GND"], netRoutes=[dict(net="C"), dict(net="V")],
                         electricalIntent=dict(nets=self.specs), copper_layers=[dict(id=i) for i in (1, 2)],
                         stackup=[dict(type="copper", id=i, thickness_mm=.035) for i in (1, 2)],
                         zones=[dict(net="GND", layer=2, points_nm=[
                             [0, 0], [4000000, 0], [4000000, -3000000], [0, -3000000]])])
        self.plan = dict(unit="mil", lines=[dict(net=n, layer=1, width=10, x1=10, x2=110, y1=y, y2=y)
                                            for n, y in (("C", 20), ("V", 80))], vias=[])

    def variant(self, length, width):
        plan = deepcopy(self.plan)
        plan["lines"][0]["x2"] = 10 + length
        plan["lines"][1]["width"] = width
        return plan

    def test_one_compromise_for_the_whole_board(self):
        plans = dict(clock=self.variant(50, 5), rail=self.variant(150, 20), middle=self.plan,
                     dominated=self.variant(120, 8))
        result = choose(plans, self.geom)
        self.assertEqual(result["winner"], "middle")
        self.assertEqual(result["frontier"], ["clock", "middle", "rail"])
        self.assertAlmostEqual(result["costs"]["middle"]["delayRatio"], 15.24 / 30)
        self.assertAlmostEqual(result["costs"]["middle"]["traceResistanceRatio"], .005 / .02)
        self.assertAlmostEqual(result["costs"]["rail"]["uncoveredMm"], 150 * .0254)
        self.assertEqual(result["mode"], "estimate")
        self.assertFalse(result["simulation"])
        self.assertIsNone(result["productAcceptance"])
        self.assertEqual(result["inputDigests"]["middle"], input_digest(self.plan, self.geom))
        self.assertEqual(choose(dict(reversed(plans.items())), self.geom), result)

    def test_worst_leg_and_skew_use_complete_differential_pair(self):
        pair = dict(self.specs["C"], role="differential", maxSkewPs=10)
        self.specs.update(C=dict(pair, mate="N"), N=dict(pair, mate="C"))
        self.geom["nets"].append("N")
        self.geom["netRoutes"].append(dict(net="N"))
        with self.assertRaisesRegex(ValueError, "complete"):
            choose({"partial": self.plan}, self.geom)
        self.plan["lines"].append(dict(self.plan["lines"][0], net="N", x2=135, y1=40, y2=40))
        costs = choose({"pair": self.plan}, self.geom)["costs"]["pair"]
        self.assertAlmostEqual(costs["delayRatio"], 125 * .0254 * 6 / 30)
        self.assertAlmostEqual(costs["skewRatio"], 25 * .0254 * 6 / 10)

    def test_reject_incomplete_or_invalid_copper_before_evaluation(self):
        evaluate = Mock()
        for edit in (dict(width=0), dict(width=float("nan")), dict(layer=True), dict(layer=3),
                     dict(net="GND"), dict(x2=10), dict(x1=float("inf"))):
            plan = deepcopy(self.plan)
            plan["lines"][1].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                choose({"a": self.plan, "b": plan}, self.geom, evaluate=evaluate)
        for edit in (dict(stackup=[]), dict(stackup=self.geom["stackup"][::-1]), dict(zones=[]),
                     dict(electricalIntent={"nets": {"V": self.specs["V"]}}),
                     dict(netRoutes=self.geom["netRoutes"] + [dict(net="GND")])):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                choose({"a": self.plan}, self.geom | edit, evaluate=evaluate)
        self.geom["stackup"][0]["thickness_mm"] = -1
        with self.assertRaises(ValueError):
            choose({"a": self.plan}, self.geom, evaluate=evaluate)
        evaluate.assert_not_called()

    def test_full_digest_covers_non_electrical_targets_and_vias(self):
        self.geom["nets"].append("AUX")
        self.geom["netRoutes"].append(dict(net="AUX"))
        self.plan["lines"].append(dict(self.plan["lines"][0], net="AUX", y1=50, y2=50))
        via = dict(net="AUX", layers=[1, 2], x=110, y=50, drill=10, diameter=20)
        self.plan["vias"].append(via)
        plans = dict(a=self.plan)
        rows = self.feedback(plans, self.geom)
        self.assertEqual(choose(plans, self.geom)["costs"]["a"]["vias"], 1)
        via["x"] += 1
        with self.assertRaisesRegex(ValueError, "unbound"):
            choose(plans, self.geom, evaluate=lambda *_: rows)
        via["layers"] = [1, 3]
        with self.assertRaisesRegex(ValueError, "invalid added via"):
            choose(plans, self.geom)

    def feedback(self, plans, geom):
        return {k: dict(inputDigest=input_digest(plan, geom), modelDigest="a" * 64,
                        si=[.7, .8] if k == "a" else [.4, .5], pdn=[.6, .8] if k == "a" else [.3, .4],
                        evidence=dict(refinements=1)) for k, plan in plans.items()}

    def test_joint_power_trial_counts_only_target_holes(self):
        plan = self.variant(100, 10)
        plan["vias"] = [dict(net=n) for n in ("V", "V", "C")]
        rules = dict(min_track_width_mm=.127, max_track_width_mm=.7)
        self.assertEqual(power_retry(plan, rules, "V", pdn=1, thermal=1), dict(widthMm=.254, maxVias=2))
        self.assertEqual(power_retry(plan, rules, "V", pdn=1.05, thermal=1.1), dict(widthMm=.3048, maxVias=1))
        self.assertEqual(power_retry(plan, rules, "V", pdn=3, thermal=1), dict(widthMm=.7, maxVias=1))
        for invalid in (-1, True, float("inf")):
            with self.assertRaisesRegex(ValueError, "budget ratio"):
                power_retry(plan, rules, "V", pdn=invalid, thermal=1)
        with self.assertRaisesRegex(ValueError, "trace width"):
            power_retry(plan, rules, "missing", pdn=.8, thermal=1)

    def test_absolute_limits_precede_relative_dominance(self):
        plans = dict(a=self.plan, b=self.variant(120, 8))
        rows = self.feedback(plans, self.geom)
        for row in rows.values():
            row.update(thermal=[.2, .2], utilization=dict(si=1, pdn=1, thermal=1))

        def evaluate(*_):
            return rows

        evaluate.iterative = evaluate.require_limits = True
        self.assertEqual(choose(plans, self.geom, evaluate=evaluate)["winner"], "b")
        rows["b"]["utilization"]["thermal"] = 1.00001
        result = choose(plans, self.geom, evaluate=evaluate)
        self.assertEqual(result["winner"], "a")
        self.assertEqual(result["rejected"], {"b": ["thermal"]})
        rows["a"]["utilization"]["pdn"] = 1.1
        result = choose(plans, self.geom, evaluate=evaluate)
        self.assertIsNone(result["winner"])
        self.assertEqual(result["reason"], "no_feasible_plan")
        self.assertEqual(result["frontier"], [])
        for invalid in (None, {}, dict(si=True, pdn=0, thermal=0), dict(si=1, thermal=0, pdn=-1)):
            rows["b"]["utilization"] = invalid
            with self.assertRaisesRegex(ValueError, "utilization"):
                choose(plans, self.geom, evaluate=evaluate)
        rows["b"].pop("utilization")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            choose(plans, self.geom, evaluate=evaluate)

    def test_batch_feedback_can_reverse_estimate_and_preserves_evidence(self):
        plans = dict(a=self.plan, b=self.variant(120, 8))
        self.assertEqual(choose(plans, self.geom)["winner"], "a")
        evaluate = Mock(side_effect=self.feedback)
        result = choose(plans, self.geom, evaluate=evaluate)
        evaluate.assert_called_once_with(plans, self.geom)
        self.assertIsNot(evaluate.call_args.args[0]["a"], self.plan)
        self.assertIsNot(evaluate.call_args.args[1]["zones"], self.geom["zones"])
        self.assertEqual(result["mode"], "feedback")
        self.assertEqual(result["winner"], "b")
        self.assertEqual(result["frontier"], ["b"])
        self.assertEqual(result["evidence"], self.feedback(plans, self.geom))
        self.assertIsNone(result["hostAcceptance"])
        self.assertIsNone(result["productAcceptance"])
        json.dumps(result, allow_nan=False)

    def test_no_tiebreaker_or_proxy_fallback_for_unresolved_feedback(self):
        plans = dict(a=self.plan, b=self.variant(120, 8))
        for si in (None, [.4, .75], [.8, .9], [.9, 1.]):
            rows = self.feedback(plans, self.geom)
            rows["b"]["si"] = si
            with self.subTest(si=si):
                result = choose(plans, self.geom, evaluate=lambda *_: rows)
                self.assertIsNone(result["winner"])
                self.assertEqual(result["frontier"], ["a", "b"])
                self.assertEqual(result["evidence"]["b"]["si"], si)

    def test_callback_failure_is_never_retried_or_replaced_by_estimates(self):
        with self.assertRaisesRegex(ValueError, "callback"):
            choose({"a": self.plan}, self.geom, evaluate={"command": "ignored"})
        evaluate = Mock(side_effect=TimeoutError("unknown job state"))
        with self.assertRaises(TimeoutError):
            choose({"a": self.plan}, self.geom, evaluate=evaluate)
        evaluate.assert_called_once()

    def test_bad_or_stale_feedback_is_fatal(self):
        plans = dict(a=self.plan, b=self.variant(120, 8))
        original = self.feedback(plans, self.geom)
        stale = input_digest(plans["b"], dict(self.geom, lines=[dict(net="GND")]))
        for change in (dict(modelDigest="b" * 64), dict(modelDigest=""), dict(inputDigest=stale),
                       dict(inputDigest=original["a"]["inputDigest"]), dict(si=[-1, 1]), dict(pdn=[.3]),
                       dict(pdn=[False, .2]), dict(si=[.8, .7]), dict(pdn=[.5, float("inf")]),
                       dict(evidence=dict(temperature=float("nan")))):
            rows = deepcopy(original)
            rows["b"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                choose(plans, self.geom, evaluate=lambda *_: rows)
        for field in ("inputDigest", "modelDigest", "pdn", "si"):
            rows = deepcopy(original)
            rows["a"].pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                choose(plans, self.geom, evaluate=lambda *_: rows)
        for rows in ({"a": original["a"]}, dict(original, extra=original["a"])):
            with self.assertRaises(ValueError):
                choose(plans, self.geom, evaluate=lambda *_: rows)

    def iterative_search(self, evaluate, *, retries=2):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        board = root / "base.kicad_pcb"
        board.write_text("[]")
        self.final = root / "routed.kicad_pcb"
        geometry = root / "geometry.json"
        geometry.write_text(json.dumps(self.geom))
        prepared = dict(geometry=geometry, baseline="base", mapping="mapping")
        self.stages = []

        def route_stage(current, project, geometry, route, stage, paired, seen, *, conflicts):
            net = route["net"]
            self.stages.append(net)
            line = next(r for r in self.plan["lines"] if r["net"] == net)
            line = dict(line, x2=line["x2"] + len(seen))
            seen.add(line["x2"])
            path = stage / net
            path.write_text(json.dumps([*json.loads(current.read_bytes()), line]))
            return path, dict(lines=[line], vias=[])

        def extract(baseline, path, mapping, nets):
            return dict(plan=dict(unit="mil", lines=json.loads(path.read_bytes()), vias=[]))

        evaluate.iterative = True
        api = SimpleNamespace(extract_delta=extract)
        with patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": api}), \
                patch.object(multi, "_route_stage", route_stage), patch.object(multi, "_MAX_BACKTRACKS", retries), \
                redirect_stdout(io.StringIO()) as log:
            multi.route_multi(prepared, board, root / "rules", self.geom["netRoutes"], evaluate=evaluate)
        return json.loads(log.getvalue())["jointRouting"]

    def test_iterative_priority_changes_replay_and_thermal_breaks_tie(self):
        calls = []

        def evaluate(plans, geometry):
            calls.append((list(plans), self.stages.copy()))
            evaluate.priority_net = "C"
            self.assertEqual(geometry, self.geom)
            self.assertEqual(plans["0"], self.plan)
            rows = self.feedback(plans, geometry)
            for key, row in rows.items():
                row.update(si=[1, 1], pdn=[1, 1], thermal=[len(plans) - 1 - int(key)] * 2)
            plans["0"].clear()
            geometry.clear()
            return rows

        result = self.iterative_search(evaluate)
        # A persistent clock hint wins the first tie. The rail still gets a turn.
        self.assertEqual(calls, [(["0"], list("CV")), (["0", "1"], list("CVCV")),
                                 (["0", "1", "2"], list("CVCVV"))])
        self.assertEqual([r["costs"]["0"]["thermal"] for r in result["iterations"]], [0, 1, 2])
        self.assertEqual(result["winner"], "2")
        self.assertEqual(result["evidence"]["2"]["evidence"], dict(refinements=1))
        self.assertEqual([r["x2"] for r in json.loads(self.final.read_bytes())], [110, 111])

    def test_iterative_duplicate_paths_preserve_hint_and_completion_budget(self):
        def search(directory, *args):
            for i in range(4):
                path = directory / str(i)
                path.write_text(json.dumps(self.variant(100 + i, 10)["lines"]))
                if i < 3:
                    self.assertEqual((yield path), "V")
                    self.assertEqual((yield path), "V")
                else:
                    yield path
            self.fail("exceeded completion budget")

        calls = []

        def evaluate(plans, geometry):
            calls.append(len(plans))
            evaluate.priority_net = "V"
            return {key: dict(row, si=[0, 0], pdn=[0, 0], thermal=[int(key)] * 2)
                    for key, row in self.feedback(plans, geometry).items()}

        with patch.object(multi, "_search", search):
            result = self.iterative_search(evaluate)
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(result["winner"], "0")

    def test_iterative_contradiction_or_uncertainty_blocks_publication(self):
        def evaluate(plans, geometry):
            rows = self.feedback(plans, geometry)
            rows["0"].update(si=[1, 1], pdn=[1, 1], thermal=[0, 0])
            if "1" in rows:
                rows["1"]["thermal"] = thermal
            return rows

        for thermal in ([1, 1], None, [0, 1]):
            with self.subTest(thermal=thermal), self.assertRaisesRegex(multi.RouteRejected, "inconclusive"):
                self.iterative_search(evaluate, retries=1)
            self.assertEqual(self.stages, list("CVV"))
            self.assertFalse(self.final.exists())

    def test_iterative_rejects_bad_feedback_before_next_replay(self):
        def evaluate(plans, geometry):
            rows = self.feedback(plans, geometry)
            for row in rows.values():
                row["thermal"] = [1, 1]
            if len(plans) == 2:
                edit(rows)
            return rows

        def exhausted(rows):
            raise multi.SearchExhausted("callback failed")

        def switch_model(rows):
            for row in rows.values():
                row["modelDigest"] = "b" * 64

        for edit, error in (
            (lambda rows: rows["0"].pop("thermal"), "incomplete"),
            (lambda rows: rows["1"].update(thermal=[2, 1]), "invalid thermal"),
            (lambda rows: rows["0"].update(inputDigest="b"*64), "unbound"),
            (lambda rows: rows.pop("0"), "missing"),
            (switch_model, "model changed"),
            (exhausted, "callback failed"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.iterative_search(evaluate)
            self.assertEqual(self.stages, list("CVV"))
            self.assertFalse(self.final.exists())

        for target in ("GND", "unknown", False, ["C"]):
            evaluate.priority_net = target
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "priority net"):
                self.iterative_search(evaluate)
            self.assertEqual(self.stages, list("CV"))
            self.assertFalse(self.final.exists())

    def test_publish_only_a_bound_completion_and_propagate_integrity_failures(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        board = root / "base.kicad_pcb"
        board.write_bytes(b"base")
        geometry = root / "geometry.json"
        geometry.write_text(json.dumps(self.geom))
        prepared = dict(geometry=geometry, baseline="base", mapping="mapping")
        candidates = dict(a=self.plan, b=self.variant(120, 8))

        def extract(baseline, path, mapping, nets):
            self.assertEqual(nets, ["C", "V"])
            return dict(plan=candidates[path.name])

        api = SimpleNamespace(extract_delta=extract)
        self.enterContext(patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": api}))

        def search(directory, *args):
            for key in candidates:
                path = directory / key
                path.write_bytes(key.encode())
                yield path
            raise error("later candidate failed")

        def evaluate(plans, geometry):
            self.assertEqual(list(plans.values()), list(candidates.values()))
            if drift:
                candidates["b"] = self.variant(125, 8)
            return {key: dict(inputDigest=input_digest(plan, geometry), modelDigest="f"*64,
                              si=[1, 1], pdn=[2-i, 2-i] if resolved else None)
                    for i, (key, plan) in enumerate(plans.items())}

        callback = Mock(side_effect=evaluate)
        self.enterContext(patch.object(multi, "_search", search))
        self.enterContext(redirect_stdout(io.StringIO()))
        final = root / "routed.kicad_pcb"

        def run():
            return multi.route_multi(prepared, board, root / "rules", self.geom["netRoutes"], evaluate=callback)

        error, resolved, drift = multi.RouteRejected, False, False
        with self.assertRaisesRegex(multi.RouteRejected, "later candidate"):
            run()
        callback.assert_not_called()
        self.assertFalse(final.exists())
        error = multi.SearchExhausted
        with self.assertRaisesRegex(multi.RouteRejected, "inconclusive"):
            run()
        self.assertFalse(final.exists())
        resolved, drift = True, True
        with self.assertRaisesRegex(multi.RouteRejected, "selected copper changed"):
            run()
        self.assertFalse(final.exists())
        drift = False
        self.assertEqual(run().read_bytes(), b"b")
        self.assertEqual(board.read_bytes(), b"base")
