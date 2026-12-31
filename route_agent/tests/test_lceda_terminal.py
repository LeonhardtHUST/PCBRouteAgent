"""Offline geometry checks for a two-track inner-layer terminal replacement."""

import math
import unittest
from copy import deepcopy
from itertools import product

from shapely import LineString, Point, box

from route_agent.integrations.lceda.repair import MIL
from route_agent.integrations.lceda.terminal import measure_terminal, terminal_candidates


def track(key, a, b, layer=27):
    return dict(id=key, net=key[0], xyMil=[a, b], widthMil=3, layer=layer, locked=False)


def reference(via):
    return box(-200, -200, 200, 200)-Point(via).buffer(12, quad_segs=16)


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.legs = [
            [track("P0", (0, -64), (0, -8), 2), track("P1", (0, -8), (135, -8))],
            [track("N0", (0, 40), (0, 0), 2), track("N1", (0, 0), (20, 0)),
             track("N2", (20, 0), (80, 0)), track("N3", (80, 0), (90, 10))],
        ]
        self.plane = reference((90, 10))
        self.limits = dict(nets=("P", "N"), line="N2", end_line="N3", via_xy=(90, 10), via_diameter=16,
                           spacing=3.5, min_arm_gap=20, min_segment=3.1, max_reserve=20, max_offset=35,
                           max_overshoot=15, max_skew_mm=.000003, pitch=8, pitch_tolerance=.01, margin=.03,
                           obstacles=[(Point(90, 40), 5)], references={26: self.plane, 28: self.plane})
        self.search = dict(reserves=[14], chamfers=[3], overshoots=[12])

    def candidates(self, **edits):
        return terminal_candidates(self.legs, **(self.limits | self.search | edits))

    def test_full_paths_coupling_and_edge_clearances(self):
        self.legs[0][0]["lengthMm"] = 1e6
        original = deepcopy(self.legs)
        plans = self.candidates(reserves=[14, 16], overshoots=[9, 12, 15])
        self.assertEqual([p["reserveMil"] for p in plans], [14, 16])
        self.assertEqual(self.legs, original)
        for plan in plans:
            lines = plan.pop("lines")
            self.assertEqual(len(lines), 8)
            self.assertEqual(plan, measure_terminal(self.legs, lines, **self.limits))
            self.assertEqual(plan["removeLines"], ["N2", "N3"])
            path = LineString([(20, 0), *((r["x2"], r["y2"]) for r in lines)])
            self.assertEqual(path.coords[-1], (90, 10))
            self.assertEqual(plan["beforeMm"], [191*MIL, (120+math.hypot(10, 10))*MIL])
            self.assertAlmostEqual(plan["afterMm"][1], (60+path.length)*MIL)
            self.assertAlmostEqual(plan["skewBeforeMm"], (71-math.hypot(10, 10))*MIL)
            self.assertAlmostEqual(plan["skewAfterMm"], abs(131-path.length)*MIL)
            self.assertLess(plan["skewAfterMm"], self.limits["max_skew_mm"])
            self.assertAlmostEqual(plan["coupledBeforeMm"], 80*MIL)
            self.assertAlmostEqual(plan["coupledAfterMm"], (80-plan["reserveMil"])*MIL)
            self.assertAlmostEqual(plan["maxLocalSkewMm"], 16*MIL)
            self.assertEqual(plan["minPairGapMil"], 5)
            self.assertEqual(plan["minArmGapMil"], 16+plan["reserveMil"])
            self.assertAlmostEqual(plan["opposedOverlapMil"], plan["offsetMil"]-25)
            self.assertAlmostEqual(plan["viaGapMil"], math.hypot(12, 12)-9.5)
            self.assertAlmostEqual(plan["obstacleMarginMil"], 40-plan["offsetMil"]-6.5)
            self.assertAlmostEqual(plan["referenceMarginMil"], math.hypot(12, 12)-13.53)

    def test_all_orientations_and_reopened_precision(self):
        for swap, sx, sy in product((False, True), (-1, 1), (-1, 1)):
            def place(x, y):
                xy = sx*(x-.1234567), sy*(y+.7654321)
                return xy[::-1] if swap else xy

            legs = deepcopy(self.legs)
            for leg in legs:
                for row in leg:
                    row.update(xyMil=[place(*p) for p in row["xyMil"]], widthMil=3.0999606)
            via = place(90, 10)
            plane = reference(via)
            limits = self.limits | dict(via_xy=via, references={26: plane, 28: plane}, obstacles=[(Point(place(90, 40)), 5)])
            plan, = terminal_candidates(legs, **self.search, **limits)
            lines = plan.pop("lines")
            self.assertEqual(plan, measure_terminal(legs, lines, **limits))
            self.assertEqual((lines[0]["x1"], lines[0]["y1"]), place(20, 0))
            self.assertEqual((lines[-1]["x2"], lines[-1]["y2"]), via)
            disk = [{k: round(v, 4) if type(v) is float else v for k, v in row.items()} for row in lines]
            report = measure_terminal(legs, disk, editor_grid=True, **limits)
            self.assertAlmostEqual(report["minArmGapMil"], 33-3.1)
            self.assertNotEqual(plan["viaGapMil"], report["viaGapMil"])
            for rows, grid in ((disk, False), (lines, True), (disk, 1)):
                with self.assertRaises(ValueError):
                    measure_terminal(legs, rows, editor_grid=grid, **limits)
            disk[2]["x2"] = disk[3]["x1"] = disk[3]["x1"]+.000001
            with self.assertRaises(ValueError):
                measure_terminal(legs, disk, editor_grid=True, **limits)

    def test_reject_moved_endpoints_forged_lines_and_changed_bends(self):
        lines = self.candidates()[0]["lines"]
        for i, edit in ((0, dict(x1=20.0001)), (-1, dict(y2=10.0001)), (1, dict(net="P")), (4, dict(width=2)),
                        (6, dict(layer=26)), (0, dict(layer=True)), (1, dict(y2=math.nan)), (1, dict(length=2))):
            bad = deepcopy(lines)
            bad[i].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                measure_terminal(self.legs, bad, **self.limits)
        for bad in (lines[:-1], lines[::-1]):
            with self.assertRaises(ValueError):
                measure_terminal(self.legs, bad, **self.limits)
        lines[3]["x2"] = lines[4]["x1"] = 73
        with self.assertRaisesRegex(ValueError, "geometry"):
            measure_terminal(self.legs, lines, **self.limits)

    def test_source_identity_and_path_order(self):
        for i, edit in ((2, dict(id="N1")), (2, dict(net="P")), (3, dict(layer=26)), (0, dict(layer=27)),
                        (0, dict(coincidentWith="other")), (2, dict(locked=True)), (3, dict(enclosed=True)),
                        (3, dict(widthMil=3.1)), (2, dict(xyMil=[(21, 0), (80, 0)])),
                        (1, dict(xyMil=[(0, 0), (0, 0)]))):
            legs = deepcopy(self.legs)
            legs[1][i].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                terminal_candidates(legs, **self.limits, **self.search)
        self.legs[0].append(track("P2", (135, -8), (100, -8)))
        with self.assertRaisesRegex(ValueError, "intersecting"):
            self.candidates()

    def test_reference_both_islands_full_width_and_only_one_circular_antipad(self):
        full = box(-100, -100, 150, 100)
        for invalid in (full, full-box(78, -2, 102, 22), full-Point(90, 10).buffer(7),
                        self.plane-box(80, 31, 81, 32), self.plane-box(65, -1, 66, 2)):
            for layer in (26, 28):
                with self.subTest(layer=layer), self.assertRaises(ValueError):
                    self.candidates(references=self.limits["references"] | {layer: invalid})
        for ids in ((26,), (26, 27), (26, 28, 30)):
            with self.assertRaises(ValueError):
                self.candidates(references=dict.fromkeys(ids, self.plane))

    def test_tightened_limits_also_apply_on_remeasurement(self):
        lines = self.candidates()[0]["lines"]
        for edit in (dict(spacing=5.1), dict(min_arm_gap=30.01), dict(max_offset=29), dict(max_reserve=13),
                     dict(min_segment=4.3), dict(max_overshoot=11), dict(max_skew_mm=1e-9), dict(pitch=7),
                     dict(obstacles=[(Point(80, 32), 1)]), dict(obstacles=[]), dict(obstacles=[(Point(), 5)]),
                     dict(obstacles=[(Point(20, 20), math.nan)]), dict(via_xy=(89, 10)), dict(nets=("P", "P")),
                     dict(line="N0"), dict(end_line="P0"), dict(max_offset=True), dict(pitch_tolerance=8)):
            with self.subTest(edit=edit):
                with self.assertRaises(ValueError):
                    self.candidates(**edit)
                with self.assertRaises(ValueError):
                    measure_terminal(self.legs, lines, **(self.limits | edit))
        for edit in (dict(chamfers=[]), dict(overshoots=[9]), dict(reserves=[-1]), dict(chamfers=[2.00001])):
            with self.assertRaises(ValueError):
                self.candidates(**edit)

    def test_same_net_shortcut_even_when_centrelines_do_not_cross(self):
        self.legs[1][:1] = [track("N0", (68, 65), (68, 25), 2), track("N4", (68, 25), (0, 25)),
                            track("N5", (0, 25), (0, 0))]
        self.legs[0][0]["xyMil"][0] = (0, -157)
        with self.assertRaisesRegex(ValueError, "retained same-net"):
            self.candidates()

    def test_equal_total_lengths_cannot_hide_increased_local_skew(self):
        # Keep the total length, but move 12 mil of P from the bottom to its far end.
        self.legs[0][0]["xyMil"][0] = (0, -52)
        self.legs[0][1]["xyMil"][1] = (147, -8)
        with self.assertRaisesRegex(ValueError, "local skew"):
            self.candidates()

    def test_four_place_rounding_cannot_create_a_clearance_violation_after_selection(self):
        shift = .000049
        for leg in self.legs:
            for line in leg:
                line["xyMil"] = [(x, y+shift) for x, y in line["xyMil"]]
                line["widthMil"] = 3.0999606
        self.limits["via_xy"] = (90, 10+shift)
        self.assertTrue(self.candidates(spacing=4.89))
        with self.assertRaisesRegex(ValueError, "pair clearance"):
            self.candidates(spacing=4.9)

    def test_retained_copper_may_not_touch_far_via_by_its_edge(self):
        self.legs[1][0]["xyMil"][0] = (90, 19.4)
        with self.assertRaisesRegex(ValueError, "retained trace touches terminal via"):
            self.candidates()
