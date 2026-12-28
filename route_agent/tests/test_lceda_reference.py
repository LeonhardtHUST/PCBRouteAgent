"""Reference repair must protect track ends, all keepouts and the original reference."""

import math
import unittest

from shapely import LineString, Point, box

from route_agent.integrations.lceda.reference import plan_detour


class DetourTests(unittest.TestCase):
    def setUp(self):
        self.plane = box(-10, -20, 110, 20).difference(box(34, 1, 40, 8)).difference(box(52, 1, 60, 8))
        self.options = dict(start=(0, 0), end=(100, 0), width=4, plane=self.plane,
                            step=.25, max_offset=3, margin=.25, max_extra=2, obstacles=[])

    def test_multiple_gaps_with_one_minimal_shift(self):
        result = plan_detour(**self.options)
        self.assertEqual(result["gapCount"], 2)
        self.assertEqual(result["offsetMil"], -1.25)
        self.assertAlmostEqual(result["extraMil"], 2.5 * (math.sqrt(2)-1))
        lines = result["segments"]
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0]["x1"], 0)
        self.assertEqual(lines[-1]["x2"], 100)
        for row in lines:
            axis = LineString([(row["x1"], row["y1"]), (row["x2"], row["y2"])])
            self.assertGreaterEqual(axis.distance(self.plane.boundary), 2.25)

    def test_reverse_vertical_and_second_side(self):
        plane = box(-20, -10, 20, 110).difference(box(-5, 34, -1, 40))
        result = plan_detour(**(self.options | dict(start=(0, 100), end=(0, 0), plane=plane)))
        self.assertEqual(result["offsetMil"], 1.25)
        self.assertEqual(result["segments"][0]["y1"], 100)

    def test_no_expansion_beyond_authorized_constraints(self):
        for change in (dict(max_extra=1), dict(max_offset=1), dict(max_offset=5),
                       dict(obstacles=[(Point(45, -4), 1)]), dict(margin=-1),
                       dict(start=(34, 0)), dict(end=(90, 10)), dict(step=True),
                       dict(step=.00001), dict(end=(math.nan, 0)), dict(end=(0, 0)),
                       dict(plane=box(-5, -8, 110, 8)), dict(plane=self.plane.union(box(111, 0, 115, 3))),
                       dict(obstacles=[(Point(5, 5), math.nan)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_detour(**(self.options | change))

    def test_same_net_fold_is_protected_and_shared_pad_is_allowed(self):
        from scripts.lceda_reference_repair import obstacles

        target = dict(id="old", layer=1, widthMil=4., xyMil=[(0., 0.), (100., 0.)])
        other = dict(target, id="fold", xyMil=[(12., -4.5), (80., -4.5)])
        data = {"D": dict(lines=[target, other], vias=[])}
        state = dict(Polyline=[dict(LineWidth=1)], Pour=[], Poured=[],
                     Pad=[dict(Layer=1, Net="D", X=0, Y=0, Pad=["ELLIPSE", 8, 8], SpecialPad=[])])
        area = box(-10, -20, 110, 20)

        def plan():
            nearby = obstacles(data, state, 1, area, {"Board Outline": 1}, "D", target)
            return plan_detour(**(self.options | dict(obstacles=nearby)))

        with self.assertRaisesRegex(ValueError, "no safe"):
            plan()
        data["D"]["lines"].pop()
        self.assertEqual(plan()["offsetMil"], -1.25)

    def test_unused_inner_pad_and_isolated_hole_do_not_ground_island(self):
        from unittest.mock import patch

        from scripts import lceda_reference_repair as repair

        pad = dict(Layer=12, Metallization=True, SpecialPad=[], HoleOffsetX=0, HoleOffsetY=0, PrimitiveId="p",
                   X=0, Y=0, Pad=["ELLIPSE", 16, 16], diskHole=dict(holeType="ROUND", width=8), pin="J.1")
        path = LineString([(10, 0), (20, 0)])

        def check(shape, unused):
            with patch.object(repair.geometry, "ground", return_value=shape):
                return repair.reference_island(dict(pours=[("a", 15)], pads=[pad]), 15, {}, path,
                                               {"p": dict(unusedInnerLayers=unused)})

        plane = box(-10, -10, 30, 10)
        self.assertEqual(check(plane, [16])[1], "J.1")
        for shape, unused in ((plane, [15]), (plane.difference(Point(0, 0).buffer(9)), [])):
            with self.assertRaisesRegex(ValueError, "plated"):
                check(shape, unused)
