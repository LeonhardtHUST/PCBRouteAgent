"""Analytic antipad cuts on round holes, shared paths and plane boundaries."""

import math
import unittest

from shapely import Polygon

from route_agent.integrations.lceda.antipads import _cut, _expand, _segments, clearance_cuts
from scripts.lceda_native_sim_geometry import path_points


def hole():
    return [-1., 0., "ARC", 180, 1., 0., "ARC", 180, -1., 0.]


def rectangle(bottom=-4.):
    return [-4., 4., "L", 4., 4., 4., bottom, -4., bottom, -4., 4.]


def cuts(bottom):
    return list(_cut(dict(id="fill", path=[rectangle(bottom), hole()]), [("via", 0j, 1.31, 1.)]))


class AntipadTests(unittest.TestCase):
    def test_round_void_and_intersected_boundary(self):
        only, = cuts(-4.)
        self.assertEqual(only["index"], 1)
        self.assertEqual(only["path"][0], -1.31)
        outer, removed = cuts(-1.2)
        self.assertEqual(outer["index"], 0)
        self.assertEqual(outer["vias"], removed["vias"])
        self.assertIsNone(removed["path"])
        new = Polygon(path_points(outer["path"]))
        old = Polygon(path_points(rectangle(-1.2)), [path_points(hole())])
        self.assertTrue(new.is_valid and old.covers(new) and old.area > new.area)
        self.assertAlmostEqual(sum(s[2] for s in _segments(outer["path"])), 2*math.acos(-1.2/1.31))

    def test_partial_arc_and_tangent_fillet(self):
        path = [4., 0., "L", 1., 0., "ARC", 180., -1., 0., "L", -1.2, 0.,
                "ARC", 90., -2.2, -1., "L", -2.2, 5., 4., 5., 4., 0.]
        grown = _expand(path, 0j, 1.31, 1.)
        before = list(_segments(path))
        after = list(_segments(grown))
        self.assertAlmostEqual(abs(after[1][0]), 1.31)
        self.assertAlmostEqual(abs(after[1][1]), 1.31)
        self.assertAlmostEqual(abs(after[-4][3]-before[-4][3]), 0.)
        self.assertEqual(after[-3][:4], before[-3][:4])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            _expand(path, 0j, 1.31, .95)

    def test_reject_wrong_drill_rule_layer_or_net(self):
        fill = dict(id="f", path=[rectangle(), hole()], fill=True, strokeWidth=0)
        disk = {"VIA": {"v": dict(centerX=0, centerY=0, netName="A", unusedInnerLayers=[17])},
                "POUR": {"p": dict(locked=False, netName="B", layerId=17)},
                "POURED": {"p": dict(pourFill=[fill])}}
        data = dict(obj1="f", obj2="v", layerIds=[17, 12], minDistance=.2, clearance=.5)
        leaf = dict(errorType="Clearance Error", errorObjType="Copper Region(Filled) to Hole",
                    explanation=dict(errData=data), objs=["f", "v"])
        report = dict(state={"Via": [dict(PrimitiveId="v", HoleDiameter=8)]},
                      drc=[dict(list=[dict(list=[leaf])])])
        result = clearance_cuts(disk, {"v": 8}, report)
        self.assertEqual(result[0]["path"], cuts(-4.)[0]["path"])
        for field, value in (("obj2", "other"), ("layerIds", [18, 12]), ("clearance", .3), ("minDistance", .31)):
            original = data[field]
            data[field] = value
            with self.assertRaises(ValueError, msg=field):
                clearance_cuts(disk, {"v": 8}, report)
            data[field] = original
        disk["POUR"]["p"]["netName"] = "A"
        with self.assertRaisesRegex(ValueError, "wrong plane"):
            clearance_cuts(disk, {"v": 8}, report)
