"""Check the distributed reference and rejection paths without a host or SPICE."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_coupon_sim as sim
from scripts.prepare_lceda_coupon import coupon


class CouponTests(unittest.TestCase):
    def test_reopened_widths_require_reviewed_signal_and_power_default(self):
        geometry = dict(rules=dict(track_width_mm=.6604))
        intent = dict(LED_X={})
        traces = [dict(Net=name, Layer=1, LineWidth=10) for name in ("LED_X", "V_LED")]
        self.assertEqual(sim.coupon_widths(geometry, intent, traces), dict(LED_X=.254, V_LED=.254))
        traces[1]["LineWidth"] = 26
        with self.assertRaisesRegex(ValueError, "width"):
            sim.coupon_widths(geometry, intent, traces)
        row = dict(layer=1, referenceLayer=15, impedanceOhm=50.1, widthMm=.254)
        intent["LED_X"]["impedanceCalibration"] = [row]
        self.assertEqual(sim.coupon_widths(geometry, intent, traces), dict(LED_X=.254, V_LED=.6604))
        for change in (dict(referenceLayer=16), dict(widthMm=.25), dict(impedanceOhm=45)):
            intent["LED_X"]["impedanceCalibration"] = [dict(row, **change)]
            with self.assertRaises(ValueError):
                sim.coupon_widths(geometry, intent, traces)

    def test_per_net_sections_and_mesh_checks(self):
        params = dict(width_mm=.254, thickness_mm=.035, height_mm=.148, dk=4.2)
        loss = dict(params, rho=1.724e-8, ground_mm=.015, df=.017, mask_df=.02)
        nets = dict(LED_X=dict(edges=[(0, 1, .01)], ports=(0, 1)),
                    V_LED=dict(edges=[(0, 1, .01), (0, 2, .02)], ports=(0, 1, 2)))
        intent = dict(LED_X=dict(impedanceOhm=50, maxDelayPs=150),
                      V_LED=dict(bandHz=[1e4, 3e7], rippleV=.05, stepA=.1))

        def field(width_mm, fine, **kwargs):
            ratio = .254 / width_mm
            if width_mm == .508 and not fine:
                ratio *= 1.1
            return dict(Z_ohm=50*ratio, delay_ps_mm=5., L_H_m=250e-9*ratio, C_F_m=100e-12/ratio,
                        filling=1., mask_filling=0.)

        def ladder(z, y, edges, ports, freq, load, segments, path):
            if load is None:
                return sim.channel(z, y, edges[0][2], 50)
            return sim.driving_point(z, y, edges, ports, freq, load)

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sim._section_fields.cache_clear()
        self.addCleanup(sim._section_fields.cache_clear)
        with patch.object(sim, "solve", side_effect=field) as solve, \
                patch.object(sim.lceda_ladder, "solve", side_effect=ladder), \
                patch.object(sim.subprocess, "check_output", return_value="\ntest"):
            base = sim.solve_networks(root / "base", params, loss, nets, intent)
            self.assertEqual(solve.call_count, 4)
            self.assertEqual(base["sections"], dict(LED_X=loss, V_LED=loss))
            base["fields"]["fem"][1]["Z_ohm"] = 0  # Report edits cannot poison the cache.
            wide = sim.solve_networks(root / "wide", params, loss, nets, intent,
                                      widths_mm=dict(LED_X=.254, V_LED=.762))
            self.assertEqual(solve.call_count, 8)
            self.assertEqual(wide["stack"]["width_mm"], .254)
            self.assertEqual(wide["sections"]["V_LED"], dict(loss, width_mm=.762))
            self.assertTrue(wide["crossCheck"]["passed"])
            self.assertEqual(wide["outputs"]["fem.s2p"], base["outputs"]["fem.s2p"])
            for name, values in wide["values"].items():
                self.assertEqual(values["impedanceOhm"], 50)
                self.assertLess(values["dcOhm"], base["values"][name]["dcOhm"])
                self.assertLess(values["peakOhm"], base["values"][name]["peakOhm"])
            swapped = sim.solve_networks(root / "swapped", params, loss, nets, intent,
                                         widths_mm=dict(LED_X=.762, V_LED=.254))
            self.assertEqual(solve.call_count, 8)
            self.assertEqual(swapped["outputs"]["pdn.csv"], base["outputs"]["pdn.csv"])
            self.assertLess(swapped["values"]["ngspice"]["impedanceOhm"], 50)
            bad = sim.solve_networks(root / "bad", params, loss, nets, intent,
                                     widths_mm=dict(LED_X=.254, V_LED=.508))
            self.assertGreater(bad["sectionChecks"]["V_LED"]["fieldMeshChange"], .03)
            self.assertEqual(bad["sectionChecks"]["LED_X"]["fieldMeshChange"], 0)
            self.assertFalse(bad["crossCheck"]["passed"])

    def test_reject_partial_or_invalid_widths_before_solving(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "invalid"
        nets = dict(LED_X={}, V_LED={})
        for widths in ({}, dict(V_LED=.254), dict(LED_X=.254, V_LED=.762, GND=1),
                       *(dict(LED_X=.254, V_LED=w) for w in (0, -1, True, "1", np.nan, np.inf))):
            with self.subTest(widths=widths), self.assertRaisesRegex(ValueError, "width"):
                sim.solve_networks(path, {}, {}, nets, {}, widths_mm=widths)
        with self.assertRaisesRegex(ValueError, "stack"):
            sim.solve_networks(path, dict(width_mm=.254), dict(width_mm=.762), nets, {})
        self.assertFalse(path.exists())

    def test_matched_line_and_dc(self):
        omega = 2*np.pi*1e9
        length = .01
        s = sim.channel(1j*omega*250e-9, 1j*omega*100e-12, length, 50)
        self.assertAlmostEqual(s[0], 0)
        self.assertAlmostEqual(s[1], np.exp(-1j*omega*length*5e-9))
        self.assertEqual(s[1], s[2])
        load = dict(sourceOhm=.01, sourceH=1e-9)
        self.assertAlmostEqual(sim.driving_point(1, 0, [(0, 1, .01), (0, 2, .02)], (0, 1, 2), 0, load), .03)

    def test_reject_partial_or_invalid_sweeps(self):
        f = np.r_[0, np.geomspace(1e4, 3e7, 121)]
        s = np.zeros((2, 101, 4), complex)
        s[:, :, 1:3] = .8
        z = np.full((2, 122), .1, complex)
        self.assertTrue(sim.compare(f, s, z)["passed"])
        with self.assertRaises(ValueError):
            sim.compare(f, s[:, :-1], z)
        z[1, -1] *= 2
        self.assertFalse(sim.compare(f, s, z)["passed"])
        z[1, -1] = np.nan
        with self.assertRaises(ValueError):
            sim.compare(f, s, z)
        s[1, 1, 3] = 1.2
        with self.assertRaises(ValueError):
            sim.compare(f, s, np.ones_like(z))

    def test_file_order_and_input_identity(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "export.s2p"
            sim.write_s2p(path, [1], [[.1, .2j, .3, -.4j]])
            self.assertEqual(list(map(float, path.read_text().splitlines()[-1].split())),
                             [1, .1, 0, 0, .2, .3, 0, 0, -.4])
            with self.assertRaises(FileExistsError):
                sim.write_s2p(path, [], [])
        with self.assertRaises(ValueError):
            coupon(b"unregistered", 148, True)
        with self.assertRaisesRegex(ValueError, "duplicate stack"):
            sim.physical('{"type":"DOCHEAD"}||{"docType":"PCB"}|\n' +
                         ('{"type":"LAYER_PHYS","id":"[1,1]"}||{}|\n' * 2))
