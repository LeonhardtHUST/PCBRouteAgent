"""Electrical ranking is deterministic and never substitutes for solver results."""
import copy
import math
import unittest
from types import SimpleNamespace

from route_agent.integrations.lceda.electrical import layout_score, validate_intent
from route_agent.integrations.lceda.planning import _check_options, _check_score


class ElectricalTests(unittest.TestCase):
    def setUp(self):
        ref = dict(referenceNet="GND", referenceLayers=[15])
        self.power = dict(role="power", voltageV=1.0, rippleV=.04, stepA=2, bandHz=[1e4, 3e7],
                          resistivityOhmM=1.75e-8, **ref)
        self.clock = dict(role="clock", impedanceOhm=50, maxDelayPs=30, delayPsPerMm=6, **ref)
        self.intent = dict(nets={"V": self.power, "C": self.clock, "GND": {"role": "ground"}})
        ids = [1, 15, 16, 2]
        self.geom = dict(electricalIntent=self.intent, nets=list(self.intent["nets"]),
                         copper_layers=[dict(id=i) for i in ids],
                         stackup=[dict(id=i, type="copper", thickness_mm=.035) for i in ids],
                         zones=[dict(net="GND", layer=15, points_nm=[
                             [0, 0], [4000000, 0], [4000000, -1000000], [0, -1000000]])])
        self.plan = dict(unit="mil", lines=[dict(net=n, x1=10, x2=110, y1=10, y2=10, width=10, layer=1)
                                           for n in self.geom["nets"]], vias=[dict(net="C")])

    def test_ranking_and_units(self):
        result = layout_score(self.plan, self.geom)
        self.assertFalse(result["simulation"])
        v, c, g = result["perNet"].values()
        self.assertAlmostEqual(v["targetOhm"], .02)
        self.assertAlmostEqual(v["sumTraceOhm"], .005)
        self.assertAlmostEqual(c["addedDelayPs"], 15.24)
        self.assertEqual(c["uncoveredMm"], 0)
        self.assertIsNone(g["uncoveredMm"])
        for i, change in [(1, dict(layer=2)), (1, dict(y2=39)), (0, dict(width=5))]:
            candidate = copy.deepcopy(self.plan)
            candidate["lines"][i].update(change)
            self.assertGreater(layout_score(candidate, self.geom)["cost"], result["cost"])

    def test_unsupported_or_missing_evidence(self):
        for change in (dict(stepA=True), dict(rippleV=1), dict(stepA=0), dict(stepA=math.nan),
                       dict(referenceLayers=[True]), dict(referenceLayers=[16]), dict(bandHz=[3, 2]),
                       dict(referenceNet="V"), dict(role="unknown"), dict(extra=7)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                geom = copy.deepcopy(self.geom)
                geom["electricalIntent"]["nets"]["V"].update(change)
                layout_score(self.plan, geom)
        for change in [dict(zones=[]), dict(stackup=[]), dict(nets=["V"])]:
            with self.assertRaises(ValueError):
                layout_score(self.plan, dict(self.geom, **change))

    def test_reference_clearance_checks_middle_caps_holes_and_concavity(self):
        zone = self.geom["zones"][0]
        score = lambda: layout_score(self.plan, self.geom)["perNet"]["C"]["uncoveredMm"]
        zone["holes_nm"] = [[[1000000, -300000], [1200000, -300000], [1200000, -350000], [1000000, -350000]]]
        self.assertAlmostEqual(score(), 2.54)  # Only the edge of the trace crosses this void.
        zone["holes_nm"][0] = [[x + 1850000, y] for x, y in zone["holes_nm"][0]]
        self.assertAlmostEqual(score(), 2.54)  # The end cap reaches the cutout.
        zone.pop("holes_nm")
        zone["points_nm"][3:3] = [[2000000, -1000000], [2000000, -500000],
                                  [1000000, -500000], [1000000, -1000000]]
        self.assertEqual(score(), 0)
        zone["points_nm"][4][1] = -200000
        self.assertAlmostEqual(score(), 2.54)
        zone["holes_nm"] = [[[0, 0], [1, 0], [1, 1]]]
        with self.assertRaisesRegex(ValueError, "invalid reference"):
            score()

    def test_return_strips_must_overlap_on_one_net_and_layer(self):
        strips = [dict(net="GND", layer=15, start=dict(x=0, y=y), end=dict(x=4, y=y), width=.6)
                  for y in (-.15, -.55)]
        geom = dict(self.geom, zones=[], lines=strips)
        self.assertEqual(layout_score(self.plan, geom)["perNet"]["C"]["uncoveredMm"], 0)
        geom["lines"] = [*strips, dict(strips[0], start=dict(x=0, y=3), end=dict(x=4, y=3))]
        self.assertEqual(layout_score(self.plan, geom)["perNet"]["C"]["uncoveredMm"], 0)
        for change in (dict(net="C"), dict(width=.1), dict(layer=16)):
            geom["lines"] = [strips[0], dict(strips[1], **change)]
            with self.assertRaisesRegex(ValueError, "reference plane"):
                layout_score(self.plan, geom)

    def test_differential_requires_paired_targets(self):
        pair = dict(self.clock, role="differential", mate="V", maxSkewPs=10)
        self.intent["nets"]["C"] = pair
        with self.assertRaises(ValueError):
            validate_intent(self.intent, self.geom["nets"])
        self.intent["nets"]["V"] = dict(pair, mate="C")
        first_leg = dict(self.plan, lines=[self.plan["lines"][1]])
        self.assertNotIn("addedSkewPs", layout_score(first_leg, self.geom)["perNet"]["C"])
        self.plan["lines"][0]["x2"] = 60
        score = layout_score(self.plan, self.geom)
        self.assertAlmostEqual(score["perNet"]["C"]["addedSkewPs"], 7.62)

    def test_recompute_refuses_option_or_score_drift(self):
        task = SimpleNamespace(identity=lambda: self.geom, electrical_intent=self.intent)
        offline = dict(layoutScore=layout_score(self.plan, self.geom))
        _check_score(task, self.geom, offline, dict(plan=self.plan))
        offline["layoutScore"]["perNet"]["V"]["sumTraceOhm"] = 0
        with self.assertRaises(ValueError):
            _check_score(task, self.geom, offline, dict(plan=self.plan))
        for record in ({}, dict(self.geom, fabricationProfile=None)):
            with self.assertRaises(ValueError):
                _check_options(self.geom, record)
