"""Check the NOVA SI benchmark without downloading a board or importing a mesher."""

import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import lceda_nova_si as si


class NovaSI(unittest.TestCase):
    def test_changed_board_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(si, "SOURCE", Path(tmp)):
            path = Path(tmp, si.BOARD)
            path.parent.mkdir(parents=True)
            path.write_text("altered")
            with self.assertRaisesRegex(ValueError, "changed NOVA"):
                si.frozen(si.BOARD)

    def test_split_with_overlapping_parallel_mates(self):
        leg = si.Track(0j, 10j, 0.1, "In3.Cu")
        mates = [
            si.Track(0.5 + 8j, 0.5 + 1j, 0.1, leg.layer),
            si.Track(0.2 + 3j, 0.2 + 6j, 0.1, leg.layer),
            si.Track(0.1, 0.1 + 9j, 0.1, "In6.Cu"),
            si.Track(-1, 1, 0.1, leg.layer),
        ]
        self.assertEqual(list(si.sections(leg, mates)), [(1, 3), (2, 0.5), (3, 0.2), (2, 0.5), (2, 3)])

    def test_lossless_quarter_wave_transformer(self):
        quarter = si.line_scattering(0.5j * math.pi, 100, 50)
        # A 50-ohm load appears as 200 ohms, giving a reflection of +0.6.
        self.assertAlmostEqual(quarter[0], 0.6)
        self.assertAlmostEqual(quarter[1], -0.8j)
        reflection, transmission = si.join(quarter, quarter)
        self.assertAlmostEqual(reflection, 0)
        self.assertAlmostEqual(transmission, -1)

    def test_matched_uniform_stripline(self):
        profile = si.Profile(100, 424, 12, 54, 136, 0)
        # A homogeneous 50-ohm line with Dk=4 has C = 2/(50 c).
        c0 = 1 / (100 * si.c)
        with patch.object(si, "field", return_value=(c0, 4 * c0, 1e-6, 1)):
            result = si.solve_pair([[(profile, 50)]] * 2, 100, 4, 0, 0)
        self.assertAlmostEqual(result["static_ohm"], 100)
        self.assertAlmostEqual(result["flight_ps"], 1e11 / si.c)
        # With negligible skin effect, the TDR sees both wires halfway down
        # the route. At high frequency alpha approaches R' / (2 Zodd).
        wire_ohm = 0.05 / (58e6 * 100e-6 * 12e-6)
        self.assertAlmostEqual(result["tdr_route_ohm"], 100 + wire_ohm, delta=0.005)
        self.assertAlmostEqual(result["IL_15p25GHz_dB"], 20 / math.log(10) * wire_ohm / 100, delta=1e-5)

    def test_open_stub_changes_loss_but_not_flight_length(self):
        profile = si.Profile(100, 424, 12, 54, 136, 0)
        via = si.Barrel(0.2365, 0.1, 1.2785, 0.2, True)
        legs = [[(profile, 20), via, (profile, 30)]] * 2
        c0 = 1 / (100 * si.c)
        with patch.object(si, "field", return_value=(c0, 4 * c0, 1e-6, 1)):
            drilled = si.solve_pair(legs, 100, 4, 0, 0)
            uncut = si.solve_pair(legs, 100, 4, 0, 0, backdrill=False)
        self.assertAlmostEqual(drilled["flight_ps"], (50 + via.span) * 2e9 / si.c)
        self.assertEqual(drilled["flight_ps"], uncut["flight_ps"])
        self.assertGreater(uncut["IL_16GHz_dB"] - drilled["IL_16GHz_dB"], 1)

    def test_accuracy_and_mesh_limits_are_separate(self):
        ref = dict(static_ohm=100.0, flight_ps=350.0, tdr_fixed_ohm=99.0, tdr_route_ohm=97.0, mean_planar_trace_mm=57.0, IL_15p25GHz_dB=2.0, IL_16GHz_dB=2.1)
        boundary = dict(ref, static_ohm=105.0, IL_15p25GHz_dB=2.5)
        self.assertTrue(si.compare(boundary, boundary, ref)["passed"])
        for key, value in [("static_ohm", 94.9), ("flight_ps", 369), ("IL_16GHz_dB", 2.61)]:
            with self.subTest(metric=key):
                bad = dict(ref, **{key: value})
                self.assertFalse(si.compare(bad, bad, ref)["passed"])
        self.assertFalse(si.compare(dict(ref, static_ohm=96.0), ref, ref)["passed"])
        for bad in ({}, dict(ref, flight_ps=math.nan), dict(ref, IL_16GHz_dB=0)):
            with self.subTest(data=bad), self.assertRaises(ValueError):
                si.compare(ref, bad, ref)
