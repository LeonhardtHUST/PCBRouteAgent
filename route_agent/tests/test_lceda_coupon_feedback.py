"""Check coupon topology and numerical feedback without launching a solver."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from scripts import lceda_coupon_feedback as coupon


class CouponFeedbackTests(unittest.TestCase):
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
