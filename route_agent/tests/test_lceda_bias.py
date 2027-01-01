"""Synthetic controls for the bias sensitivity of a single 0201 bypass."""

import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import numpy as np

from route_agent.tests.test_lceda_gtr_cap import impedance, write_models
from scripts import lceda_bias as bias


class Bias(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def load(self, voltage, ambient=25):
        return bias.load(self.folder, voltage_v=voltage, ambient_c=ambient)

    def test_known_series_rlc_and_piecewise_bias(self):
        plot = dict(ambientC=25, biasV=[0, 3, 4, 6.3], changePercent=[0, -40, -70, -80])
        source = dict(partNumber=bias.cap.PART, plot=plot)
        with patch.object(bias.cap, "load", side_effect=lambda folder, hz: (impedance(hz), source)):
            zero, trial, limit = (self.load(v) for v in (0, 3.3, 6.3))
            with patch.dict(plot, ambientC=30), self.assertRaisesRegex(ValueError, "conditions"):
                self.load(3.3)
        self.assertEqual(trial["partNumber"], bias.cap.PART)
        self.assertEqual(trial["bandHz"], [1e4, 30e6])
        self.assertAlmostEqual(zero["capacitanceF"]*1e6, 1)
        self.assertAlmostEqual(trial["changePercent"], -49)
        self.assertAlmostEqual(trial["capacitanceF"]*1e6, .51)
        self.assertAlmostEqual(limit["capacitanceF"]*1e6, .2)
        self.assertAlmostEqual(trial["esrOhm"], .02)
        self.assertAlmostEqual(trial["eslH"]*1e9, 1)
        self.assertLess(trial["baseline"]["maxRelativeZ"], 1e-12)
        self.assertIsNone(trial["biasedMeasurementError"])
        self.assertIsNone(trial["productAcceptance"])
        hz = np.array([1e4, 1e6, 30e6])
        np.testing.assert_allclose(bias.impedance(zero, hz), impedance(hz))
        self.assertAlmostEqual(bias.impedance(trial, trial["resonanceHz"]), .02)
        json.dumps(trial, allow_nan=False)

    def test_no_clamping_or_unverified_inputs(self):
        for voltage in (True, "3.3", -1e-8, 6.30001, np.nan, np.inf):
            with self.subTest(voltage=voltage), self.assertRaisesRegex(ValueError, "voltage"):
                self.load(voltage)
        for temp in ("25", 24.999, np.nan):
            with self.subTest(temp=temp), self.assertRaisesRegex(ValueError, "ambient"):
                self.load(3.3, temp)
        for hz in ([], 9999, 30e6+1, [1e4, np.nan], 1e6+1j):
            with self.subTest(hz=hz), self.assertRaisesRegex(ValueError, "band"):
                bias.impedance({}, hz)
        (self.folder/(bias.cap.PART+".zip")).write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.load(0)

    def test_reject_negative_inductance_fit(self):
        hz = np.geomspace(*bias.BAND, 101)
        with self.assertRaisesRegex(ValueError, "passive"):
            bias._fit(hz, impedance(hz)-4j*np.pi*hz*1e-9)

    def test_reject_foreign_rf24_before_writing_output(self):
        root = self.folder
        (root/"project/pcb").mkdir(parents=True)
        (root/"project/pcb/board.epcb2").write_bytes(b"unknown copper")
        (root/"evidence").mkdir()
        (root/"evidence/reopened.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "expected RF24"):
            bias.simulate(root, root, root/"results")
        self.assertFalse((root/"results").exists())

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_archive_residuals_compare_against_interpolated_s1p(self):
        hz = np.geomspace(20, 120e6, 401)
        z = impedance(hz)
        with write_models(self.folder, hz, (z-50)/(z+50)):
            result = self.load(3.15)
            fit = result["baseline"]
            self.assertAlmostEqual(result["capacitanceF"]/fit["capacitanceF"], .65)
            grid = np.geomspace(*bias.BAND, fit["samples"])
            error = abs(bias.impedance(fit, grid)/np.interp(grid, hz, z)-1)
            self.assertGreater(error.max(), 0)
            self.assertAlmostEqual(error.max(), fit["maxRelativeZ"], places=10)
            self.assertAlmostEqual(np.mean(error**2)**.5, fit["rmsRelativeZ"], places=10)
            self.assertIsNone(result["source"]["plot"]["sweepBiasV"])
            self.assertFalse(result["source"]["s2p"]["used"])
            json.dumps(result, allow_nan=False)
