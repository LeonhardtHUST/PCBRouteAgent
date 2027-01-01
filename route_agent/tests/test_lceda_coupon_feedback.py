"""Check coupon topology and numerical feedback without launching a solver."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import lceda_coupon_feedback as coupon


class CouponFeedbackTests(unittest.TestCase):
    def test_conflict_corrects_both_sections_within_the_frozen_rules(self):
        plan = dict(lines=[dict(net="V_LED", width=10)], vias=[])
        values = dict(impedanceOhm=39.33, delayPs=85, peakOhm=.675)
        result = dict(targets=dict(impedanceOhm=50, delayPs=150, impedanceTolerance=.05, targetOhm=.5),
                      values=dict(fem=values, ngspice=dict(values, peakOhm=.68)),
                      thermal=dict(riseBounds=[1.01, 1.02]),
                      sections={k: dict(width_mm=.254) for k in ("LED_X", "V_LED")})
        rules = dict(min_track_width_mm=.127, max_track_width_mm=.8)
        priority, profiles = coupon.next_sections(plan, result, rules)
        self.assertEqual(priority, "LED_X")
        self.assertEqual(profiles, dict(LED_X=dict(widthMm=.1651, maxVias=0),
                                        V_LED=dict(widthMm=.4826, maxVias=0)))
        rules.update(min_track_width_mm=.18, max_track_width_mm=.4)
        _, profiles = coupon.next_sections(plan, result, rules)
        self.assertEqual(profiles["LED_X"]["widthMm"], .18)
        self.assertEqual(profiles["V_LED"]["widthMm"], .4)
        for observation in result["values"].values():
            observation.update(impedanceOhm=50, peakOhm=.4)
        priority, profiles = coupon.next_sections(plan, result, rules)
        self.assertEqual(priority, "V_LED")
        self.assertEqual(profiles["LED_X"]["widthMm"], .254)
        self.assertGreater(profiles["V_LED"]["widthMm"], .254)

    def test_only_reviewed_converged_nominal_excitation(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "results.json"
        last = dict(waves=dict(fine=dict(rmsA=.8), coarse=dict(rmsA=.8)),
                    pwmDecision="PASS", barDecision="PASS")
        case = dict(status="converged", fixtureDecision="PASS", reference=dict(rmsA=.8), iterations=[last])
        path.write_text(json.dumps(dict(nominal=case)))
        sha = coupon.digest(path)
        self.assertEqual(coupon.nominal_load(path, sha)["currentRmsA"], .8)
        with self.assertRaisesRegex(ValueError, "different PWM"):
            coupon.nominal_load(path, "0"*64)
        for bad in (dict(status="not_converged"), dict(fixtureDecision="FAIL"), dict(reference=dict(rmsA=.7)),
                    dict(iterations=[dict(last, barDecision="FAIL")])):
            path.write_text(json.dumps(dict(nominal={**case, **bad})))
            with self.assertRaises(ValueError):
                coupon.nominal_load(path, coupon.digest(path))

    def test_ordered_ports_and_sections(self):
        pads = [dict(reference=f"R{i}", number="1", net=net, x=i*.254, y=0)
                for i, net in enumerate(("LED_X", "LED_X", "V_LED", "V_LED", "V_LED"))]
        original = dict(LED_X=dict(pins=["R1.1", "R0.1"]), V_LED=dict(pins=["R3.1", "R2.1", "R4.1"]))
        lines = [dict(x1=i*10, x2=(i+1)*10, y1=0, y2=0, net=pads[i]["net"], width=10, layer=1)
                 for i in (0, 2, 3)]
        plan = dict(lines=lines, vias=[])
        score = {n: dict(uncoveredMm=0) for n in original}
        with patch.object(coupon, "layout_score", return_value=dict(perNet=score)):
            data = coupon.circuit(plan, dict(pads=pads), original)
            self.assertEqual(data["LED_X"]["ports"], [1, 0])
            self.assertEqual(data["V_LED"]["ports"], [1, 0, 2])
            self.assertAlmostEqual(data["V_LED"]["edges"][0][2], .000254)
            taper = deepcopy(plan)
            taper["lines"][-1]["width"] = 26
            with self.assertRaisesRegex(ValueError, "tapered"):
                coupon.circuit(taper, dict(pads=pads), original, adaptive=True)
            for change in (dict(layer=2), dict(width=11), dict(x1=1)):
                modified = deepcopy(plan)
                modified["lines"][0].update(change)
                with self.assertRaises(ValueError):
                    coupon.circuit(modified, dict(pads=pads), original)
            score["LED_X"]["uncoveredMm"] = .1
            with self.assertRaisesRegex(ValueError, "unsupported"):
                coupon.circuit(plan, dict(pads=pads), original)

    def test_relative_ranking_does_not_erase_absolute_failures(self):
        def result(peak, other):
            return dict(stack={}, electricalIntent={}, termination={}, solvers={}, ngspice="test", networks={},
                        targets=dict(delayPs=100, targetOhm=.5, met=False), crossCheck=dict(passed=True),
                        values=dict(fem=dict(delayPs=10, peakOhm=peak),
                                    ngspice=dict(delayPs=11, peakOhm=other)))

        models = dict(first=result(.82, .8), second=result(.75, .74))
        rows = coupon.compare({"first": {}, "second": {}}, {}, models)
        self.assertEqual(rows["first"]["si"], [0, 0])
        self.assertAlmostEqual(rows["first"]["pdn"][0], .12)
        self.assertAlmostEqual(rows["first"]["pdn"][1], .14)
        self.assertEqual(rows["second"]["pdn"], [0, 0])
        self.assertFalse(rows["second"]["evidence"]["targets"]["met"])

        for r, rise in zip(models.values(), (2, 6), strict=True):
            r["thermal"] = dict(model=dict(ambientC=25, limitC=30), passed=rise <= 5,
                                meshes=[dict(peakRiseK=rise), dict(peakRiseK=rise*.99)],
                                analytic=dict(peakRiseK=rise*1.01))
        plans = {"first": {}, "second": {}}
        rows = coupon.compare(plans, {}, models)
        self.assertEqual(rows["first"]["thermal"], [0, 0])
        self.assertAlmostEqual(rows["second"]["thermal"][0], .792)
        self.assertAlmostEqual(rows["second"]["thermal"][1], .808)
        self.assertFalse(rows["second"]["evidence"]["thermal"]["passed"])
        self.assertEqual(rows["first"]["modelDigest"], rows["second"]["modelDigest"])
        models["second"]["thermal"]["model"]["limitC"] = 31
        changed = coupon.compare(plans, {}, models)
        self.assertNotEqual(changed["first"]["modelDigest"], changed["second"]["modelDigest"])
