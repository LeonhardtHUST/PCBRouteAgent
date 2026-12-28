"""Synthetic through-drills in mil, POURED paths in 10 mil, rule tables in mm."""

import unittest
from copy import deepcopy

from scripts.lceda_repair_clearance import check_planes


def circle(radius):
    return [-radius, 0, "ARC", 180, radius, 0, "ARC", 180, -radius, 0]


class PlaneTests(unittest.TestCase):
    def setUp(self):
        via = dict(centerX=0, centerY=0, viaType="NORMAL", netName="S", viaDiameter=18)
        rings = [[-4, -4, "L", 4, -4, 4, 4, -4, 4, -4, -4],
                 [2, 2, "L", 3, 2, 3, 3, 2, 3, 2, 2], circle(1)]
        self.fill = dict(id="f", fill=True, strokeWidth=0, path=rings)
        self.disk = dict(VIA={"v": via, "g": dict(via, centerX=20, netName="GND")},
                         POUR={"p": dict(layerId=22, netName="GND", locked=False)},
                         POURED={"p": dict(pourFill=[self.fill])})
        self.changes = dict(drills={"v": 8, "g": 8})
        self.table = dict(status=1, content=[[.5], [.127]])
        rule = dict(row=["Copper/Plane Zone", "Hole"], column=["Copper/Plane Zone"],
                    isSetDefault=True, unit="mm", status=1, tables={"22": self.table})
        self.config = {"Spacing": {"Safe Spacing": {"default": rule}}}

    def check(self):
        return check_planes(self.disk, self.changes, self.config)

    def test_only_foreign_copper_and_conservative_arc_gap(self):
        stats = self.check()
        self.assertEqual(stats["checks"], 1)
        self.assertEqual(stats["nearest"]["via"], "v")
        self.assertAlmostEqual(stats["nearest"]["gapMil"], 5.97, delta=.011)
        self.table["content"][-1][0] = 5.99 * .0254
        with self.assertRaisesRegex(ValueError, "plane clearance"):
            self.check()

    def test_deletion_and_replacement_use_original_indices_without_mutation(self):
        self.fill["path"][2] = circle(.8)
        with self.assertRaisesRegex(ValueError, "plane clearance"):
            self.check()
        cuts = self.changes["antipads"] = [dict(pour="p", fill="f", index=1, path=None),
                                           dict(pour="p", fill="f", index=2, path=circle(1))]
        baseline = deepcopy((self.disk, self.changes))
        self.assertGreater(self.check()["nearest"]["gapMil"], 5)
        self.assertEqual(baseline, (self.disk, self.changes))
        cuts[1]["path"] = None
        with self.assertRaisesRegex(ValueError, "plane clearance"):
            self.check()

    def test_surface_thermal_spoke_counts_with_its_half_width(self):
        spoke = dict(id="s", fill=False, strokeWidth=1.5, path=[[-3, 1.65, "L", 3, 1.65]])
        self.disk["POUR"]["b"] = dict(layerId=2, netName="GND")
        self.disk["POURED"]["b"] = dict(pourFill=[spoke])
        self.config["Spacing"]["Safe Spacing"]["default"]["tables"]["2"] = self.table
        self.assertEqual(self.check()["nearest"]["gapMil"], 5)
        spoke["strokeWidth"] = 1.6
        with self.assertRaisesRegex(ValueError, "plane clearance"):
            self.check()

    def test_reject_unmatched_duplicate_or_unsupported_patch(self):
        cut = dict(pour="p", fill="f", index=2, path=circle(1))
        for edits in ([dict(cut, fill="stale")], [cut, cut], [dict(cut, index=0, path=None)],
                      [dict(cut, path=circle(1)[:-1])], [dict(cut, path=[0, 0, "BEZIER", 1, 1])],
                      [dict(cut, path=[0, 0, "L", 1, 1])]):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.changes["antipads"] = edits
                self.check()
        self.changes["antipads"] = [cut]
        self.disk["POUR"]["p"]["locked"] = True
        with self.assertRaisesRegex(ValueError, "protected"):
            self.check()

    def test_reject_weakened_rule_and_missing_fill(self):
        self.table["content"][-1][0] = .1
        with self.assertRaisesRegex(ValueError, "weak"):
            self.check()
        self.disk["POURED"].clear()
        with self.assertRaisesRegex(ValueError, "missing plane"):
            self.check()
