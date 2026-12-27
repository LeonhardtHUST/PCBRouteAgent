"""Outer-layer RFSoC repairs, spacing limits and cross-layer reachability."""

import math
import unittest

from shapely import LineString, Point

from scripts import lceda_native_short_routes as repair


def rules():
    mil = repair.MIL
    labels = ["Track", "SMD Pad", "TH Pad", "Via", "Hole", "Board Outline", "Copper/Plane Zone"]
    tables = {k: {"status": 1, "content": [[v*mil] for v in [gap, 3.5, 3.5, 3.5, 5, .5/mil, .5/mil]]} for k, gap in (("1", 3.5), ("2", 4))}
    spacing = dict(isSetDefault=True, status=1, unit="mm", column=labels, row=labels, tables=tables)
    track = dict(isSetDefault=True, unit="mm", form=dict(status=1, data={"1": dict(minValue=3*mil, maxValue=50*mil)}))
    return {"Spacing": {"Safe Spacing": {"copperThickness1oz": spacing}}, "Physics": {"Track": {"copperThickness1oz": track}}}


def line(index, y, layer=1, width=4):
    return repair.track(index, dict(net=str(index), layer=layer, width=width, x1=0, x2=100, y1=y, y2=y))


class ShortRoutes(unittest.TestCase):
    def test_reviewed_bends_and_equalized_new_lengths(self):
        paths = list(repair.repairs())
        self.assertEqual(len(paths), 25)
        self.assertEqual(len({tuple(sorted(pins.split())) for pins, *_ in paths}), 25)
        lengths = {net: LineString(points).length for _, net, _, _, points in paths if "SSMP" in net}
        self.assertEqual(len(lengths), 4)
        for net, length in lengths.items():
            self.assertLess(abs(lengths[net[:-1] + "P"] - length), .001)
        prefix = [dict(net=net) for net in (repair.P, repair.N, repair.XA) for _ in range(3)]
        base = dict(unit="mil", lines=prefix, vias=[])
        plan = repair.proposed(base)
        self.assertEqual(plan["lines"][:9], prefix)
        self.assertFalse(plan["vias"])
        segments = [repair.track(i, r) for i, r in enumerate(plan["lines"][9:])]
        self.assertEqual(len(segments), 103)
        self.assertTrue(all(math.isfinite(s.geometry.length) for s in segments))
        for change in (dict(unit="mm"), dict(lines=prefix[:-1]), dict(vias=[{}])):
            with self.assertRaises(ValueError):
                repair.proposed({**base, **change})

    def test_live_layer_limits_and_other_additions(self):
        config = rules()
        bounds = repair.limits(config)
        valid = repair.clearances([], [line(0, 0), line(1, 7.75)], bounds)
        self.assertAlmostEqual(valid[0]["marginMil"], .25)
        with self.assertRaisesRegex(ValueError, "violates Track"):
            repair.clearances([], [line(0, 0, 2), line(1, 7.75, 2)], bounds)
        with self.assertRaisesRegex(ValueError, "illegal width"):
            repair.clearances([line(1, 20)], [line(0, 0, width=2.9)], bounds)
        config["Spacing"]["Safe Spacing"]["copperThickness1oz"]["tables"]["1"]["content"][0][0] = .001
        with self.assertRaisesRegex(ValueError, "weakened"):
            repair.limits(config)

    def test_polygon_getter_and_foreign_pour(self):
        region, _, uncertainty = repair.pad(dict(X=0, Y=0, Pad=["POLYGON", [0, 0, "L", 2, 0, 2, 1, 0, 1]]))
        self.assertAlmostEqual(region.area, 2)
        self.assertGreater(uncertainty, 0)
        with self.assertRaisesRegex(ValueError, "invalid pad"):
            repair.polygon([0, 0, "L", 2, 1, 2, 0, 0, 1])
        obstacle = repair.Copper("gnd", "GND", 1, "Copper/Plane Zone", region)
        with self.assertRaisesRegex(ValueError, "Copper/Plane Zone"):
            repair.clearances([obstacle], [line(1, 22)], repair.limits(rules()))
        with self.assertRaisesRegex(ValueError, "incomplete pours"):
            list(repair.zones(dict(Pour=[], Poured=[])))

    def test_ssmp_requires_a_real_via_with_an_active_inner_ring(self):
        top = repair.Copper("top", "rf", 1, "SMD Pad", Point(0, 0), 4)
        inner = repair.Copper("inner", "rf", 18, "Track", LineString([(0, 0), (20, 0)]), 1.55)
        bridge = repair.Copper("new:0", "rf", 1, "Track", LineString([(0, 0), (20, 0)]), 1.55)
        via = repair.Copper("via", "rf", 12, "Via", Point(20, 0), 9)
        hole = repair.Copper("via", "rf", 12, "Hole", Point(20, 0), 4)
        items = [top, inner, bridge, via, hole]
        self.assertEqual(repair.connections(items, {})("top", "inner"), ["top", "new:0", "via", "inner"])
        for copper, inactive in ((items[:3], {}), (items, {"via": [18]}), ([top, inner, via, hole], {})):
            with self.assertRaisesRegex(ValueError, "unbridged"):
                repair.connections(copper, inactive)("top", "inner")
