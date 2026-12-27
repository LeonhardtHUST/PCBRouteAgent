"""RFSoC DFE extraction and solver checks. No project or editor required."""

import json
import math
import shutil
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from scripts import lceda_ladder
from scripts import lceda_native_si as si_model
from scripts import lceda_native_sim as sim
from scripts import lceda_native_sim_geometry as g


def pin_points(net):
    return [(x / g.MIL, -y / g.MIL) for x, y in g.PINS[net].values()]


class NativeGeometry(unittest.TestCase):
    def test_disk_records_follow_active_pcb_and_deletions(self):
        def row(kind, key, value):
            return json.dumps(dict(type=kind, id=key)) + "||" + (json.dumps(value) if value else "") + "|"

        records = [row("DOCHEAD", None, dict(docType="FOOTPRINT")), row("LINE", "a", dict(netName="GND")),
                   row("DOCHEAD", None, dict(docType="PCB", uuid="b")), row("LINE", "b", dict(netName=g.P)),
                   row("LINE", "b", None), row("LINE", "c", dict(netName=g.N))]
        self.assertEqual(g.records("\n".join(records))["LINE"], {"c": {"netName": g.N}})
        with self.assertRaisesRegex(ValueError, "multiple PCBs"):
            g.records("\n".join(records + [records[2]]))

    def test_extracted_terminal_order_length_and_width(self):
        source, divider, probe = pin_points(g.VIN)
        lines = {"a": (g.VIN, 1, 10, *probe, *divider), "b": (g.VIN, 1, 10, *probe, *source)}
        net = g.network(g.VIN, lines)
        self.assertEqual(net["ports"], [2, 1, 0])
        self.assertAlmostEqual(net["widthMm"], .254)
        self.assertAlmostEqual(net["lengthMm"], g.MIL * (math.dist(source, probe) + math.dist(probe, divider)))
        for bad in [
            dict(a=(g.VIN, 2, 10, *probe, *divider)), dict(a=(g.VIN, 1, 6, *probe, *divider)),
            dict(a=(g.VIN, 1, 10, *probe, 0, 0)), dict(c=lines["a"]),
            dict(c=(g.VIN, 1, 10, *probe, 0, 0)), dict(c=(g.VIN, 1, 10, 0, 0, 1, 1)),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                g.network(g.VIN, {**lines, **bad})

    def test_source_escape_ends_on_real_pad_and_export_grid(self):
        (x, y), end = pin_points(g.P)
        trace = (g.P, 1, 4.2, x, y + .275 / g.MIL, *end)
        saved = {"id": trace}
        export = {"id": (*trace[:2], *(round(v, 4) for v in trace[2:]))}
        pads = {"U4.24": dict(Pad=["RECT", 11.8, 33.5, 0], X=x, Y=y, Rotation=0)}
        lines = g.checked_tracks(saved, export, saved)
        self.assertAlmostEqual(g.network(g.P, lines, pads)["pinOffsetMm"]["U4.24"], .275)
        pads["U4.24"]["Y"] -= 10
        with self.assertRaisesRegex(ValueError, "pad connection"):
            g.network(g.P, lines, pads)
        with self.assertRaisesRegex(ValueError, "trace geometry"):
            g.checked_tracks(saved, export, export)
        with self.assertRaisesRegex(ValueError, "trace geometry"):
            g.checked_tracks(saved, {"id": (*trace[:-1], trace[-1]+.00006)}, saved)
        with self.assertRaisesRegex(ValueError, "trace IDs"):
            g.checked_tracks(saved, {}, saved)

    def test_reject_wrong_dielectric_and_changed_layer_order(self):
        ids = [i for pair in zip([1, *range(15, 33)], range(361, 380), strict=True) for i in pair]
        rows = {i: dict(zIndex=j, thickness=1.) for j, i in enumerate([5, *ids, 2])}
        for i, mm in ((5, .01), (1, .042672), (361, .09652), (15, .017272)):
            rows[i]["thickness"] = mm / g.MIL
        rows[361].update(permittivity=3.75, lossTangent=.02)
        self.assertAlmostEqual(g.stackup(rows, rows)["height_mm"], .09652)
        for change in (dict(permittivity=4.3), dict(thickness=1), dict(zIndex=500)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                g.stackup(rows, {**rows, 361: {**rows[361], **change}})

    def test_signed_arc(self):
        points = g.path_points([0, 0, "ARC", 180, 2, 0])
        self.assertEqual(points[-1], (20, 0))
        self.assertAlmostEqual(min(y for x, y in points), -10, delta=.02)
        with self.assertRaisesRegex(ValueError, "invalid pour arc"):
            g.path_points([0, 0, "ARC", 360, 1, 0])

    @unittest.skipUnless(find_spec("shapely"), "reference projection requires shapely")
    def test_hole_excludes_width_and_outline_proves_nothing(self):
        data = dict(POUR={"g": dict(netName="GND", layerId=15)}, POURED={})
        with self.assertRaisesRegex(ValueError, "missing reopened GND fill"):
            g.ground(data)
        paths = [[0, 0, "L", 10, 0, 10, 10, 0, 10, 0, 0], [4, 4, "L", 6, 4, 6, 6, 4, 6, 4, 4]]
        data["POURED"]["g"] = dict(pourFill=[dict(fill=True, strokeWidth=0, path=paths)])
        plane = g.ground(data)
        self.assertAlmostEqual(plane.area, 9600)
        route = dict(lengthMm=80*g.MIL, widthMm=10*g.MIL, pointsMil=[(10, 50), (90, 50)], edgesM=[(0, 1, .002032)])
        result = g.projection(route, plane)
        self.assertAlmostEqual(result["centerCoveredMm"], 60 * g.MIL)
        self.assertAlmostEqual(result["widthUncoveredMm"], 30 * g.MIL)


class NativeSim(unittest.TestCase):
    @unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "odd-mode FEM requires triangle and skfem")
    def test_parallel_odd_mode_intersection_and_independent_fields(self):
        route = dict(pointsMil=[(0, 0), (100, 0)], widthMm=.14, edgesM=[(0, 1, .00254)])
        mate = dict(route, pointsMil=[(80, 12), (10, 12)])
        stack = dict(mask_dk=3.5, dk=3.75, thickness_mm=.042672, height_mm=.09652, mask_mm=.01)
        section, = si_model.odd_sections(route, mate, stack)
        self.assertTrue(section["passed"])
        self.assertAlmostEqual(section["pitchMm"], 12 * g.MIL)
        self.assertAlmostEqual(section["lengthMm"], 70 * g.MIL)
        self.assertLess(section["relative"], .005)
        for method in ("fem", "fd"):
            self.assertGreater(section[method][1]["oddDelayPsMm"], 1e9 / si_model.c)
            self.assertLess(section[method][1]["oddDelayPsMm"], 1e9 * math.sqrt(stack["dk"]) / si_model.c)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            si_model.odd_sections(route, route, stack)

    def test_divider_dc_and_ac(self):
        # At DC, the two paths to ground meet after a short common segment.
        edges = [(0, 3, .01), (1, 3, .02), (2, 3, .03)]
        ports = (0, 1, 2)
        expected = .03 + 1 / (1 / (.01 + sim.LOAD["sourceOhm"]) + 1 / (.02 + 11000))
        self.assertAlmostEqual(sim.impedance(1, 0, edges, ports, 0, sim.LOAD), expected)
        if not shutil.which("ngspice"):
            self.skipTest("ngspice unavailable")
        with tempfile.TemporaryDirectory() as root:
            out = Path(root)
            self.assertAlmostEqual(lceda_ladder.solve(1, 0, edges, ports, 0, sim.LOAD, 16, out / "dc"), expected)
            z, y = 1 + 4j, 1e-7 + 1e-3j
            exact = sim.impedance(z, y, edges, ports, 1e6, sim.LOAD)
            ladder = lceda_ladder.solve(z, y, edges, ports, 1e6, sim.LOAD, 32, out / "ac")
            self.assertAlmostEqual(ladder, exact, delta=1e-8)
            for bad in (dict(capF=1e-6), dict(dividerOhm=0), dict(dividerOhm=math.inf)):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    lceda_ladder.solve(1, 0, edges, ports, 0, dict(sim.LOAD, **bad), 16, out / "bad")

    def test_field_and_circuit_agreement_are_both_required(self):
        routes = {name: dict(widthMm=.1, lengthMm=1.) for name in sim.SIGNALS}
        field = dict(Z_ohm=50., delay_ps_mm=5.)
        grids = {.1: dict(fem=[field, field], fd=[field, field], passed=True)}
        pdn = np.full((3, 122), .1, complex)
        si = np.zeros((3, 101, 4), complex)
        si[:, :, 1:3] = .9
        signals = {name: si for name in sim.SIGNALS}
        self.assertTrue(sim.results(routes, grids, pdn, signals)["numericalAgreement"])
        grids[.1]["passed"] = False
        self.assertFalse(sim.results(routes, grids, pdn, signals)["numericalAgreement"])
        grids[.1]["passed"] = True
        pdn[1, -1] *= 2
        self.assertFalse(sim.results(routes, grids, pdn, signals)["numericalAgreement"])
