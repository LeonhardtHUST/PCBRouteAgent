"""Geometry-only checks for two fixed port-to-via paths on each surface."""

import math
import unittest
from copy import deepcopy
from itertools import product

from shapely import LineString, Point, box

from route_agent.integrations.lceda.repair import MIL
from route_agent.integrations.lceda.transition import measure_transition, transition_candidates


def track(key, start, end, layer=1):
    return dict(id=key, net=key[0], layer=layer, xyMil=[start, end], widthMil=6, locked=len(key) > 1)


def point_pair(line):
    return (line["x1"], line["y1"]), (line["x2"], line["y2"])


def terminals(i, row):
    x = i*20
    yield box(x-5, 65, x+5, 95), .15, "terminal"
    yield box(15-x, 65, 25-x, 95), 3.65
    if i:
        yield Point(20, 0), 10, "terminal"


class TransitionTests(unittest.TestCase):
    def setUp(self):
        self.legs = [
            [track("P", (0, 20), (0, 80)), track("P1", (-20, 0), (0, 20)),
             track("P2", (-40, 0), (-20, 0)), track("P3", (-40, 0), (-40, -40), 2)],
            [track("N", (20, 0), (20, 80)), track("N1", (20, 0), (20, -40), 2)],
        ]
        self.limits = dict(nets=("P", "N"), line="P", mate_line="N", tune_line="N",
                           spacing=3.5, max_offset=18, max_skew_mm=.00001, obstacles=terminals)
        self.search = dict(gaps=(6,), leads=(2,), tails=(20,), chamfers=((1, 5, 3),), tune_leads=(17,), sides=(1,))

    def candidates(self, **edits):
        return transition_candidates(self.legs, **(self.limits | self.search | edits))

    def test_independent_full_lengths_and_projection_on_the_original_copy(self):
        self.legs[0][-1]["lengthMm"] = 1e6  # A stale summary cannot alter the match.
        before = deepcopy(self.legs)
        plans = self.candidates(gaps=(6, 7, 8), leads=(2, 3), tails=(20, 5))
        self.assertEqual(len(plans), 6)  # The other six would bend inside the terminal pads.
        self.assertEqual(self.legs, before)
        for plan in plans:
            lines = plan["lines"]
            self.assertEqual(plan["removeLines"], ["P", "N"])
            self.assertEqual(plan["segmentCounts"], [5, 11])
            self.assertEqual(plan["trunkIndices"], [2, 13])
            report = measure_transition(self.legs, lines, gap=plan["gapMil"], **self.limits)
            self.assertEqual(report, {k: v for k, v in plan.items() if k != "lines"})
            self.assertAlmostEqual(report["skewBeforeMm"], math.hypot(20, 20)*MIL)
            self.assertLessEqual(report["skewAfterMm"], self.limits["max_skew_mm"])
            p, n = [LineString(point_pair(lines[k])) for k in report["trunkIndices"]]
            self.assertAlmostEqual(p.distance(n)-6, plan["gapMil"])
            self.assertAlmostEqual(p.length, n.length)
            self.assertAlmostEqual(report["projectedOverlapMil"], p.length)
            self.assertAlmostEqual(report["minPairGapMil"], plan["gapMil"])
            for i, parts in enumerate([lines[:5], lines[5:]]):
                first, *retained = self.legs[i]
                self.assertEqual(point_pair(parts[0])[0], first["xyMil"][0])
                self.assertEqual(point_pair(parts[-1])[1], first["xyMil"][1])
                length = sum(math.dist(*point_pair(s)) for s in parts) + sum(math.dist(*s["xyMil"]) for s in retained)
                self.assertAlmostEqual(report["afterMm"][i], length*MIL)
                self.assertAlmostEqual(report["uncoupledMm"][i], (length-p.length)*MIL)

    def test_off_grid_anchors_reflections_and_reversed_source_directions(self):
        for axis, turn, reverse, swap, flip in product((0, 1), (-1, 1), (False, True), (False, True), (-1, 1)):
            legs = deepcopy(self.legs)
            for leg in legs:
                for row in leg:
                    points = [(x*flip+.1234567, y*turn) for x, y in row["xyMil"]]
                    row["xyMil"] = [p[::-1] if axis else p for p in points]
                if reverse == (leg[0]["id"] == "N"):
                    leg[0]["xyMil"].reverse()
            if swap:
                legs.reverse()
            a, b = (leg[0]["id"] for leg in legs)
            options = self.limits | self.search | dict(nets=[a, b], line=a, mate_line=b, sides=(flip,), obstacles=lambda *_: [])
            plan, = transition_candidates(legs, **options)
            self.assertAlmostEqual(plan["projectedOverlapMil"], 30)
            self.assertAlmostEqual(plan["normalGapMil"], 6)
            self.assertEqual(plan["side"], flip)
            for leg, k in zip(legs, plan["trunkIndices"], strict=True):
                row = leg[0]
                self.assertEqual(plan["lines"][k]["net"], row["id"])
                self.assertAlmostEqual(math.dist(*point_pair(plan["lines"][k])), 30)
                parts = [s for s in plan["lines"] if s["net"] == row["id"]]
                self.assertEqual([point_pair(parts[0])[0], point_pair(parts[-1])[1]], row["xyMil"])

    def test_projected_overlap_budget_applies_to_search_and_remeasurement(self):
        plan, = self.candidates(gaps=(6, 7), min_overlap=31)
        self.assertEqual(plan["gapMil"], 7)
        with self.assertRaisesRegex(ValueError, "projected"):
            measure_transition(self.legs, plan["lines"], gap=7, min_overlap=31.1, **self.limits)

    def test_search_checks_clearance_and_uniform_motion_on_the_export_grid(self):
        for leg in self.legs:
            for row in leg:
                row["xyMil"] = [(x+.0000472, y) for x, y in row["xyMil"]]
        plan, = self.candidates()
        self.assertAlmostEqual(plan["lines"][0]["x1"], .0000472)
        # Barely clear on the source, too close at the four-place LINE position.
        with self.assertRaisesRegex(ValueError, "obstacle clearance"):
            self.candidates(obstacles=lambda i, _: [] if i else [(Point(-2.99998, 21), 0.)])
        self.legs[1][0]["xyMil"][-1] = (20.0000472, 80.00002)
        with self.assertRaisesRegex(ValueError, "nonuniform"):
            self.candidates()

    def test_fold_cannot_encroach_on_the_requested_pair_gap(self):
        for row in self.legs[1]:
            row["xyMil"] = [(27, y) for _, y in row["xyMil"]]
        with self.assertRaisesRegex(ValueError, "pair gap"):
            self.candidates(gaps=(10,), sides=(-1,), obstacles=lambda *_: [])

    def test_reject_forged_geometry_and_claims(self):
        plan, = self.candidates()
        for k, edit in ((5, dict(net="P")), (0, dict(width=4)), (4, dict(y2=79.9999)),
                        (15, dict(layer=True)), (0, dict(layer=2)), (1, dict(x2=math.nan)),
                        (6, dict(x1=21)), (9, dict(length=10))):
            lines = deepcopy(plan["lines"])
            lines[k].update(edit)
            with self.subTest(change=edit), self.assertRaises(ValueError):
                measure_transition(self.legs, lines, gap=6, **self.limits)
        for gap, lines in ((6, plan["lines"][:-1]), (7, plan["lines"]), (6, plan["lines"][::-1])):
            with self.assertRaises(ValueError):
                measure_transition(self.legs, lines, gap=gap, **self.limits)
        lines = deepcopy(plan["lines"])
        # Keep both segment lengths and the gap but move just one plateau along
        # its axis. A nearest-distance-only check would report a perfect match.
        for k in range(4):
            lines[k]["y2"] += 1
            lines[k+1]["y1"] += 1
        with self.assertRaisesRegex(ValueError, "symmetric"):
            measure_transition(self.legs, lines, gap=6, **self.limits)

    def test_blocked_launch_foreign_copper_and_same_net_shortcuts(self):
        for edits in (dict(obstacles=lambda *_: [(Point(36, 10), 1)]),
                      dict(obstacles=lambda *_: [(Point(0, 0), math.nan)]),
                      dict(obstacles=lambda *_: [(Point(20, 0), 6, "terminal")]),
                      dict(tails=(12,)), dict(tune_leads=(13,)), dict(chamfers=((7, 4, 2),)),
                      dict(tune_leads=(6,), obstacles=lambda *_: []), dict(tune_leads=(19,)),
                      dict(max_offset=15), dict(spacing=7), dict(gaps=(14,)), dict(gaps=(6.00001,)),
                      dict(max_skew_mm=1e-10), dict(max_skew_mm=True), dict(sides=(0,)),
                      dict(tune_line="P"), dict(mate_line="P"), dict(nets=("P", "P"))):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.candidates(**edits)

    def test_reject_malformed_or_locked_sources_and_intersections(self):
        for edit in (dict(id="P1"), dict(net="N"), dict(enclosed=True), dict(locked=True),
                     dict(layer=2), dict(xyMil=[(0, 20), (1, 80)]), dict(widthMil=-1)):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                legs = deepcopy(self.legs)
                legs[0][0].update(edit)
                transition_candidates(legs, **self.search, **self.limits)
        # The retained return crosses its own via launch in the interior.
        self.legs[0].extend([track("P4", (0, 80), (-30, 80)), track("P5", (-30, 80), (-30, -10))])
        with self.assertRaisesRegex(ValueError, "intersecting"):
            self.candidates()

    def test_reject_shortcut_to_retained_copper_without_a_centreline_crossing(self):
        # The old verticals are 7 mil apart. Moving 2 mil towards the mate would
        # now overlap an earlier 6 mil track by 1 mil despite disjoint axes.
        self.legs[0][1:] = [track("P1", (0, 10), (0, 20)), track("P2", (7, 10), (0, 10)),
                            track("P3", (7, 30), (7, 10)), track("P4", (7, 30), (7, -22), 2)]
        with self.assertRaisesRegex(ValueError, "retained same-net"):
            self.candidates(gaps=(10,))

    def test_minimum_pair_gap_includes_the_untouched_surface(self):
        self.legs[0][-1]["xyMil"][1] = (20, -20)
        with self.assertRaisesRegex(ValueError, "pair clearance"):
            self.candidates(max_offset=40)
