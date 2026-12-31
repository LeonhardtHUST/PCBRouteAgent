"""Synthetic one-port, shunt-through and chart controls for the GTR bypass."""

import json
import tempfile
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts import lceda_gtr_cap as cap


def impedance(f):
    return .02 + 2j*np.pi*f*1e-9 + 1/(2j*np.pi*f*1e-6)


def chart(f):
    rows = [dict(frequency=t, esr=z.real, impedance=abs(z), capacitance=-1/(2*np.pi*t*z.imag),
                 inductance=z.imag/(2*np.pi*t)) for t, z in zip(f, impedance(f), strict=True)]
    return dict(part_number=cap.PART, ambient_temp_c="25", freq_min=100, freq_max=1e10, frequency_values=rows,
                vbias_values=[dict(vbias=v, capacitance_change_percent=p) for v, p in [(0, 0), (6.3, -70)]])


def write_models(root, f, reflection):
    """Pair a known one-port with an unrelated matched two-port."""
    path = root/(cap.PART+".zip")
    one = np.c_[f, reflection.real, reflection.imag]
    two = np.c_[np.geomspace(1e4, 500e6, 401), np.zeros((401, 8))]
    with zipfile.ZipFile(path, "w") as archive:
        for n, instrument, rows in [(1, "E4990A", one), (2, "E5061B", two)]:
            header = f"!Keysight Technologies,{instrument},test\n!\n!\n!\n# Hz S RI R 50"
            with archive.open(f"{cap.PART}.S{n}P", "w") as stream:
                np.savetxt(stream, rows, header=header, comments="")
    data = json.dumps(chart(f)).encode()
    (root/(cap.PART+".json")).write_bytes(data)
    return patch.multiple(cap, ARCHIVE=cap.source.digest(path.read_bytes()), PLOT_HASH=cap.source.digest(data))


class Bypass(unittest.TestCase):
    def setUp(self):
        self.f = np.array([1e4, 1e5, 1e7, 8e7, 1e8])
        self.z = impedance(self.f)

    def test_signed_equivalents_and_independent_bias(self):
        data = chart(self.f)
        info = cap._plot(data, self.f, self.z)
        self.assertLess(data["frequency_values"][2]["capacitance"], 0)
        self.assertLess(info["maxRelativeS1pZ"], 1e-12)
        self.assertEqual(info["changePercent"], [0, -70])
        self.assertFalse(info["biasApplied"])
        self.assertIsNone(info["sweepBiasV"])

    def test_wrong_part_grid_columns_bias_or_control(self):
        data = chart(self.f)
        row = data["frequency_values"][2]
        for target, change in ((data, dict(part_number="other")), (data, dict(freq_max=1e7)),
                               (row, dict(frequency=1e5)), (row, dict(esr=-1)), (row, dict(capacitance=0)),
                               (row, dict(inductance=-1)), (row, dict(impedance=5)),
                               (data["vbias_values"][1], dict(capacitance_change_percent=-100))):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(ValueError, "Y-SIM"):
                cap._plot(data, self.f, self.z)
        with self.assertRaisesRegex(ValueError, "disagree"):
            cap._plot(data, self.f, self.z*1.01)

    def test_shunt_check_is_diagnostic_even_with_ideal_data(self):
        t = self.z/(25+self.z)
        net = SimpleNamespace(f=self.f, s=t[:, None, None]-np.eye(2))
        info = cap._two_port(net, self.f, self.z)
        self.assertEqual(info["comparedSamples"], 4)
        self.assertLess(info["maxRelativeS1pZ"], 1e-12)
        self.assertLess(info["maxShuntResidual"], 1e-12)
        self.assertFalse(info["used"])
        net.s[2, 1, 0] *= 2
        report = cap._two_port(net, self.f, self.z)
        self.assertGreater(report["maxRelativeS1pZ"], .9)
        self.assertEqual(report["worstHz"], self.f[2])
        self.assertGreater(report["maxDirectionDeltaOhm"], 0)
        self.assertFalse(report["used"])
        net.s[1, 0, 1] = 1
        with self.assertRaisesRegex(ValueError, "singular"):
            cap._two_port(net, self.f, self.z)

    def test_no_clamping_or_unverified_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in ([], [9999], [80000001], [1e4, np.nan], [1e4, 1e4], [2e4, 1e4], [[1e4]], [1e4+1j]):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "out-of-band"):
                    cap.load(root, bad)
            for suffix in (".zip", ".json"):
                (root/(cap.PART+suffix)).write_bytes(b"foreign")
            with self.assertRaisesRegex(ValueError, "unverified"):
                cap.load(root, [1e4])
            with patch.object(cap, "ARCHIVE", cap.source.digest(b"foreign")), self.assertRaisesRegex(ValueError, "source"):
                cap.load(root, [1e4])

    def test_archive_name_cannot_override_member_part_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/(cap.PART+".zip")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(cap.PART+".S1P", "")
                archive.writestr("other.S2P", "")
            (root/(cap.PART+".json")).write_bytes(b"{}")
            with patch.multiple(cap, ARCHIVE=cap.source.digest(path.read_bytes()), PLOT_HASH=cap.source.digest(b"{}")):
                with self.assertRaisesRegex(ValueError, "different MPN"):
                    cap.load(root, [1e4])

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_interpolation_excludes_conflicting_two_port_and_rejects_active_one_port(self):
        f = np.geomspace(20, 120e6, 401)
        z = impedance(f)
        s = (z-50)/(z+50)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with write_models(root, f, s):
                loaded, info = cap.load(root, self.f[:-1])
                np.testing.assert_allclose(loaded, np.interp(self.f[:-1], f, z))
                self.assertEqual(info["s2p"]["maxRelativeS1pZ"], 1.)
                self.assertFalse(info["s2p"]["used"])
                json.dumps(info, allow_nan=False)
            s[30] = 1.01
            with write_models(root, f, s), self.assertRaisesRegex(ValueError, "nonpassive"):
                cap.load(root, [1e4])
