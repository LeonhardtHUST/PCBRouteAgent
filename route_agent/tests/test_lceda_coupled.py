"""Checks for paired bends, finite overlap and length matching on copied geometry."""

import hashlib
import json
import math
import unittest
from copy import deepcopy
from itertools import pairwise, product

from shapely import LineString, Point, box

from route_agent.integrations.lceda.coupled import plan_coupled, plan_matched
from route_agent.tests.test_lceda_pair import BUDGET, paired_copy, track
from route_agent.tests.test_lceda_repair import encoded
from scripts.lceda_coupled import propose


def coordinates(change):
    rows = change["segments"]
    return [(rows[0]["x1"], rows[0]["y1"])] + [(r["x2"], r["y2"]) for r in rows]


class CoupledTests(unittest.TestCase):
    def setUp(self):
        self.plane = box(-30, -60, 130, 130)
        self.options = dict(legs=[track("A", 0), track("B", 8)], plane=self.plane,
                            line="A", mate_line="B", start=40, end=60, offset=3, margin=.25, gap=4,
                            obstacles=lambda i, row: [], spacing=3.5)

    def test_finite_normal_gaps_both_directions_and_reversed_sources(self):
        for vertical, reverse_a, reverse_b, offset, side in product((True, False), (True, False), (True, False), (-3, 3), (-8, 8)):
            legs = deepcopy(self.options["legs"])
            legs[1] = track("B", side)
            for leg, reverse in zip(legs, (reverse_a, reverse_b), strict=True):
                if vertical:
                    leg[0]["xyMil"] = [(y, x) for x, y in leg[0]["xyMil"]]
                if reverse:
                    leg[0]["xyMil"].reverse()
            result = plan_coupled(**(self.options | dict(legs=legs, offset=offset)))
            self.assertEqual(result["skewAfterMm"], 0)
            self.assertGreater(min(result["projectedOverlapsMil"]), 0)
            self.assertAlmostEqual(abs(result["axialShiftMil"]), 8*(math.sqrt(2)-1), delta=.0001)
            paths = []
            for change, leg in zip(result["changes"], legs, strict=True):
                points = coordinates(change)
                self.assertEqual([points[0], points[-1]], leg[0]["xyMil"])
                self.assertEqual(len(points), 6)
                self.assertTrue(all(round(a, 4) == a for p in points for a in p))
                self.assertEqual(change["offsetMil"], offset)
                for i, ((x, y), (u, v)) in enumerate(pairwise(points)):
                    if i in (1, 3):
                        self.assertAlmostEqual(abs(u-x), abs(v-y))
                    else:
                        self.assertEqual(x if vertical else y, u if vertical else v)
                paths.append(points)
            if reverse_a != reverse_b:
                paths[1].reverse()
            for x, y, gap in zip(*map(pairwise, paths), result["normalGapsMil"], strict=True):
                self.assertAlmostEqual(LineString(x).distance(LineString(y))-4, gap)
                self.assertAlmostEqual(gap, 4, delta=.0002)
            self.assertAlmostEqual(LineString(paths[0]).distance(LineString(paths[1]))-4, 4)

    def test_nearest_length_tick_respects_gap_and_width(self):
        for shorter, offset in product((0, 1), (-3, 4)):
            legs = deepcopy(self.options["legs"])
            legs[shorter][0]["xyMil"][1] = (99.9999, shorter*8)
            result = plan_coupled(**(self.options | dict(legs=legs, offset=offset)))
            excursions = [abs(c["offsetMil"]) for c in result["changes"]]
            self.assertLessEqual(max(excursions), 4)
            self.assertAlmostEqual(excursions[shorter]-excursions[1-shorter], .0001)
            self.assertLess(result["skewAfterMm"], result["skewBeforeMm"])
            self.assertGreaterEqual(result["minPairGapMil"], 4-.0002)
            with self.assertRaisesRegex(ValueError, "skew"):
                plan_coupled(**(self.options | dict(legs=legs, max_skew_mm=1e-9)))

    def test_equal_excursions_when_tuning_would_violate_design_clearance(self):
        opts = self.options | dict(spacing=4)
        opts["legs"][0][0]["xyMil"][1] = (99.9999, 0)
        result = plan_coupled(**opts)
        self.assertEqual([c["offsetMil"] for c in result["changes"]], [3, 3])
        self.assertAlmostEqual(result["minPairGapMil"], 4)
        with self.assertRaisesRegex(ValueError, "skew"):
            plan_coupled(**opts, max_skew_mm=1e-6)

    def test_independent_fanout_tuning_then_coupled_bends(self):
        # A large mismatch needs an independent fanout edit. Keep that edit
        # separate from the two-track request and recheck the resulting geometry.
        a, b = self.options["legs"]
        a.append(dict(id="fan", widthMil=4, locked=False, xyMil=[(0, 0), (0, -39.38)]))
        b.append(dict(id="other", widthMil=4, locked=False, xyMil=[(0, 8), (0, 48)]))
        with self.assertRaisesRegex(ValueError, "skew"):
            plan_coupled(**self.options)
        options = self.options | BUDGET | dict(fanouts=["fan"])
        with self.assertRaisesRegex(ValueError, "no safe"):
            plan_matched(**(options | dict(max_extra=.5)))
        with self.assertRaisesRegex(ValueError, "coupled segment"):
            plan_matched(**(options | dict(fanouts=["A"])))
        tuned = plan_matched(**options)
        self.assertAlmostEqual(abs(tuned["originalMm"][0]-tuned["originalMm"][1]), .62*.0254)
        fan, = tuned["fanout"]
        self.assertEqual(fan["id"], "fan")
        result = tuned["coupled"]
        self.assertLess(result["skewAfterMm"], .00001)
        self.assertGreaterEqual(result["minPairGapMil"], 4-.0002)
        self.assertEqual([r["id"] for r in result["changes"]], ["A", "B"])

    def test_fanout_search_preserves_gap_above_rule_minimum(self):
        a, b = self.options["legs"]
        a.append(dict(id="short", widthMil=4, locked=False, xyMil=[(0, 0), (-39.38, 0)]))
        b.append(dict(id="long", widthMil=4, locked=False, xyMil=[(0, 8), (-40, 8)]))
        opts = self.options | BUDGET | dict(fanouts=["short"], spacing=3, plane=box(-80, -10, 130, 130))
        result = plan_matched(**opts)
        self.assertLess(result["fanout"][0]["offsetMil"], 0)
        self.assertGreaterEqual(result["coupled"]["minPairGapMil"], 4-.0002)

    def test_already_matched_no_extra_trim(self):
        result = plan_matched(**(self.options | BUDGET | dict(fanouts=[])))
        self.assertEqual(result["fanout"], [])
        self.assertEqual(result["coupled"]["skewAfterMm"], 0)
        self.assertEqual(plan_coupled(**(self.options | dict(max_skew_mm=.001)))["skewAfterMm"], 0)

    def test_reject_invalid_geometry_obstacles_and_uncovered_copper(self):
        locked = track("B", 8)
        locked[0]["locked"] = True
        diagonal = track("B", 8)
        diagonal[0]["xyMil"][1] = (100, 8.1)
        for edit in (dict(line="other"), dict(mate_line="A"), dict(legs=[track("A", 0), locked]),
                     dict(legs=[track("A", 0), diagonal]), dict(offset=0), dict(offset=4.0001),
                     dict(start=.1), dict(end=97), dict(end=41), dict(offset=2), dict(offset=3.00001),
                     dict(gap=4.0001), dict(spacing=4.0001), dict(spacing=math.nan), dict(margin=-.1),
                     dict(max_skew_mm=math.inf), dict(max_skew_mm=True),
                     dict(plane=self.plane-box(50, 4.8, 51, 5)), dict(plane=self.plane-box(-1, -1, 1, 1)),
                     dict(obstacles=lambda i, row: [(Point(45, 13), .5)]),
                     dict(obstacles=lambda i, row: [(Point(0, 20), math.nan)])):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                plan_coupled(**(self.options | edit))

    def test_retained_fanout_cannot_narrow_the_gap(self):
        a, b = self.options["legs"]
        a.append(dict(id="first", widthMil=4, locked=False, xyMil=[(0, 0), (-4, 0)]))
        b.append(dict(id="second", widthMil=4, locked=False, xyMil=[(0, 8), (-4, 8)]))
        b[-1]["widthMil"] = 4.5
        with self.assertRaisesRegex(ValueError, "gap narrowed"):
            plan_coupled(**self.options)


def tight_copy():
    rows, snap = paired_copy()
    state = snap["state"]
    for i in (2, 3):
        rows["COMPONENT", f"U{i}"]["y"] = state["Pad"][i]["Y"] = state["Component"][i]["Y"] = 10
    rows["LINE", "B"].update(startY=10, endY=10)
    state["Line"][1].update(StartY=10, EndY=10)
    # Remove the fixture's reference gap from the shared fill.
    state["Poured"][0]["PourFills"][0]["path"]["complexPolygon"].pop()
    snap["source"] = encoded({k: v for k, v in rows.items() if k[0] != "PAD" and k != ("DOCHEAD", "fp")})
    return rows, snap


class NativeCoupledTests(unittest.TestCase):
    options = dict(net="A", mate="B", reference="REF", line="A", mate_line="B",
                   start=40, end=60, offset=3.5, margin=.25, gap=6)

    def test_native_pair_contract(self):
        rows, snap = tight_copy()
        saved, reopened = encoded(rows).encode(), json.dumps(snap).encode()
        request, plan = propose(saved, reopened, **self.options)
        self.assertEqual(request.keys(), {"board", "snapshot", "pcb", "changes", "plan"})
        self.assertEqual(request["board"], hashlib.sha256(saved).hexdigest())
        self.assertEqual(request["snapshot"], hashlib.sha256(reopened).hexdigest())
        self.assertEqual(request["changes"], dict(removeLines=["A", "B"], removeVias=[], moves={}, drills={}))
        self.assertEqual([r["net"] for r in request["plan"]["lines"]], ["A"]*5+["B"]*5)
        self.assertEqual(request["plan"]["vias"], [])
        self.assertEqual(plan["referencePin"], "U4.1")
        self.assertEqual(plan["gapBeforeMm"], plan["gapAfterMm"])
        self.assertGreaterEqual(min(plan["minReferenceMarginsMil"]), .25)
        self.assertIs(plan["applied"], False)

    def test_reject_stale_or_locked_copper(self):
        for fault in ("stack", "rule", "line", "pad", "locked", "outline", "reference"):
            rows, snap = tight_copy()
            if fault == "stack":
                rows["LAYER_PHYS", json.dumps(["LAYER_PHYS", 15])]["thickness"] = 2
            elif fault == "rule":
                snap["rules"]["config"]["Spacing"]["Safe Spacing"]["SAFE"]["tables"]["1"]["content"][0][0] *= .5
            elif fault == "line":
                rows["LINE", "A"]["endY"] = .01
            elif fault == "pad":
                snap["state"]["Pad"][0]["Net"] = "B"
            elif fault == "locked":
                snap["state"]["Line"][0]["PrimitiveLock"] = True
            elif fault == "outline":
                snap["state"]["Polyline"][0]["LineWidth"] = 3
            elif fault == "reference":
                rows["PAD", "U4"]["unusedInnerLayers"] = [15]
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                propose(encoded(rows).encode(), json.dumps(snap).encode(), **self.options)
