"""Check the independent PDN solver without a PCB, mesher or ngspice."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy import sparse

from scripts import lceda_nova_pdn as pdn


class NovaPDN(unittest.TestCase):
    def test_reject_unverified_board_and_reference(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pdn, "ROOT", Path(tmp)):
            for name in pdn.HASHES:
                path = Path(tmp, "nova", name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("modified")
                with self.subTest(name=name), self.assertRaises(ValueError):
                    pdn.checked(name)

    def test_plane_ports_preserve_two_series_resistors(self):
        # Ports 0 and 1 connect via internal node 2 with 1 and 2 ohms.
        k = sparse.csc_matrix([[1, 0, -1], [0, 0.5, -0.5], [-1, -0.5, 1.5]])
        np.testing.assert_allclose(pdn.plane_matrix(k, 2), np.array([[1, -1], [-1, 1]]) / 3)

    def test_shunt_current_solution_matches_series_parallel_network(self):
        # Test at port 1. Port 0 has a shunt across the source.
        source = 0.3 + 0.04j
        sheet = 0.2 + 0.12j
        shunts = np.array([[1 + 0.04j, 0.2 + 0.015j]])
        z0 = 1 / (1 / source + shunts[0, 0])
        expected = 1 / (1 / (z0 + 2 * sheet) + shunts[0, 1])
        actual = pdn.driving_point(np.diag([0, 2]), [source], [sheet], shunts, 1)
        self.assertAlmostEqual(actual[0], expected)
        with self.assertRaises(ValueError):
            pdn.driving_point(np.zeros((1, 1)), [-0.05 + 0j], [0j], np.array([[1j]]), 0)

    def test_stress_keeps_barrel_resistance_fixed(self):
        caps = [(0, 12, 10, 2e-9, 0.001, True)]
        for case, expected in [
            ("nominal", [7, 0.011, 2e-9, 12e-6]),
            ("polymer_ESR30", [7, 0.031, 2e-9, 12e-6]),
            ("C80_L120_ESR200", [7, 0.021, 2.4e-9, 9.6e-6]),
        ]:
            with self.subTest(case=case):
                np.testing.assert_allclose(next(pdn.parts(caps, [7], case)), expected, atol=0, rtol=1e-12)

    def test_rms_normalization_and_band_edge(self):
        reference = np.ones_like(pdn.FREQ)
        reference[-1] = 2
        metrics = pdn.ac_errors(reference * 1.07, reference)
        self.assertAlmostEqual(metrics["nrmse_pct"], 7)
        self.assertAlmostEqual(metrics["peak_pct"], 7)
        self.assertEqual(metrics["frequency_pct"], 0)
        candidate = reference[::-1]
        self.assertGreater(pdn.ac_errors(candidate, reference)["frequency_pct"], 99)
        for invalid in (candidate[:-1], np.zeros_like(candidate), candidate * np.nan):
            with self.assertRaises(ValueError):
                pdn.ac_errors(invalid, reference)

    def test_dc_requires_each_ball_even_when_peak_matches(self):
        ref = {"U1.A": 12, "U1.B": 8}
        self.assertEqual(pdn.dc_errors({"U1.B": 9, "U1.A": 12}, ref), {"worst_pct": 0, "max_ball_pct": 12.5})
        for invalid in ({"U1.A": 12}, {"U1.A": 12, "U1.B": float("nan")}):
            with self.assertRaises(ValueError):
                pdn.dc_errors(invalid, ref)

    def test_reference_agreement_and_mesh_convergence_are_independent(self):
        names = list(pdn.CASES)
        header = ",".join(["frequency_Hz", *(f"{case}_mOhm" for case in names)])
        grid = np.array([1e4, 1e5, 30e6])
        reference = np.array([1, 2, 1.9])
        csv = header + "\n" + "\n".join(str(hz) + f",{v}" * len(names) for hz, v in zip(grid, reference))
        dc = ({"U1.A": 10}, {"current_A": 1, "worst_mV": 10})
        coarse = {pdn.CORE: dc, pdn.DDR: dc, "curves": dict.fromkeys(names, reference)}
        fine = dict(coarse, curves=coarse["curves"].copy())
        # At the second case the peak moves to the band edge. The third
        # agrees with the reference but changes significantly on refinement.
        coarse["curves"][names[1]] = fine["curves"][names[1]] = reference[[0, 2, 1]]
        coarse["curves"][names[2]] = reference * 1.04
        coarse["curves"][names[3]] = fine["curves"][names[3]] = reference * 1.11
        checks = {key: {"complex_error_pct": 0} for key in names}
        checks[names[4]]["complex_error_pct"] = 1
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(pdn, "OUT", Path(tmp)),
            patch.object(pdn, "FREQ", grid),
            patch.object(pdn, "checked", side_effect=["ball,drop_mV\nU1.A,10"] * 2 + [csv]),
        ):
            rails, cases = pdn.compare(coarse, fine, checks)
        self.assertTrue(rails[pdn.CORE]["matched"])
        self.assertEqual([case["matched"] for case in cases.values()], [True, False, False, False, False])
        self.assertTrue(cases[names[1]]["band_edge"])

    def test_failed_ngspice_cannot_reuse_a_previous_sample(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pdn, "OUT", Path(tmp)), patch.object(pdn.subprocess, "run"):
            Path(tmp, "nominal.dat").write_text("10000 0.001 0")
            with self.assertRaises(FileNotFoundError):
                pdn.spice_peak("nominal", 10000, 0.1j, np.zeros((1, 1)), 0, 0, [1e-9], 0.003, [])
