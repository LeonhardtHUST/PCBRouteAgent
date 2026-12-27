"""Check the distributed reference and rejection paths without a host or SPICE."""
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts import lceda_coupon_sim as sim
from scripts.prepare_lceda_coupon import coupon


class CouponTests(unittest.TestCase):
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
