"""Native review uses actual missing annuli, independent ground evidence and frozen fills."""
import copy
import json
import unittest
from unittest.mock import patch

from shapely import LineString, Point, box

from scripts import lceda_native_returns as native


class NativeReturnTests(unittest.TestCase):
    def setUp(self):
        self.signal = dict(X=0, Y=0, Diameter=18, diskDrillMil=8, unused=[15, 32], PrimitiveId="S")
        self.ground = dict(X=30, Y=0, Diameter=18, diskDrillMil=8, unused=[20], PrimitiveId="G")
        self.plane = box(-100, -100, 100, 100) - Point(0, 0).buffer(13, quad_segs=32)
        self.planes = {15: self.plane, 32: self.plane}
        self.path = dict(via=self.signal, lines=[dict(layer=1, widthMil=4, xyMil=[(-45, 0), (0, 0)])])
        self.port = dict(layer=1, xyMil=(-45, 0))
        self.rules = {15: ({native.ZONE: 6.3}, {native.ZONE: 5})}

    def project(self):
        return native._project(self.path, self.port, 15, self.plane, self.rules)[1]

    def test_missing_ring_uses_actual_drill_gap_and_records_antipad_length(self):
        result = self.project()
        self.assertFalse(result["hasRing"])
        self.assertAlmostEqual(result["requiredCenterMm"], 9 * native.MIL)
        self.assertAlmostEqual(result["excludedCenterlineMm"], 13 * native.MIL)
        self.signal["unused"].remove(15)
        with self.assertRaisesRegex(ValueError, "barrel"):
            self.project()

    def test_unrelated_slot_and_drill_clearance_are_not_excluded(self):
        self.plane -= box(-25, 1.5, -24, 3)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.project()
        self.rules[15][1][native.ZONE] = 9
        with self.assertRaisesRegex(ValueError, "barrel"):
            self.project()

    def test_bend_cap_may_cross_only_its_own_measured_antipad(self):
        # The outside of this 90-degree bend is covered only by the round cap.
        self.path["lines"] = [
            dict(layer=1, widthMil=4, xyMil=[(-14, 30), (-14, 0)]),
            dict(layer=1, widthMil=4, xyMil=[(-14, 0), (0, 0)])]
        self.port["xyMil"] = (-14, 30)
        self.assertAlmostEqual(self.project()["excludedCenterlineMm"], 13 * native.MIL)
        self.plane -= box(-15.2, -1.2, -15.1, -1.1)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.project()

    def test_reject_slot_joined_to_signal_antipad(self):
        self.plane -= box(-18, -.1, -12, .1)
        with self.assertRaisesRegex(ValueError, "unverified circular"):
            self.project()

    def test_both_annuli_and_same_ground_pad_required(self):
        trace = dict(layer=1, xyMil=((30, 0), (60, 0)), id="line", lengthMm=30 * native.MIL)
        pad = dict(Layer=1, Pad=["RECT", 15, 10], X=60, Y=0, diskHole=None, SpecialPad=[], pin="U.1", PrimitiveId="P")
        ref = dict(vias=[self.ground], lines=[trace], pads=[pad])
        self.assertEqual(native._grounded(ref, self.planes)["pin"], "U.1")
        self.ground["unused"].append(32)
        with self.assertRaisesRegex(ValueError, "pad contact"):
            native._grounded(ref, self.planes)
        self.ground["unused"].remove(32)
        pad["Layer"] = 2
        with self.assertRaisesRegex(ValueError, "pad contact"):
            native._grounded(ref, self.planes)

    def test_new_site_search_and_hard_intermediate_plane(self):
        original = copy.deepcopy(self.ground)
        board = box(-90, -90, 90, 90)
        obstacles = [(Point(0, 0), 23, "Via", "signal")]
        point, _ = native._search(self.signal, self.ground, self.planes, board, 20, obstacles, 40, False)
        self.assertGreaterEqual(point["distanceMm"], 23 * native.MIL)
        self.assertLessEqual(point["distanceMm"], 40 * native.MIL)
        self.assertEqual(self.ground, original)
        obstacles.append((board, 9, "zone 20", "foreign"))
        blocked, failed = native._search(self.signal, self.ground, self.planes, board, 20, obstacles, 40, False)
        self.assertIsNone(blocked)
        self.assertGreater(failed["zone 20"], 0)

    def test_pair_distance_and_obstacles_apply_after_rounding(self):
        a, b = (0, 0), (40, 30)
        self.assertEqual(native._pair_sites(a, b, 24), [])
        self.assertEqual(native._pair_sites(a, b, 25), [(20, 15)])
        with self.assertRaisesRegex(ValueError, "coincident"):
            native._pair_sites(a, a, 30)
        peer = dict(self.signal, X=40, Y=30)
        args = self.signal, self.ground, self.planes, box(-90, -90, 90, 90), 20
        point, _ = native._search(*args, [(Point(20, 15), 1, "Track", "T")], 30, False, peer=peer)
        xy = Point(point["xMil"], point["yMil"])
        self.assertGreaterEqual(xy.distance(Point(20, 15)), 1)
        for signal in (a, b):
            self.assertLessEqual(xy.distance(Point(signal)), 30)
        point, failed = native._search(*args, [], 30, True, peer=peer)
        self.assertIsNone(point)
        self.assertEqual(failed["mate distance"], 1)
        with self.assertRaisesRegex(ValueError, "mate"):
            native.review(b"", b"", "N", "GND", 1, mate="N")

    def test_existing_site_must_be_in_bounds_and_on_both_islands(self):
        board = box(-50, -50, 50, 50)
        for bound, edge, valid in ((30, 10, True), (29, 10, False), (30, 21, False)):
            result, _ = native._search(self.signal, self.ground, self.planes, board, edge, [], bound, True)
            self.assertEqual(result is not None, valid)
        self.planes[32] -= box(28, 0, 33, 1)
        result, failed = native._search(self.signal, self.ground, self.planes, board, 10, [], 30, True)
        self.assertIsNone(result)
        self.assertEqual(failed["projected islands"], 1)

    def test_only_same_net_endpoints_can_land_inside_proposed_ring(self):
        board = box(-100, -100, 100, 100)
        point = (30.1234, 7.125)
        islands = {layer: Point(point).buffer(9.06, quad_segs=48) for layer in (15, 32)}
        line = LineString([point, (52, 7.125)])
        for kind, permitted in (("reference endpoint", True), ("Track", False)):
            obstacle = (line, 16, kind, "line")
            site, _ = native._search(self.signal, self.ground, islands, board, 10, [obstacle], 40, False)
            self.assertEqual(site is not None, permitted)
            if site:
                self.assertEqual((site["xMil"], site["yMil"]), point)

    def test_no_shared_barrel_uses_verified_defaults_on_separately_grounded_islands(self):
        ground = dict(vias=[], lines=[], pads=[])
        for index, sign in enumerate((1, -1)):
            via = dict(self.ground, X=30*sign, unused=[[32], [15]][index], PrimitiveId=f"G{index}")
            ground["vias"].append(via)
            ground["lines"].append(dict(layer=index+1, xyMil=((30*sign, 0), (60*sign, 0)),
                                        id=f"line{index}", lengthMm=30 * native.MIL))
            ground["pads"].append(dict(Layer=index+1, Pad=["RECT", 15, 10], X=60*sign, Y=0, diskHole=None,
                                       SpecialPad=[], pin=f"U.{index+1}", PrimitiveId=f"P{index}"))
        sizes = dict(viaOuterdiameterDefault=18 * native.MIL, viaInnerdiameterDefault=8 * native.MIL)
        distance, key, template, anchors = native._select_return(self.signal, ground, self.planes, sizes)
        self.assertIsNone(distance)
        self.assertIsNone(key)
        self.assertEqual(template, dict(Diameter=18, diskDrillMil=8, unused=[]))
        self.assertEqual({k: v["via"] for k, v in anchors.items()}, {"15": "G0", "32": "G1"})
        result, _ = native._search(self.signal, template, self.planes, box(-90, -90, 90, 90),
                                   20, [(Point(0, 0), 23, "Via", "signal")], 40, False)
        self.assertIsNotNone(result)
        ground["pads"].pop()
        with self.assertRaisesRegex(ValueError, "ground pad contact"):
            native._select_return(self.signal, ground, self.planes, sizes)

    def test_no_grounded_return_reports_reason_instead_of_iterator_failure(self):
        state = dict(Polyline=[dict(PrimitiveId="B", Layer=11, LineWidth=1,
                                    Polygon={"polygon": [-80, -80, 80, -80, 80, 80, -80, 80]})], Pad=[], Poured=[])
        disk = {("POLY", "B"): dict(path=state["Polyline"][0]["Polygon"]["polygon"], layerId=11, width=1)}
        data = dict(CLK=dict(vias=[self.signal]), GND=dict(vias=[], lines=[], pads=[]))
        proof = dict(ratlines=0, drcCategories={}, diskLines=2, sourceCounts=dict(VIA=1))
        extracted = data, {}, [1, 361, 15, 362, 32, 363, 2], {}, proof
        self.path["ports"] = [self.port, dict(self.port, layer=2)]
        self.path["lines"].append(dict(self.path["lines"][0], layer=2))
        self.rules[32] = self.rules[15]
        with (patch.object(native.native.geometry, "extract", return_value=extracted),
              patch.object(native.native.geometry, "documents", return_value=("pcb", {"pcb": disk})),
              patch.object(native, "_rules", return_value=(self.rules, 8, {})),
              patch.object(native.native, "route", return_value=self.path),
              patch.object(native.native, "planes", return_value=self.planes)):
            result = native.review(b"", json.dumps(dict(state=state, rules={"config": {}})).encode(), "CLK", "GND", 1)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("ground pad contact", result["reason"])
        self.assertNotIn("candidate", result)

    def test_conditional_repour_defers_only_bound_fill_shapes(self):
        board, key = box(-80, -80, 80, 80), "owner"
        frozen = [(board, 5, "zone 20", key), (board, 3, "thermal 20", key)]
        fixed = [(Point(0, 0), 22, "Via", "S"), (board, 14, "Track", "T")]
        hard, rebuild = native._repour_search(fixed + frozen, {key})
        self.assertEqual((hard, rebuild), (fixed, frozen))
        with self.assertRaisesRegex(ValueError, "unbound"):
            native._repour_search(frozen, set())
        with self.assertRaisesRegex(ValueError, "omission"):
            native.review(b"", b"", "CLK", "GND", 1, trial_omit="G", repour_size=(18, 8))

    def test_repour_requires_unlocked_stack_and_full_lands(self):
        layers = [1, 15, 32, 2]
        snapshot = dict(layers=[dict(id=k, layerStatus=1, locked=False) for k in layers],
                        state={"Pour": [dict(PrimitiveLock=False)]})
        self.assertEqual(native._pending_pours(snapshot, layers, (18, 8)),
                         dict(Diameter=18, diskDrillMil=8, unused=[]))
        for size in ((8, 18), (True, 8), (18.00001, 8), (18, float("nan"))):
            with self.assertRaises(ValueError):
                native._pending_pours(snapshot, layers, size)
        for field, key in ((snapshot["layers"][1], "locked"), (snapshot["state"]["Pour"][0], "PrimitiveLock")):
            with patch.dict(field, {key: True}), self.assertRaises(ValueError):
                native._pending_pours(snapshot, layers, (18, 8))
