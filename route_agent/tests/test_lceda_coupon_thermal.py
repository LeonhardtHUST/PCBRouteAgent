"""Steady V_LED coupon checks using only synthetic copper trees."""
import json
import math
import unittest
from unittest.mock import patch

from scripts import lceda_coupon_thermal as thermal


class CouponThermalTests(unittest.TestCase):
    def setUp(self):
        self.network = dict(pins=["D1.2", "C1.1", "R1.1"], ports=[2, 1, 3],
                            edges=[[0, 1, .003], [0, 2, .004], [3, 0, .006]])
        self.stack = dict(width_mm=.25, thickness_mm=.04, rho=1.72e-8)
        self.case = dict(current_a=1.2, ambient_c=30, limit_c=40)

    def solve(self, **changes):
        return thermal.solve(self.network, self.stack, **(self.case | changes))

    def test_hot_resistance_analytic_peak_and_energy_balance(self):
        result = self.solve()
        json.dumps(result, allow_nan=False)
        self.assertTrue(result["passed"])
        self.assertEqual(result["pathEdges"], [1, 2])
        self.assertAlmostEqual(result["lengthM"], .01)
        self.assertAlmostEqual(result["hotspotFromSourceM"], .005)
        # Uniform rod with temperature coefficient and equal Dirichlet endpoints.
        x = 1.2 * .005 / 1e-8 * math.sqrt(.00393 * 1.72e-8 / 400)
        expected = (1 / math.cos(x) - 1) * (1 / .00393 + 10)
        cold = 1.2 * 1.72e-8 * .01 / 1e-8 * (1 + .00393 * 10)
        self.assertAlmostEqual(result["peakC"], 30 + expected, delta=.0001)
        self.assertAlmostEqual(result["dropV"], cold * math.tan(x) / x, delta=1e-7)
        self.assertGreater(result["dropV"], cold)
        self.assertAlmostEqual(result["lossW"], 1.2 * result["dropV"])
        self.assertAlmostEqual(result["riseRatio"], (result["peakC"] - 30) / 10)
        self.assertEqual(result["refinements"], 1)
        coarse, fine = result["meshes"]
        self.assertLess(abs(fine["peakRiseK"] - expected), abs(coarse["peakRiseK"] - expected))
        for mesh in result["meshes"]:
            self.assertGreater(mesh["iterations"], 1)
            self.assertLessEqual(mesh["lastChangeK"], 1e-10 * mesh["peakRiseK"])
            self.assertAlmostEqual(mesh["sinkW"]["D1.2"], mesh["lossW"]/2)
            self.assertAlmostEqual(mesh["sinkW"]["R1.1"], mesh["lossW"]/2)
            self.assertLess(mesh["balanceErrorW"], 1e-12)
            lo, hi = result["riseBounds"]
            self.assertLessEqual(lo, mesh["peakRiseK"]/10)
            self.assertLessEqual(mesh["peakRiseK"]/10, hi)

    def test_open_stub_and_through_cap(self):
        original = self.solve()
        self.network["edges"][0][2] *= 10
        self.assertEqual(original, self.solve())
        self.network.update(ports=[0, 1, 2], edges=[(1, 0, .005), (2, 1, .005)])
        through = self.solve()
        self.assertEqual(through["peakC"], original["peakC"])
        self.network["edges"][1] = (2, 1, .01)
        longer = self.solve()
        self.assertEqual(longer["model"], original["model"])
        self.assertFalse(longer["passed"])
        self.assertGreater(longer["riseBounds"][0], 1)

    def test_limits_and_zero_current(self):
        idle = self.solve(current_a=0)
        self.assertEqual(idle["riseBounds"], [0, 0])
        self.assertEqual(idle["lossW"], 0)
        self.assertEqual(idle["peakC"], 30)
        self.assertFalse(self.solve(limit_c=31)["passed"])
        self.stack["width_mm"] /= 2
        self.assertFalse(self.solve()["passed"])

    def test_reject_invalid_tree_or_ports(self):
        for change in [dict(ports=[2, 1, 1]), dict(ports=[1, 2, 4]), dict(pins=["D1.2", "R1.1", "C1.1"]),
                       dict(edges=[(0, 2, .01), (1, 2, .01), (1, 0, .01)]),
                       dict(edges=[(0, 2, .01), (1, 2, .01), (1, 3, 0)]),
                       dict(edges=[(0, 2, .01), (1, 2, .01), (1, 3, math.nan)])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                thermal.solve(self.network | change, self.stack, **self.case)

    def test_reject_missing_material_unphysical_inputs_and_nonconvergence(self):
        for change in [dict(current_a=True), dict(current_a=-1), dict(current_a=math.inf),
                       dict(ambient_c=-300), dict(limit_c=30), dict(limit_c=math.nan)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.solve(**change)
        with self.assertRaisesRegex(ValueError, "no stable"):
            self.solve(current_a=100)
        with patch.object(thermal, "MAX_ITER", 1), self.assertRaisesRegex(ValueError, "did not converge"):
            self.solve()
        for key in self.stack:
            with self.subTest(key=key), self.assertRaises(ValueError):
                thermal.solve(self.network, self.stack | {key: 0}, **self.case)
        del self.stack["rho"]
        with self.assertRaises(ValueError):
            self.solve()
