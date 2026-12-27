"""Analytic checks for the ngspice ladder and rejection of stale samples."""

import cmath
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.lceda_ladder import solve

LOAD = dict(sourceOhm=0.1, sourceH=1e-9, esrOhm=0.03, eslH=0.5e-9, capF=1e-6)
PDN = dict(edges=[(0, 2, 0.02), (1, 2, 0.03)], ports=(0, 1, 2), load=LOAD, segments=4)


class Ladder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_two_port_series_resistance(self):
        # A 1-ohm resistor between matched 50-ohm ports. Node 0 is not ground.
        out = self.root / "series"
        result = solve(2, 0, [(0, 4, 0.25), (2, 4, 0.25)], (0, 2), 1e9, None, 3, out)
        for measured, expected in zip(result, (1, 100, 100, 1), strict=True):
            self.assertAlmostEqual(measured, expected / 101)
        self.assertIn("s_1_1 s_2_1 s_1_2 s_2_2", (out / "ladder.cir").read_text())
        self.assertTrue((out / "ngspice.log").stat().st_size)
        self.assertTrue((out / "result.dat").stat().st_size)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_lossy_matched_line_converges(self):
        freq = 1e9
        z = 5 + 2j * math.pi * freq * 250e-9
        y = z / 50**2
        expected = cmath.exp(-cmath.sqrt(z * y) * 0.03)
        coarse, fine = (solve(z, y, [(0, 1, 0.03)], (0, 1), freq, None, n, self.root / str(n)) for n in (4, 64))
        self.assertLess(abs(fine[1] - expected), abs(coarse[1] - expected) / 100)
        for actual, target in zip(fine, (0, expected, expected, 0), strict=True):
            self.assertAlmostEqual(actual, target, delta=3e-5)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_drive_into_parallel_source_and_decoupling_branches(self):
        freq, z = 1e6, 2 + 1j
        jw = 2j * math.pi * freq
        source = z * 0.02 + LOAD["sourceOhm"] + jw * LOAD["sourceH"]
        cap = z * 0.03 + LOAD["esrOhm"] + jw * LOAD["eslH"] + 1 / (jw * LOAD["capF"])
        ac = solve(z, 0, **PDN, freq=freq, out=self.root / "ac")
        self.assertAlmostEqual(ac, 1 / (1 / source + 1 / cap))
        dc = solve(z.real, 0, **PDN, freq=0, out=self.root / "dc")
        self.assertAlmostEqual(dc, z.real * 0.02 + LOAD["sourceOhm"])
        self.assertIn("\nop\n", (self.root / "dc" / "ladder.cir").read_text())

    def test_invalid_graph_or_parameters(self):
        args = dict(**PDN, z=2, y=0, freq=0, out=self.root / "bad")
        for invalid in (
            dict(z=-1), dict(z=math.nan), dict(y=1j), dict(z=1j), dict(segments=0), dict(segments=1.5),
            dict(edges=[(0, 1, 0.1), (2, 3, 0.01)]), dict(edges=[(0, 1, -0.1)]), dict(ports=(0, 1, -1)),
            dict(load=dict(LOAD, capF=0)), dict(ports=(0, 1), load=None),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                solve(**{**args, **invalid})
        self.assertFalse(args["out"].exists())

    def test_missing_stale_or_invalid_samples(self):
        with patch("scripts.lceda_ladder.subprocess.run") as run:
            out = self.root / "stale"
            with self.assertRaises(FileNotFoundError):
                solve(1, 0, **PDN, freq=10, out=out)
            (out / "result.dat").write_text("10 1 0")
            with self.assertRaises(FileExistsError):
                solve(1, 0, **PDN, freq=10, out=out)
            run.assert_called_once()
            for i, sample in enumerate(("20 1 0", "10 1", "10 1 nan", "10 1 0\n10 2 0")):
                out = self.root / str(i)
                run.side_effect = lambda *args, **kw: (kw["cwd"] / "result.dat").write_text(sample)
                with self.subTest(sample=sample), self.assertRaises(ValueError):
                    solve(1, 0, **PDN, freq=10, out=out)
