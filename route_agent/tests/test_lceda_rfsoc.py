"""RFSoC conversion and readback tests without external boards or an editor."""

import math
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from shapely import Polygon, box, union_all

from scripts import prepare_lceda_rfsoc as board
from scripts.lceda_rfsoc_readback import compare_drc, covering_land, readback, short_lines


def zone(priority, net, *layers):
    return ["zone", ["uuid", f"zone_{net}"], ["net", net], ["layers", *layers],
            ["priority", priority], ["connect_pads", "yes", ["clearance", .16]], ["min_thickness", .16],
            ["polygon", ["pts", ["xy", 0, 0], ["xy", 1, 0], ["xy", 1, 2], ["xy", 0, 2]]]]


class RfsocFixtureTests(unittest.TestCase):
    def test_pinned_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "board"
            source.write_bytes(b"unchanged")
            expected = board.digest(b"unchanged")
            self.assertEqual(board.frozen(source, expected), "unchanged")
            source.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                board.frozen(source, expected)

    def test_roundrect_is_percent_of_half_the_short_side(self):
        pad = ["pad", "A9", "smd", "roundrect", ["at", 1.25, -.75, 180], ["size", .43, .43],
               ["layers", "F.Cu", "F.Mask", "F.Paste"], ["roundrect_rratio", .4997209302]]
        body = board.pad_body(pad, 90, False)
        self.assertEqual(body["padAngle"], 90)
        shape = body["defaultPad"]
        self.assertEqual(shape["padType"], "RECT")
        self.assertAlmostEqual(shape["radius"], 99.94418604)
        self.assertAlmostEqual(.0254 * shape["width"] * shape["radius"] / 200, .21488, places=8)
        bottom = board.pad_body(pad, 90, True)
        self.assertEqual(bottom["padAngle"], 270)
        self.assertEqual(bottom["centerY"], -body["centerY"])
        self.assertEqual(bottom["centerX"], body["centerX"])

    def test_two_sided_padstack_and_thermal(self):
        pad = ["pad", "1", "thru_hole", "rect", ["at", 0, 0], ["size", 1.524, 1.524], ["drill", .9398],
               ["layers", "*.Cu", "F.Mask"], ["zone_connect", 1], ["thermal_gap", .254], ["thermal_bridge_width", .381],
               ["padstack", ["layer", "Inner", ["shape", "circle"], ["size", 0, 0]],
                ["layer", "B.Cu", ["shape", "circle"], ["size", 1.524, 1.524]]]]
        body = board.pad_body(pad, 0, False)
        self.assertEqual(body["hole"]["width"], 37)
        self.assertEqual(body["unusedInnerLayers"], list(range(15, 33)))
        self.assertEqual(body["defaultPad"]["padType"], "RECT")
        self.assertEqual(body["specialPad"], [dict(startLayer=2, endLayer=2, pad=dict(padType="ELLIPSE", width=60, height=60))])
        self.assertEqual((body["connectMode"], body["spokeWidth"], body["spokeSpace"]), ("DIVERGENCE", 15, 10))
        pad[-1][1][-1][1] = 1
        with self.assertRaisesRegex(ValueError, "layer-specific"):
            board.pad_body(pad, 0, False)

    def test_thermal_union_matches_source_to_one_nm(self):
        fp = ["footprint", "my-footprints:TPS51200DRCT_DRC0010J"]
        parts = [(0, 0, 1.65, 2.4), *((x, y, .25, .5) for x in (-.25, .25) for y in (-1.45, 1.45))]
        for x, y, w, h in parts:
            fp.append(["pad", "11", "smd", "rect", ["at", x, y, 180], ["size", w, h],
                       ["net", "GND"], ["layers", "F.Cu", "F.Mask"]])
        ring = board.thermal_land(fp)["path"]
        coords = ring[:2] + ring[3:]
        actual = Polygon([(round(x * 25400), round(-y * 25400)) for x, y in zip(coords[::2], coords[1::2])])
        source = union_all([box(round((x-w/2)*1e6), round((y-h/2)*1e6), round((x+w/2)*1e6), round((y+h/2)*1e6))
                            for x, y, w, h in parts])
        self.assertTrue(source.equals(actual))
        fp[-1][-2][1] = "other"
        with self.assertRaisesRegex(ValueError, "incompatible"):
            board.thermal_land(fp)

    def test_pour_order_and_no_fabricated_fill(self):
        low = zone(1, "VCC", "In1.Cu")
        high = zone(8, "GND", "In1.Cu", "In18.Cu")
        records, zones = board.pours(["board", low, high])
        self.assertEqual([r["net"] for r in zones], ["GND", "GND", "VCC"])
        self.assertEqual([r["layerId"] for r in records.values()], [15, 32, 15])
        self.assertEqual([r["order"] for r in records.values()], [0, 1, 2])
        self.assertTrue(all(kind == "POUR" for kind, _ in records))
        for row in records.values():
            ring, = row["path"]
            self.assertEqual(ring[:2], ring[-2:])
            self.assertEqual(ring[2], "L")
            self.assertLess(min(ring[4::2]), 0)
        with self.assertRaisesRegex(ValueError, "unexpected source fill"):
            board.pours(["board", low + [["filled_polygon"]]])

    def test_layered_safe_matrix_separates_track_and_pour_clearances(self):
        matrix = [[0]*min(i+1, 11) for i in range(12)] + [[0]*12]
        ctx = dict(safeSpacing=[dict(layerId=1, content=matrix)])
        rules = dict(min_clearance=.0889, min_hole_clearance=.127, min_copper_edge_clearance=.5)
        zones = [dict(layer="In1.Cu", clearanceMm=c) for c in [.2, .16]]
        board.apply_rule("SAFE", ctx, rules, {}, zones)
        self.assertEqual(ctx["isForAll"], "LAYERED")
        layers = {s["layerId"]: s["content"] for s in ctx["safeSpacing"]}
        self.assertEqual(list(layers), list(board.COPPER.values()))
        self.assertEqual(layers[1][7][0], 3.5)
        self.assertEqual(layers[15][7][0], board.mil(.2))
        self.assertEqual(layers[15][1][0], 3.5)
        self.assertEqual(layers[15][12][1], 5)

    def test_arc_direction_tolerance_and_broken_outline(self):
        for sign in (-1, 1):
            middle = (0, sign)
            pts = board.arc_points(["arc", ["start", -1, 0], ["mid", *middle], ["end", 1, 0]])
            self.assertEqual(pts[0], (-1, 0))
            self.assertIn(middle, pts)
            self.assertEqual(pts[-1], (1, 0))
            self.assertTrue(all(sign * y >= 0 for _, y in pts))
            for (a, b), (c, d) in zip(pts, pts[1:]):
                self.assertGreaterEqual(math.hypot(a+c, b+d)/2, .999)
        with self.assertRaisesRegex(ValueError, "open outline"):
            board.outline(["board", ["gr_line", ["layer", "Edge.Cuts"], ["start", 0, 0], ["end", 1, 1]]])

    def test_restoration_catches_unrelated_changes(self):
        net = board.TARGETS[0]
        line = dict(netName=net, width=4.2)
        full = {"board": {("LINE", "target"): line, ("VIA", "ref"): dict(netName="GND")}, "fp": {("PAD", "1"): {}}}
        cut = deepcopy(full)
        del cut["board"]["LINE", "target"]
        routes = [dict(net=net, original=[dict(type="LINE", id="target", body=line)])]
        board.check_cut(full, cut, "board", routes)
        for doc, key in (("board", ("VIA", "ref")), ("fp", ("PAD", "1"))):
            updated = deepcopy(cut)
            updated[doc][key]["netName"] = "wrong"
            with self.assertRaisesRegex(ValueError, "unexpected cut"):
                board.check_cut(full, updated, "board", routes)
        with self.assertRaisesRegex(ValueError, "invalid removed line"):
            board.check_cut(full, full, "board", routes)

    def test_short_line_needs_full_cap_coverage_by_observed_land(self):
        line = dict(layerId=1, netName="SIG", startX=0, startY=0, endX=.05, endY=0, width=8)
        land = dict(PrimitiveId="pad", PrimitiveType="Pad", Layer=1, Net="SIG", Pad=["RECT", 10, 12],
                    Hole=None, SpecialPad=[], X=0, Y=0)
        report = short_lines({("LINE", "a"): line}, dict(Line=[], Pad=[land], Via=[]))
        self.assertEqual(report["coverage"], {"Pad": 1})
        self.assertAlmostEqual(report["minMarginMil"], .95)
        via = dict(PrimitiveId="via", PrimitiveType="Via", ViaType=0, Diameter=10, X=0, Y=0, Net="SIG")
        self.assertEqual(covering_land(line, [via])["coveringId"], "via")
        for bad in [dict(land, Net="sig"), dict(land, X=-.98), dict(land, Layer=2), dict(via, ViaType=1)]:
            with self.assertRaisesRegex(ValueError, "no enclosing"):
                covering_land(line, [bad])
        with self.assertRaisesRegex(ValueError, "outside"):
            covering_land(dict(line, endX=.1), [land])
        live = dict(PrimitiveId="a", StartX=0, StartY=0, EndX=.05, EndY=0, LineWidth=7, PrimitiveLock=False,
                    Layer=1, Net="SIG")
        with self.assertRaisesRegex(ValueError, "differs"):
            short_lines({("LINE", "a"): dict(line, locked=False)}, dict(Line=[live]))

    def test_source_drill_and_getter_rounding_are_distinct(self):
        via = dict(holeDiameter=8.1, viaDiameter=18, netName="P", unusedInnerLayers=[], centerX=1, centerY=2)
        disk = {("VIA", "v"): via}
        state = dict(Poured=[], Via=[dict(PrimitiveId="v", Diameter=18, HoleDiameter=8.2, Net="P", X=1, Y=2)])
        self.assertEqual(readback(disk, disk, state)["viaDrillsMil"], [dict(diskAndSource=8.1, getter=8.2, count=1)])
        with self.assertRaisesRegex(ValueError, "changed via"):
            readback(disk, {("VIA", "v"): dict(via, holeDiameter=8.2)}, state)

    def test_drc_by_pair_and_unconnected_by_net(self):
        src = ["board", ["via", ["uuid", "v"], ["net", "p"]], ["via", ["uuid", "w"], ["net", "p"]],
               ["segment", ["uuid", "s"], ["net", "q"]], ["zone", ["uuid", "z"], ["net", "q"]]]
        native = dict(source="bpm_dfe.kicad_pcb", kicad_version="10",
                      violations=[dict(type="clearance", items=[dict(uuid="v"), dict(uuid="s")])],
                      unconnected_items=[dict(items=[dict(uuid="v"), dict(uuid="w")]), dict(items=[dict(uuid="z")] * 2)])
        violation = dict(errorType="Safe Spacing", obj1=board.uid("s", 0), obj2=board.uid("v"))
        rat = dict(net="P", primitiveId="a", startId=board.uid("w"), endId=board.uid("v"))
        editor = dict(detail=dict(violations=[violation], failedItems=0, totalCount=1),
                      rats=dict(items=[rat, dict(rat, primitiveId="b", startId="x")], total=2, hasMore=False))
        result = compare_drc(src, native, editor)
        self.assertEqual(result["netCountIncrease"], {"P": 1})
        self.assertEqual(result["netCountDecrease"], {"Q": 1})
        pair, island = result["openEndpointMatches"]
        self.assertEqual(pair["matchingEnds"], 2)
        self.assertTrue(island["zoneIsland"])
        self.assertEqual(island["matchingEnds"], 0)
        self.assertEqual(result["matchedById"], 1)
        violation["obj1"] = "unrelated"
        changed = compare_drc(src, native, editor)
        self.assertEqual(changed["matchedById"], 0)
        self.assertEqual(len(changed["extraById"]), 1)
        editor["rats"]["hasMore"] = True
        with self.assertRaisesRegex(ValueError, "incomplete"):
            compare_drc(src, native, editor)


if __name__ == "__main__":
    unittest.main()
