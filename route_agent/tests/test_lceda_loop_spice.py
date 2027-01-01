"""Check the AC sweep against voltage dividers and reject incomplete curves."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts.lceda_loop_spice import solve

A = dict(resistanceOhm=0.1, inductanceH=2e-9, capacitanceF=3e-12)
B = dict(resistanceOhm=0.4, inductanceH=5e-9, capacitanceF=7e-12)
DEVICE = dict(esrOhm=0.03, eslH=0.6e-9, capacitanceF=1e-6)
ARGS = dict(signal=[A, B], power=[B, A], device=DEVICE, source_ohm=0.05, source_h=3e-9)
RAW_HZ = np.append(np.logspace(4, 9, 101), 30e6)
HZ = np.sort(RAW_HZ)
JW = 2j * np.pi * HZ


def pi(section, termination):
    """Return input impedance and voltage ratio of one terminated pi section."""
    shunt = JW * section["capacitanceF"] / 2
    right = 1 / (shunt + 1 / termination)
    series = section["resistanceOhm"] + JW * section["inductanceH"] + right
    return 1 / (shunt + 1 / series), right / series


class LoopSpice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_ordered_ladders_and_bypass_positions(self):
        second, ratio_b = pi(B, 50)
        first, ratio_a = pi(A, second)
        at_input = first / (first + 50)
        source = 0.05 + JW * 3e-9
        cap = 0.03 + JW * 0.6e-9 + 1 / (JW * 1e-6)
        stub, _ = pi(B, pi(A, cap)[0])
        for tap, extra in enumerate(({}, dict(tapIndex=1, stub=[B, A]), dict(tapIndex=2))):
            with self.subTest(tap=tap):
                out = self.root / str(tap)
                data = solve(out, **(ARGS | dict(device=DEVICE | extra)))
                z = source
                for node in (2, 1, 0):
                    if node == tap:
                        z = 1 / (1 / z + 1 / (stub if tap == 1 else cap))
                    if node:
                        z, _ = pi(ARGS["power"][node - 1], z)
                np.testing.assert_allclose(data["hz"], HZ, rtol=1e-12)
                self.assertEqual(np.count_nonzero(data["hz"] == 30e6), 1)
                np.testing.assert_allclose(data["s11"], 2 * at_input - 1, atol=1e-11, rtol=1e-10)
                np.testing.assert_allclose(data["s21"], 2 * at_input * ratio_a * ratio_b, rtol=1e-10)
                np.testing.assert_allclose(data["z"], z, rtol=1e-10)
                for name in ("ladder.cir", "ngspice.log", "result.dat"):
                    self.assertGreater((out / name).stat().st_size, 0)

    def test_invalid_parameters_rejected_before_backend(self):
        out = self.root / "bad"
        for bad in (
            dict(signal=[]), dict(power=[]), dict(source_h=-1), dict(source_ohm=True),
            dict(power=[dict(A, resistanceOhm=0, inductanceH=0)]), dict(signal=[dict(B, capacitanceF=np.nan)]),
            dict(device={}), dict(device=dict(DEVICE, eslH=np.inf)), dict(device=dict(DEVICE, capacitanceF=0)),
            dict(device=dict(DEVICE, esrOhm="1\n.control")), dict(device=dict(DEVICE, stub=[{}])),
            *(dict(device=dict(DEVICE, tapIndex=tap)) for tap in (-1, 3, 0.5, False)),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                solve(out, **(ARGS | bad))
        self.assertFalse(out.exists())

    @patch("scripts.lceda_loop_spice.subprocess.run")
    def test_missing_stale_truncated_shifted_and_nonfinite_curves(self, run):
        out = self.root / "old"
        with self.assertRaises(FileNotFoundError):
            solve(out, **ARGS)
        with self.assertRaises(FileExistsError):
            solve(out, **ARGS)
        run.assert_called_once()
        rows = np.zeros((102, 7))
        rows[:, 0] = RAW_HZ
        shifted = rows.copy()
        shifted[50, 0] = HZ[49]
        cutoff = rows.copy()
        cutoff[-1, 0] = np.nextafter(30e6, np.inf)
        invalid = rows.copy()
        invalid[30, -1] = np.nan
        for i, data in enumerate((rows[:-1], rows[:, :-1], shifted, cutoff, invalid)):
            run.side_effect = lambda *args, **kw: np.savetxt(kw["cwd"] / "result.dat", data)
            with self.subTest(i=i), self.assertRaises(ValueError):
                solve(self.root / str(i), **ARGS)
