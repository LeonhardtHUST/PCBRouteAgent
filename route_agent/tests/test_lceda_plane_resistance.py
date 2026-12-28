"""Analytical, numerical, and source checks for the finite copper sheet."""

import hashlib
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from shapely import Point, box

from scripts import lceda_plane_resistance as plane


class PlaneTests(unittest.TestCase):
    def test_fixed_electrodes_include_the_complete_via(self):
        site = Point(1, 4)
        self.assertEqual(plane._window_center(site, 18, None), site)
        self.assertEqual(plane._window_center(site, 18, [5, 0]), Point(5, 0))
        with self.assertRaisesRegex(ValueError, "outside"):
            plane._window_center(site, 18, [42, 4])

    def test_unit_square_linear_field_and_invalid_material(self):
        xy = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
        cells = np.array([[0, 1, 2], [2, 3, 0]])
        _, matrix = plane._linear(xy, cells, np.ones(2))
        v = 3*xy[:, 0] + 2*xy[:, 1]
        self.assertAlmostEqual(v @ (matrix @ v), 13.)
        np.testing.assert_allclose(matrix @ np.ones(4), 0)
        for t, rho in ((0, 1.), (35, 0), (True, 1.), (np.nan, 1.), (35, np.inf)):
            with self.subTest(thickness=t, rho=rho), self.assertRaisesRegex(ValueError, "copper"):
                plane.solve(box(0, 0, 10, 10), t, rho, 1)

    def test_reject_stale_save_and_reused_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"project/pcb").mkdir(parents=True)
            (root/"project/pcb/a.epcb2").write_bytes(b"saved")
            path = root/"evidence"
            path.mkdir()
            (path/"reopened.json").write_bytes(b"{}")
            (path/"disk.json").write_text('{"explicit":false}')
            with self.assertRaisesRegex(ValueError, "unbound"):
                plane._read(root, dict(savedSha256="other"), True)
            with self.assertRaisesRegex(ValueError, "stale"):
                plane._read(root, {}, False)
            disk = dict(explicit=True, sha256=hashlib.sha256(b"saved").hexdigest())
            (path/"disk.json").write_text(json.dumps(disk))
            (path/"save.json").write_text("true")
            for k in ("save", "reopened"):
                intent = dict(session="same", renderer=1, binding=dict(project="p", pcb="b"))
                (path/f"{k}-intent.json").write_text(json.dumps(intent))
            with self.assertRaisesRegex(ValueError, "independent reopen"):
                plane._read(root, dict(pcb="b"), False)


@unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "benchmark mesher and quadratic FEM")
class SheetTests(unittest.TestCase):
    def test_uniform_rectangle_both_directions_and_material_scaling(self):
        for degree2 in (False, True):
            for t in (12, 30):
                result = plane.solve(box(-2, -3, 13, 2), t, plane.RHO, .5, quadratic=degree2)
                self.assertAlmostEqual(result["x"]["resistanceMohm"], plane.RHO*1e9/t*3, places=8)
                self.assertAlmostEqual(result["y"]["resistanceMohm"], plane.RHO*1e9/t/3, places=8)

    def test_void_and_rotated_excitation(self):
        full = box(-15, -15, 15, 15)
        slot = box(-2, -9, 2, 9)
        sheet = full-slot
        linear = plane.solve(sheet, 20, plane.RHO, .15)
        check = plane.solve(sheet, 20, plane.RHO, .5, quadratic=True)
        self.assertGreater(linear["x"]["resistanceMohm"], linear["y"]["resistanceMohm"])
        self.assertGreater(linear["y"]["resistanceMohm"], linear["sheetMohm"])
        for axis in ["x", "y"]:
            self.assertLess(linear[axis]["relativeResidual"], 1e-8)
            self.assertLess(abs(check[axis]["resistanceMohm"]/linear[axis]["resistanceMohm"]-1), .01)

    def test_cross_cut_or_partial_electrodes_fail_closed(self):
        full = box(-10, -10, 10, 10)
        for missing in [box(-1, -11, 1, 11), Point(10, 0).buffer(3), full]:
            with self.assertRaisesRegex(ValueError, "electrode"):
                plane.solve(full-missing, 12, plane.RHO, 1)
