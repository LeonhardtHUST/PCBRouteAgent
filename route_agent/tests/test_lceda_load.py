"""Source nominal conflicts, real copper contact boundaries and passive networks."""

import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts import lceda_load as load
from scripts import lceda_load_pdn as pdn


class Nominals(unittest.TestCase):
    def test_scales_and_conflicting_values(self):
        def props(package, value, description):
            return {"Value": package, "PART_NUMBER": "test", "Description": package+" "+value,
                    "PART DESC": description, "ALTIUM_VALUE": value}

        c = props("CC0603", "0.1uF", "CAP Ceramic 0.1µF 25V Type 0603")
        self.assertEqual(load.nominal("C16", c), (1e-7, None))
        self.assertEqual(load.nominal("R1", props("CR0603", "4.7K", "RES SMD 4.7K 1% Type 0603")), (4700, None))
        for change in ({"PART_NUMBER": ""}, {"PART DESC": "CAP Ceramic 0.1pF Type 0603"},
                       {"PART DESC": "CAP Ceramic 0.1uF Type 0201"}, {"ALTIUM_VALUE": "0.1"},
                       {"ALTIUM_VALUE": "22uF", "Description": "CC0603 22uF"}):
            with self.subTest(change=change):
                self.assertIsNone(load.nominal("C16", c | change)[0])
        divider = props("CR0603", "1K", "RES SMD 10K 1% Type 0603")
        self.assertEqual(load.nominal("R235", divider)[1], "conflicting values")

    def test_unfrozen_sections_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp)/"report.json"
            archive.write_text("{}")
            with self.assertRaisesRegex(ValueError, "unverified section"):
                load.sections(archive, {}, [], "wrong", {})
            with self.assertRaisesRegex(ValueError, "wrong section board"):
                load.sections(archive, {}, [], load.digest(archive), dict(saved="board", reopened="snapshot"))

    def test_matched_line_and_termination(self):
        thru = np.array([0., 1., 1., 0.], complex)
        np.testing.assert_allclose(load.loaded(thru, 50), [0., 1.])
        np.testing.assert_allclose(load.loaded(thru, 39), [-11/89, 78/89])
        for invalid in (0., -1., np.inf, np.nan):
            with self.assertRaisesRegex(ValueError, "invalid termination"):
                load.loaded(thru, invalid)
        with self.assertRaisesRegex(ValueError, "invalid termination"):
            load.loaded(thru*np.nan, 50)

    def test_only_fully_enclosed_via_self_loop_can_collapse(self):
        def path(width):
            line = dict(id="trace", layer=1, widthMil=5, xyMil=[[0, 0], [60, 0]])
            stub = dict(line, id="stub", widthMil=width, xyMil=[[0, 0], [1, 0]])
            via = dict(PrimitiveId="v", X=0, Y=0, Diameter=18, unused=[])
            pad = dict(pin="U.1", Layer=1, X=0, Y=0, SpecialPad=[], Pad=["ELLIPSE", 14, 14])
            net = dict(pours=[], lines=[line, stub], pads=[pad, dict(pad, pin="R.1", X=60)], vias=[via])
            return load.signal_path(net, "U.1", "R.1")

        self.assertEqual(path(5)[2], ["stub"])
        self.assertIsNone(path(17))


def plane(ref, *, drill=8, cutout=False, unused=False, side=1, port=False):
    paths = [[-5, -5, "L", 5, -5, 5, 5, -5, 5, -5, -5]]
    if cutout:
        paths.append([-1, -1, "L", 1, -1, 1, 1, -1, 1, -1, -1])
    pours = {"p": dict(pourFill=[dict(path=paths, fill=True, strokeWidth=0)])}
    stack = {i: dict(thickness=1) for i in (1, 361, 15, 362, 2)}
    via = dict(PrimitiveId=ref+"v", X=0, Y=0, Diameter=16, diskDrillMil=drill, unused=[15] if unused else [])
    pad = dict(PrimitiveId=ref, X=30, Y=0, Layer=side, Pad=["RECT", 10, 10, 0], diskHole=None, Rotation=0, SpecialPad=[])
    line = dict(id=ref+"t", layer=1, widthMil=5, lengthMm=30*pdn.MIL, xyMil=[[0, 0], [30, 0]])
    net = dict(pours=[("p", 15)], pads=[pad], vias=[via], lines=[line, dict(line, id="duplicate", coincidentWith=ref+"t")])
    if port:
        net["vias"].append(dict(via, PrimitiveId=ref+"v2", X=-30))
        net["pads"].append(dict(pad, PrimitiveId=ref+"pin", X=-30))
    return pdn.Plane(net, stack, list(stack), pours, True)


class RailNetwork(unittest.TestCase):
    def test_only_complete_dividers_and_two_rail_shunts_are_connected(self):
        def part(a, b, value):
            return dict(nominalSI=value, pads=[dict(net=name, id=name) for name in (a, b)])

        rails = {name: plane(name) for name in ("GND", "VCC", "VOUT")}
        parts = dict(R1=part("VCC", "sense", 1e4), R2=part("sense", "GND", 1e4),
                     C1=part("sense", "GND", 1e-7), R3=part("VOUT", "VCC", .01))
        data = dict(sense=dict(pours=[], pads=[dict(pin=p) for p in ("R1.2", "R2.1", "C1.1", "U2.3")]))
        networks, branches = pdn.passive_links(data, rails, parts)
        self.assertEqual(networks, [["VCC", "VOUT"]])
        self.assertEqual({e[-1] for e in branches["VCC"]}, {"R1", "R2", "C1"})
        self.assertEqual(branches["VOUT"], [("VOUT", "VCC", .01, "R", "R3")])
        parts["R2"]["nominalSI"] = None
        rails["VOUT"] = plane("VOUT", cutout=True)
        networks, branches = pdn.passive_links(data, rails, parts)
        self.assertEqual(networks, [["VCC"], ["VOUT"]])
        self.assertFalse(branches)

    def test_fill_hole_unused_layer_and_wrong_surface_do_not_contact(self):
        self.assertIn("a", plane("a").contacts)
        for change in (dict(cutout=True), dict(unused=True), dict(side=2)):
            with self.subTest(change=change):
                self.assertFalse(plane("a", **change).contacts)

    def test_barrel_resistance_and_ideal_limit(self):
        with self.assertRaisesRegex(ValueError, "plating"):
            plane("a", drill=1)
        network = plane("a")
        resistors, pins, count = network.subset(["a"], 0, True)
        self.assertEqual((count, pins, len(resistors)), (2, {"a": 1}, 1))
        self.assertAlmostEqual(resistors[0][2], pdn.RHO*1e3*30/(5*pdn.MIL))
        trial, pins, count = network.subset(["a"], 0, False)
        self.assertEqual(sum(e[3] == "line" for e in trial), 1)
        wall = next(e[2] for e in trial if e[3] == "via")
        self.assertAlmostEqual(wall, pdn.RHO*1e3*(2*pdn.MIL)/(math.pi*.02*(8*pdn.MIL-.02)))

    def test_multiterminal_shared_return_matches_analytic(self):
        # Local 10 and 2 uF caps share the same supply node and 0.2 ohm return.
        edges = [(1, 0, .2, "via", "g"), (2, 0, 10e-6, "C", "C1"),
                 (2, 0, 2e-6, "C", "C2"), (2, 3, .1, "line", "t")]
        z = pdn.impedance(edges, [(2, 1), (3, 1)], 4)
        expected = 1/(2j*np.pi*pdn.FREQ*12e-6)
        np.testing.assert_allclose(z, [expected+.2, expected+.3])
        with self.assertRaisesRegex(ValueError, "invalid passive"):
            pdn.impedance([(1, 0, -10e-6, "C", "C1")], [(1, 0)], 2)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_voltage_source_cross_check_includes_positive_and_return_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            curves = {}
            result = pdn.simulate_network({"supply": plane("a", port=True)}, plane("b", port=True),
                                          {"C": ("a", "b", 1e-6)}, [("apin", "bpin")], "power", curves, Path(tmp), [])
            self.assertTrue(result["numericalAgreement"])
            self.assertEqual(result["nominalF"], 1e-6)
            self.assertEqual(len(result["models"][0]["edges"]), 7)
            expected = 2*pdn.RHO*1e3*30/(5*pdn.MIL)+1/(2j*np.pi*pdn.FREQ*1e-6)
            np.testing.assert_allclose(curves["power_ideal"], [expected])
