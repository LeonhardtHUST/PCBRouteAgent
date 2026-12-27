"""Physical limits and mesh convergence for the isolated-line field solvers."""

import math
import unittest
from importlib.util import find_spec

from scipy.constants import c, epsilon_0

from scripts.lceda_microstrip import solve

TRACE = dict(width_mm=0.254, thickness_mm=0.035, height_mm=0.1, dk=4.2)
MASK = dict(mask_mm=0.01524, mask_dk=3.3)


class Microstrip(unittest.TestCase):
    def test_vacuum_wide_strip_approaches_parallel_plates(self):
        result = solve(10, 0.01, 0.1, 1, method="fd", fine=False)
        self.assertAlmostEqual(result["delay_ps_mm"], 1e9 / c)
        self.assertEqual(result["mask_filling"], 0)
        # At W/h = 100, fringing adds a small positive capacitance.
        ratio = result["C_F_m"] / (epsilon_0 * 100)
        self.assertGreater(ratio, 1)
        self.assertLess(ratio, 1.1)

    def test_energy_fractions_match_capacitance_sensitivity(self):
        args = dict(**TRACE, **MASK, method="fd", fine=False)
        result = solve(**args)
        # For each dielectric the energy fraction equals d ln C / d ln Dk.
        for dk, key in (("dk", "filling"), ("mask_dk", "mask_filling")):
            lo, hi = (solve(**{**args, dk: args[dk] * factor})["C_F_m"] for factor in (0.999, 1.001))
            self.assertAlmostEqual(result[key], (hi - lo) / (0.002 * result["C_F_m"]), places=6)
            self.assertGreater(result[key], 0)
        self.assertLess(result["filling"] + result["mask_filling"], 1)

    @unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "FEM requires triangle and scikit-fem")
    def test_methods_agree_with_and_without_mask(self):
        for coating in ({}, MASK):
            with self.subTest(coating=coating):
                grids = [solve(**TRACE, **coating, method=method, fine=fine) for method in ("fd", "fem") for fine in (False, True)]
                fd, fd_fine, fem, fem_fine = grids
                for coarse, fine in ((fd, fd_fine), (fem, fem_fine)):
                    self.assertGreater(fine["elements"], coarse["elements"])
                for key in ("C_F_m", "L_H_m", "delay_ps_mm", "Z_ohm", "filling"):
                    self.assertAlmostEqual(fd[key] / fd_fine[key], 1, delta=0.005)
                    self.assertAlmostEqual(fem[key] / fem_fine[key], 1, delta=0.005)
                    self.assertAlmostEqual(fd_fine[key] / fem_fine[key], 1, delta=0.002)
                self.assertAlmostEqual(fd_fine["mask_filling"], fem_fine["mask_filling"], delta=0.001)
                self.assertAlmostEqual(fem_fine["Z_ohm"], 39.02 if coating else 40.22, delta=0.1)

    def test_invalid_input_rejected_before_meshing(self):
        args = dict(**TRACE, method="fem", fine=False)
        for invalid in (
            dict(width_mm=0), dict(height_mm=math.nan), dict(thickness_mm=-1), dict(mask_mm=-0.01),
            dict(mask_dk=0.5), dict(dk=math.inf), dict(dk=True), dict(method="unknown"), dict(fine=1),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                solve(**{**args, **invalid})
