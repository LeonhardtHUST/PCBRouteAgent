"""Numerical and source checks for the coupled three-dimensional window."""

import hashlib
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from scipy.constants import epsilon_0
from shapely import LineString, box

from scripts import lceda_pair_field as field
from scripts import lceda_pair_field_native as native


class PairPrisms(unittest.TestCase):
    def test_layered_parallel_plate_and_cartesian_linear_field(self):
        xy = np.array([[0., 0.], [4., 0.], [4., 5.], [0., 5.]])
        triangles = np.array([[0, 1, 3], [1, 2, 3]])
        z = np.array([0., 1., 3.])
        matrix = field.matrices(xy, triangles, z, 1., np.array([2., 8.]))
        v = (xy[:, 0]+2*xy[:, 1]+3*z[:, None]).ravel()
        self.assertAlmostEqual(v @ (matrix @ v), (1+4+9)*20*(2+2*8))
        top = np.repeat(z == 3, len(xy))
        bottom = np.repeat(z == 0, len(xy))
        C, _, drives = field.capacitance(matrix, [top, bottom])
        self.assertAlmostEqual(C[0, 0], 20*field.MIL*1e12*epsilon_0/(1/2+2/8))
        np.testing.assert_allclose(drives[4:8], 2/3)
        with self.assertRaisesRegex(ValueError, "shorted conductor"):
            field.capacitance(matrix, [top, top])
        with self.assertRaisesRegex(ValueError, "degenerate"):
            field.matrices(xy, triangles, z[::-1], 1., np.ones(2))

    def test_protected_footprints_only_requested_pair_lines_can_change(self):
        def line(net):
            return dict(netName=net, layerId=1, width=3, startX=0, endX=0, startY=0, endY=4, locked=False)

        nets = ["P", "N"]
        base = {"pcb": {("LINE", n): line(n) for n in nets}, "fp": {"pad": 1}}
        result = {"pcb": {("LINE", n+"1"): line(n) for n in nets}, "fp": {"pad": 1}}
        plan = [dict(layer=1, net=n, width=3, x1=0, y1=0, x2=0, y2=4) for n in nets]
        req = dict(pcb="pcb", changes=dict(removeLines=nets, removeVias=[], drills={}, moves={}),
                   plan=dict(unit="mil", lines=plan, vias=[]))
        native.protected(base, result, req, nets)
        with self.assertRaisesRegex(ValueError, "footprints"):
            native.protected(base, dict(result, fp={}), req, nets)
        for change in ({"width": 4}, {"locked": True}, {"netName": "GND"}, {"layerId": 2}):
            altered = {("LINE", "P1"): dict(line("P"), **change)}
            with self.subTest(change=change), self.assertRaises(ValueError):
                native.protected(base, dict(result, pcb=result["pcb"] | altered), req, nets)
        with self.assertRaisesRegex(ValueError, "protected"):
            native.protected(base, dict(result, pcb=result["pcb"] | {("VIA", "v"): {}}), req, nets)

    def test_missing_save_or_wrong_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"project/pcb").mkdir(parents=True)
            (root/"project/pcb/b.epcb2").write_bytes(b"copy")
            (root/"evidence").mkdir()
            (root/"evidence/reopened.json").write_text("{}")
            (root/"evidence/disk.json").write_text('{"explicit": false}')
            with self.assertRaisesRegex(ValueError, "unbound"):
                native.load(root, dict(board="stale"), [], None, True)
            with self.assertRaisesRegex(ValueError, "stale save"):
                native.load(root, {}, [], None, False)
            disk = dict(explicit=True, sha256=hashlib.sha256(b"copy").hexdigest())
            (root/"evidence/disk.json").write_text(json.dumps(disk))
            (root/"evidence/save.json").write_text("true")
            intent = dict(binding=dict(pcb="board", project="copy"), session="same", renderer=3)
            for name in ("save", "reopened"):
                (root/"evidence"/(name+"-intent.json")).write_text(json.dumps(intent))
            with self.assertRaisesRegex(ValueError, "independent reopen"):
                native.load(root, dict(pcb="board"), [], None, False)

    def test_repour_binds_approved_hole_and_all_prior_copper(self):
        origin = dict(pcb="pcb", board="pair", snapshot="snap", copper=[1, 15, 2])
        plan = dict(xMil=12, yMil=2, diameterMil=10, drillMil=4, unusedInnerLayers=[], layers=[1, 2])
        review = json.dumps(dict(pcb="pcb", savedSha256="pair", reopenedSha256="snap", referenceNet="GND",
                                 candidate=plan, copperOrder=origin["copper"])).encode()
        sha = hashlib.sha256(review).hexdigest()
        ack = dict(id="via", x=12, y=2, diameter=10, drill=4, review=sha)
        via = dict(netName="GND", locked=False, viaType="NORMAL", unusedInnerLayers=[], centerX=12,
                   centerY=2, holeDiameter=4, viaDiameter=10)
        old = {("LINE", "p"): 4, ("POUR", "a"): 1, ("POURED", "a"): 2}
        new = old | {("VIA", "via"): via, ("POURED", "a"): 3}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt = dict(clean=True, original="pair", returnVia=ack, saved="new", rebuilt=1)
            binding = dict(board="pair", snapshot="snap", pcb="pcb", returnVia=sha)
            (root/"repour.json").write_text(json.dumps(receipt))
            (root/"request.json").write_text(json.dumps(binding))

            def check(rows, raw=review):
                return native.repoured(dict(pcb=old), dict(pcb=rows), origin, dict(board="new"), raw, root)

            self.assertEqual(check(new)["viaId"], "via")
            for extra in ({("LINE", "p"): 1}, {("VIA", "wrong"): via}, {("VIA", "via"): dict(via, centerX=13)},
                          {("VIA", "via"): dict(via, unusedInnerLayers=[15])}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    check(new | extra)
            with self.assertRaisesRegex(ValueError, "unbound"):
                check(new, review+b" ")


@unittest.skipUnless(find_spec("triangle"), "benchmark mesher")
class PairWindow(unittest.TestCase):
    profile = dict(height_mm=.1, thickness_mm=.035, mask_mm=.01, ground_mm=.017, dk=3.75,
                   lower_dk=3.7, mask_dk=3.5)
    window = box(-15, 0, 15, 10)
    pair = [LineString([(x, -3), (x, 13)]) for x in (-4, 4)]
    slot = window - box(3, 2, 10, 8)

    def test_void_charge_polarity_and_conductor_boundary_values(self):
        capture = {}

        def run(paths, plane):
            return field.solve(self.profile, self.window, paths, 3, plane, capture=capture)

        full = run(self.pair, self.window)
        gap = run(self.pair, self.slot)
        self.assertLess(gap["Cdd_fF"], full["Cdd_fF"])
        self.assertLess(gap["C_fF"][0][1], 0)
        self.assertGreater(gap["Cdc_fF"], 0)
        self.assertLess(max(gap["residuals"]), 1e-9)
        for name, contributions in field.directional(capture).items():
            self.assertGreater(min(contributions), 0)
            self.assertAlmostEqual(sum(contributions), gap[name], places=6)
        self.assertAlmostEqual(gap["Cdc_fF"], -run(self.pair[::-1], self.slot)["Cdc_fF"], places=6)
        for i, mask in enumerate(capture["terminals"]):
            for j, v in enumerate(capture["unitPotentialV"]):
                np.testing.assert_allclose(v[mask], float(i == j))

    def test_no_short_or_unverified_reference(self):
        for changes in (dict(paths=self.pair[:1]*2), dict(profile=dict(self.profile, dk=0)),
                        dict(plane=box(20, 20, 22, 22)), dict(vias=[(4, 5, 3, 1)]),
                        dict(plane=self.slot, vias=[(7, 5, 2, 1)]),
                        dict(vias=[(14, 5, 5, 1)]), dict(vias=[(10, 5, 2, 4)])):
            args = dict(profile=self.profile, domain=self.window, paths=self.pair, width=3, plane=self.window)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                field.solve(**(args | changes))

    @unittest.skipUnless(find_spec("skfem"), "independent tetrahedral assembly")
    def test_offset_and_plated_hole_against_tetrahedra(self):
        pair = [self.pair[0], LineString([(4, -3), (4, 2), (3, 3), (3, 7), (4, 8), (4, 13)])]
        args = (self.profile, self.window, pair, 3, self.slot, [(-10, 5, 4, 2)])
        prism = field.solve(*args, guides=self.pair)
        tetra = field.solve(*args, tetra=True, guides=self.pair)
        straight = field.solve(self.profile, self.window, self.pair, *args[3:], guides=pair)
        self.assertEqual(straight["meshSha256"], prism["meshSha256"])
        self.assertNotAlmostEqual(straight["Cdd_fF"], prism["Cdd_fF"])
        self.assertEqual(tetra["elements"], 3*prism["elements"])
        self.assertEqual(tetra["meshSha256"], prism["meshSha256"])
        for mode in ("Cdd_fF", "Ccc_fF"):
            self.assertLess(abs(tetra[mode]/prism[mode] - 1), .05)
