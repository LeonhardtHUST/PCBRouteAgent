"""Joint constraints and native request binding for paired reference repairs."""

import hashlib
import json
import math
import unittest

from shapely import LineString, Point, box

from route_agent.integrations.lceda.pair import plan_pair
from route_agent.tests.test_lceda_repair import encoded, fixture
from scripts.lceda_pair_repair import propose

BUDGET = dict(step=.25, max_offset=2, max_extra=1.5, margin=.25, max_skew_mm=.00001)


def track(name, y, length=100):
    return [dict(id=name, widthMil=4, locked=False, xyMil=[(0, y), (length, y)])]


class PairTests(unittest.TestCase):
    def setUp(self):
        self.plane = box(-30, -30, 130, 30)
        self.options = dict(legs=[track("N", 0), track("P", 12)], plane=self.plane-box(45, 1, 55, 4),
                            obstacles=lambda i, row: [], spacing=3.5, **BUDGET)

    def test_joint_movement_can_use_the_mates_old_space(self):
        # The lower track must move before the upper trace has enough clearance.
        legs = [track("N", 0), track("P", -8)]
        legs[1][0]["xyMil"].reverse()
        plane = self.plane-box(45, 1, 55, 3)-box(45, -7, 55, -5)
        result = plan_pair(**(self.options | dict(legs=legs, plane=plane, spacing=2.8)))
        self.assertEqual(result["skewAfterMm"], 0)
        self.assertGreaterEqual(result["minPairGapMil"], 2.8)
        self.assertLess(8-4-1.25, 2.8)
        for leg, change in zip(legs, result["changes"], strict=True):
            self.assertEqual(change["offsetMil"], -1.25)
            self.assertEqual(change["gapCount"], 1)
            self.assertEqual(len(change["segments"]), 5)
            start, end = leg[0]["xyMil"]
            path = LineString([start]+[(r["x2"], r["y2"]) for r in change["segments"]])
            self.assertEqual(path.coords[-1], end)
            self.assertGreaterEqual(path.distance(plane.boundary), 2.25)

    def test_tuning_rejects_a_window_that_would_leave_short_end_segments(self):
        options = dict(plane=self.plane, legs=[track("A", 0, 15), track("B", 12, 15.62)])
        with self.assertRaisesRegex(ValueError, "no safe pair"):
            plan_pair(**(self.options | options))

    def test_two_individually_safe_moves_cannot_close_the_pair_gap(self):
        plane = self.plane-box(45, -3, 55, -1)-box(45, 11, 55, 13)
        legs = [track("N", 0), track("P", 10)]
        # Moving just one line leaves 4.75 mil. Together only 3.5 mil remains.
        with self.assertRaisesRegex(ValueError, "no safe pair"):
            plan_pair(**(self.options | dict(legs=legs, plane=plane, spacing=4)))

    def test_retained_off_grid_copper_contributes_to_length(self):
        a, b = track("N", 0), track("P", 12)
        a.append(dict(id="fixed", locked=True, widthMil=4, xyMil=[(100, 0), (100.38001, 0)]))
        b[0]["xyMil"][1] = (101, 12)
        result = plan_pair(**(self.options | dict(plane=self.plane, legs=[a, b])))
        self.assertAlmostEqual(result["skewBeforeMm"], .61999*.0254)
        self.assertEqual(result["changes"][0]["id"], "N")
        self.assertIsNone(result["changes"][1])

    def test_clean_pair_only_lengthens_shorter_track_to_the_nearest_tick(self):
        for order in (0, 1):
            legs = [track("N", 0), track("P", 12)]
            legs[order][0]["xyMil"][1] = (99.38, legs[order][0]["xyMil"][1][1])
            result = plan_pair(**(self.options | dict(plane=self.plane, legs=legs)))
            self.assertIsNone(result["changes"][1-order])
            self.assertAlmostEqual(abs(result["changes"][order]["offsetMil"]), round(.62/(2*(math.sqrt(2)-1)), 4))
            self.assertLess(result["skewAfterMm"], 2e-6)
            with self.assertRaisesRegex(ValueError, "no safe"):
                plan_pair(**(self.options | dict(plane=self.plane, legs=legs, max_skew_mm=1e-9)))

    def test_rejects_unproven_geometry_impossible_budgets_and_locked_copper(self):
        locked = track("P", 12)
        locked[0]["locked"] = True
        for change in (dict(plane=self.plane), dict(plane=self.plane | box(200, 200, 220, 220)),
                       dict(plane=self.plane-box(-5, 1, 10, 4)), dict(legs=[track("N", 0), locked]),
                       dict(step=True), dict(step=.00001), dict(max_extra=.8), dict(margin=-.5),
                       dict(spacing=0), dict(max_offset=1), dict(max_offset=5), dict(max_skew_mm=math.inf),
                       dict(obstacles=lambda i, row: [(Point(49, -4), 1)]),
                       dict(obstacles=lambda i, row: [(Point(49, -4), math.nan)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_pair(**(self.options | change))

    def test_multiple_gapped_tracks_on_one_leg_are_out_of_scope(self):
        first = track("N", 0, 50) + [dict(id="end", widthMil=4, locked=False, xyMil=[(50, 0), (100, 0)])]
        with self.assertRaisesRegex(ValueError, "multiple tracks"):
            plan_pair(**(self.options | dict(legs=[first, track("P", 12)])))


def paired_copy():
    """Synthetic saved PCB, second export and sampled state. No host or project files."""
    original, snap, _ = fixture()
    rows = {k: v for k, v in original.items() if k[0] in ("DOCHEAD", "RULE", "POLY")}
    snap.update(rats=dict(total=0, items=[], hasMore=False), drc=[])
    state = snap["state"]
    state.update(Line=[], Via=[], Pad=[], Component=[], Polyline=[dict(PrimitiveId="outline", Net=None, Layer=11,
                 LineWidth=1, Polygon=dict(polygon=rows["POLY", "outline"]["path"]))])
    for i, layer in enumerate((1, 361, 15, 362, 16, 363, 2)):
        rows["LAYER_PHYS", json.dumps(["LAYER_PHYS", layer])] = dict(thickness=1, zIndex=i)
    rows["LAYER", '["LAYER",1]'] = dict(use=True, locked=False, layerId=1, layerType="TOP")
    for net in ("A", "B", "REF"):
        rows["NET", json.dumps(["NET", net])] = {}
    for net, y in (("A", 0), ("B", 20)):
        rows["LINE", net] = dict(startX=0, startY=y, endX=100, endY=y, width=4, layerId=1, netName=net, locked=False)
        state["Line"].append(dict(PrimitiveId=net, StartX=0, StartY=y, EndX=100, EndY=y, LineWidth=4, Layer=1,
                                  Net=net, PrimitiveLock=False))
    for i, (net, x, y) in enumerate((("A", 0, 0), ("A", 100, 0), ("B", 0, 20), ("B", 100, 20), ("REF", 50, 50))):
        key, layer = f"U{i}", 12 if net == "REF" else 1
        rows["COMPONENT", key] = dict(layerId=1, x=x, y=y, angle=0, locked=False)
        state["Component"].append(dict(PrimitiveId=key, Layer=1, X=x, Y=y, Rotation=0, Designator=key,
                                       Footprint={"uuid": "fp"}, PrimitiveLock=False))
        rows["ATTR", key+"fp"] = dict(parentId=key, key="Footprint", value="fp")
        rows["ATTR", key+"ref"] = dict(parentId=key, key="Designator", value=key)
        rows["PAD_NET", json.dumps(["PAD_NET", key, "1", key])] = dict(padNet=net)
        state["Pad"].append(dict(PrimitiveId=key+key, Layer=layer, Net=net, X=x, Y=y, PadNumber="1", Rotation=0,
                                 Pad=["ELLIPSE", 8, 8], SpecialPad=[], HoleOffsetX=0, HoleOffsetY=0, Metallization=True,
                                 Hole=["ROUND", 4] if layer == 12 else None))
    path = [[-5, -5, 15, -5, 15, 10, -5, 10, -5, -5], [4, .1, 6, .1, 6, .5, 4, .5, 4, .1]]
    rows["POUR", "ref"] = dict(netName="REF", layerId=15, locked=False, order=1)
    rows["POURED", '["POURED","ref"]'] = dict(pourFill=[dict(id="f", fill=True, strokeWidth=0, path=path)])
    state.update(Pour=[dict(PrimitiveId="ref", Layer=15, Net="REF", PrimitiveLock=False)],
                 Poured=[dict(PrimitiveId="ref", Layer=15, PourPrimitiveId="ref",
                              PourFills=[dict(id="f", fill=True, lineWidth=0, path=dict(complexPolygon=path))])])
    snap["source"] = encoded(rows)
    rows["DOCHEAD", "fp"] = dict(docType="FOOTPRINT", uuid="fp")
    for i in range(5):
        rows["PAD", f"U{i}"] = dict(num="1", layerId=12 if i == 4 else 1, padAngle=0, padOffsetX=0, padOffsetY=0,
                                    centerX=0, centerY=0, plated=True, specialPad=[],
                                    defaultPad=dict(padType="ELLIPSE", width=8, height=8),
                                    hole=dict(holeType="ROUND", width=4, height=4) if i == 4 else None)
    return rows, snap


class NativePairTests(unittest.TestCase):
    def test_exact_request_hashes_and_ordered_groups(self):
        rows, snap = paired_copy()
        saved, reopened = encoded(rows).encode(), json.dumps(snap).encode()
        request, evidence = propose(saved, reopened, "B", "A", "REF", **BUDGET)
        self.assertEqual(request.keys(), {"board", "snapshot", "pcb", "changes", "plan"})
        self.assertEqual(request["board"], hashlib.sha256(saved).hexdigest())
        self.assertEqual(request["snapshot"], hashlib.sha256(reopened).hexdigest())
        self.assertEqual(request["changes"], dict(removeLines=["B", "A"], removeVias=[], drills={}, moves={}))
        self.assertEqual(request["plan"]["vias"], [])
        self.assertEqual([r["net"] for r in request["plan"]["lines"]], ["B"]*5+["A"]*5)
        self.assertEqual(evidence["referencePin"], "U4.1")
        self.assertEqual(evidence["referenceLayer"], 15)
        self.assertGreater(evidence["gapBeforeMm"], 0)
        self.assertEqual(evidence["gapAfterMm"], 0)
        self.assertGreaterEqual(min(evidence["minReferenceMarginsMil"]), BUDGET["margin"])
        self.assertIs(evidence["applied"], False)
        self.assertLessEqual(evidence["skewAfterMm"], BUDGET["max_skew_mm"])

    def test_reject_changed_stack_rules_nets_and_unproven_ground(self):
        for fault in ("stack", "rules", "locked", "ungrounded", "net", "outline", "rats"):
            rows, snap = paired_copy()
            if fault == "stack":
                rows["LAYER_PHYS", json.dumps(["LAYER_PHYS", 15])]["thickness"] = 2
            if fault == "rules":
                snap["rules"]["config"]["Spacing"]["Safe Spacing"]["SAFE"]["tables"]["1"]["content"][0][0] *= 2
            if fault == "locked":
                rows["LAYER", '["LAYER",1]']["locked"] = True
            if fault == "ungrounded":
                rows["PAD", "U4"]["unusedInnerLayers"] = [15]
            if fault == "net":
                snap["state"]["Line"][1]["Net"] = "A"
            if fault == "outline":
                snap["state"]["Polyline"][0]["LineWidth"] = 3
            if fault == "rats":
                snap["rats"]["total"] = 1
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                propose(encoded(rows).encode(), json.dumps(snap).encode(), "A", "B", "REF", **BUDGET)
