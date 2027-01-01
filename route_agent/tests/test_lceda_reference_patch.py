"""Horizontal GND repairs on a six-layer blind / buried / blind coupon."""
import unittest
from copy import deepcopy

from route_agent.integrations.lceda.reference_patch import apply_lines, propose
from route_agent.integrations.lceda.via_loop import projection
from route_agent.tests.test_lceda_via_loop import fixture


def coupon():
    plan, geometry = fixture()
    spans = dict(top=[1, 15], buried=[15, 32], bottom=[32, 2])
    geometry["rules"].update(min_track_width_mm=.127, max_track_width_mm=1., copper_edge_clearance_mm=.2,
                             blind_vias=spans)
    geometry.update(arcs=[], zones=[], outlines=[dict(path=["R", 0, 340, 400, 340, 0, 0], width=5)])
    geometry["lines"] = [geometry["lines"][-1]]  # Keep the track from the through via to the GND land.
    for layer in (16, 31):
        for y in range(20, 321, 20):
            intervals = [(20, 60), (140, 380)] if min(abs(y-i) for i in (80, 160, 240)) <= 20 else [(20, 380)]
            for left, right in intervals:
                geometry["lines"].append(dict(net="GND", layer=layer, width=24*.0254,
                                              start=dict(x=left*.0254, y=-y*.0254), end=dict(x=right*.0254, y=-y*.0254)))
    plan["vias"] = [dict(net="S", layers=pair.copy(), blindRule=name, x=100, y=y, diameter=20, drill=8)
                    for (name, pair), y in zip(spans.items(), (80, 160, 240), strict=True)]
    plan["lines"] = [dict(net="S", layer=layer, x1=100, x2=100, y1=a, y2=b, width=5)
                     for layer, a, b in ((1, 20, 80), (15, 80, 160), (32, 160, 240), (2, 240, 320))]
    return plan, geometry


class ReferencePatchTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geometry = coupon()

    def proposal(self):
        return propose(self.plan, self.geometry, "S", aperture_mm=1.4)

    def test_only_blind_windows_on_the_relevant_layers(self):
        frozen = deepcopy((self.plan, self.geometry))
        result = self.proposal()
        self.assertEqual(result["lines"], [
            dict(net="GND", layer=layer, width=24, x1=60, x2=140, y1=y, y2=y)
            for layer, mid in ((16, 80), (31, 240)) for y in (mid-20, mid, mid+20)])
        self.assertFalse(result["applied"] or result["simulation"])
        patched = apply_lines(self.geometry, result["lines"])
        self.assertEqual(patched["lines"][:-6], self.geometry["lines"])
        self.assertEqual((self.plan, self.geometry), frozen)
        self.assertEqual(result["before"], projection(self.plan, self.geometry, "S", aperture_mm=1.4))
        self.assertEqual(result["after"], projection(self.plan, patched, "S", aperture_mm=1.4))
        for row in result["after"]:
            # The real buried via still needs clearance on both reference layers.
            self.assertAlmostEqual(row["uncoveredAxisMm"], 28*.0254 if row["layer"] in (15, 32) else 0.)
        self.assertEqual(propose(self.plan, patched, "S", aperture_mm=1.4)["lines"], [])

    def test_other_net_drill_span_and_track_clearance(self):
        self.plan["vias"].append(dict(net="P", layers=[32, 2], x=110, y=80, diameter=20, drill=8))
        self.assertEqual(len(self.proposal()["lines"]), 6)
        self.plan["vias"][-1]["layers"] = [15, 32]
        with self.assertRaisesRegex(ValueError, "clearance"):
            self.proposal()
        self.plan["vias"].pop()
        self.plan["lines"].append(dict(net="P", layer=16, x1=90, x2=110, y1=80, y2=80, width=5))
        with self.assertRaisesRegex(ValueError, "clearance"):
            self.proposal()

    def test_unverified_spans_and_unproven_return(self):
        self.plan["vias"][0]["layers"] = [1, 31]
        with self.assertRaisesRegex(ValueError, "blind rule"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.plan["lines"][0]["x2"] += 1
        with self.assertRaisesRegex(ValueError, "track endpoints"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.geometry["lines"].pop(0)
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.geometry["lines"].append(dict(net="GND", layer=16, width=24*.0254, start=dict(x=12, y=-3), end=dict(x=13, y=-3)))
        with self.assertRaisesRegex(ValueError, "continuous"):
            self.proposal()

    def test_foreign_fill_pad_and_size_limits(self):
        zone = dict(net="P", layer=16, fillId="fill", points_nm=[
            [2400000, -2000000], [2500000, -2000000], [2500000, -2100000], [2400000, -2100000]])
        pad = dict(net="P", layer=12, x=2.54, y=-2.032, width=.3, height=.3, shape="ROUND")
        for change in (dict(zones=[zone]), dict(pads=self.geometry["pads"]+[pad]),
                       dict(rules=dict(self.geometry["rules"], max_track_width_mm=.6))):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "unsafe"):
                propose(self.plan, self.geometry | change, "S", aperture_mm=1.4)

    def test_incomplete_geometry_unsafe_edge_and_irregular_raster(self):
        for change in (dict(keepouts=[{}]), dict(coverage=dict(dropped={"VIA": 1})), dict(strip_copper=True),
                       dict(arcs=[{}]), dict(units="mil"), dict(layers=[dict(layerId=16, locked=True, use=True)]),
                       dict(outlines=[dict(path=["R", 50, 340, 350, 340, 0, 0], width=5)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                propose(self.plan, self.geometry | change, "S", aperture_mm=1.4)
        self.geometry["lines"][1]["start"]["y"] += .01
        with self.assertRaisesRegex(ValueError, "raster"):
            self.proposal()
