"""Analytic and independent two-node checks for an externally AC-coupled clock."""
import unittest

import numpy as np

from scripts.lceda_clock_input import INPUTS, aperture, differential


class DifferentialClock(unittest.TestCase):
    def test_adc_port_identity_and_bypass_limits(self):
        ports, lo, hi = INPUTS["adc-dual"]
        self.assertEqual([r[2] for r in ports], ["U9.AD5", "U9.AD4"])
        self.assertEqual((lo, hi), (1e9, 5e9))
        self.assertNotIn("adc-quad", INPUTS)
        self.assertNotEqual(ports, INPUTS["dac"][0])

    def test_symmetric_pair_and_sine_bounds(self):
        line = [0, .8j, .8j, -.2]
        self.assertAlmostEqual(differential(line, line), .8j)
        low, high = aperture(np.array([500e6, 2e9]), np.array([.8, .8]))
        np.testing.assert_allclose(low, [10 / np.pi, .9 / .8])
        np.testing.assert_allclose(high, 3.5)

    def test_floating_bridge_against_thevenin_nodes(self):
        # With matched sources the receive-side impedances follow from S22.
        # Solve for the two terminal voltages with an explicit 100 ohm bridge.
        p, n = np.array([[0, .72j, .72j, .2j], [0, .6, .6, -.25]], complex)
        y = (1 - np.array([p[3], n[3]])) / (50 * (1 + np.array([p[3], n[3]])))
        g = np.diag(y) + np.array([[1., -1.], [-1., 1.]]) / 100
        v0 = np.array([p[1] / (1-p[3]), -n[1] / (1-n[3])])
        v = np.linalg.solve(g, v0*y)
        self.assertAlmostEqual(differential(p, n), v[0]-v[1])

    def test_reject_unusable_samples(self):
        for x in (np.nan, 0, np.inf, -1):
            with self.assertRaises(ValueError):
                aperture(1e9, x)
        for pair in (([1], [1]), ([0, 1, 1, 0], [0, np.nan, 1, 0]), ([0, 0, 0, 1], [0, 0, 0, 1])):
            with self.assertRaises(ValueError):
                differential(*pair)
