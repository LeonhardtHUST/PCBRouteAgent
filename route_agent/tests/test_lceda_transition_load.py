"""AC coupling polarity, one-port conversion limits and mixed-mode embedding."""

import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_transition_load as device


def fixture():
    parts = dict(P10=dict(properties={"PART_NUMBER": "MDT420M03001", "MFG.#1": "Amphenol",
                                      "Value": "MDT-420-M-03-001"}, pads=[]),
                 U9=dict(properties=dict(Value="XCZU47"), pads=[]))
    paths = []
    for i, (cap, pin, ball) in enumerate((("C77", "41", "AG38"), ("C78", "43", "AG39"))):
        near, far = device.PAIR[i], "gtr1_sata_rx_" + "pn"[i]
        parts["P10"]["pads"].append(dict(id=pin, number=pin, layer=1, net=near))
        parts["U9"]["pads"].append(dict(number=ball, net=far))
        props = {"MFG.#1": "Yageo", "PART_NUMBER": device.PART, "PART DESC": "CAP Ceramic 0.1µF 25V ±10% X7R Type 0603"}
        pads = [dict(number="1", net=far, layer=2), dict(id=cap, number="2", net=near, layer=2)]
        parts[cap] = dict(footprint="my-footprints:CC0603", nominalSI=1e-7, excluded=None, properties=props, pads=pads)
        paths.append(dict(ports=[dict(id=pin, pin="P10."+pin), dict(id=cap, pin=cap+".2")]))
    return parts, paths


def through(n):
    return np.tile(np.eye(4)[[1, 0, 3, 2]], (n, 1, 1))


def line():
    return dict(pins=device.PINS, portOhm=50, mixedOrder=["d1", "d2", "c1", "c2"], numericalAgreement=True,
                frequenciesHz=[10., 20., 30., 40.], mixedReal=through(4).tolist(), mixedImag=np.zeros((4, 4, 4)).tolist(),
                checks={}, portLocation="pad and annulus edges")


MODEL = (np.array([20., 30.]), np.array([.1-2j, .3+1j]), 0.)


class Coupling(unittest.TestCase):
    def test_both_polarities_and_downstream_pads(self):
        parts, paths = fixture()
        device.bind(parts, paths)
        for target, change, error in (
                (parts["P10"]["properties"], {"PART_NUMBER": "other"}, "connector"),
                (parts["C77"]["properties"], {"PART_NUMBER": "other"}, "capacitor"),
                (parts["C78"]["properties"], {"PART DESC": "CAP Ceramic 0.1µF 16V ±10% X7R Type 0603"}, "capacitor"),
                (parts["C78"], dict(nominalSI=1e-8), "capacitor"),
                (parts["C77"], dict(footprint="CC0402"), "capacitor"),
                (paths[1]["ports"][1], dict(id="C77"), "terminal"),
                (parts["U9"]["pads"][0], dict(number="AG39"), "receiver net"),
                (parts["C77"]["pads"][0], dict(net="gtr1_sata_rx_n"), "far terminal")):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(ValueError, error):
                device.bind(parts, paths)
        with self.assertRaisesRegex(ValueError, "pins"):
            device.bind(parts, paths[::-1])

    def test_unreviewed_model_rejected_before_opening_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/(device.PART+".zip")
            path.write_bytes(b"wrong data")
            with self.assertRaisesRegex(ValueError, "unverified YAGEO"):
                device.vendor(path)

    def test_complex_interpolation_with_no_extrapolation(self):
        f, z, _ = MODEL
        np.testing.assert_allclose(device.sample(f, z, [20, 25, 30]), [z[0], .2-.5j, z[1]])
        for values in ([], [19.9], [30.1], [np.nan], [25, 25], [29, 25]):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "out-of-band"):
                device.sample(f, z, values)
        for bad in (f[::-1], f[:1], np.array([20, np.inf])):
            with self.assertRaisesRegex(ValueError, "invalid device"):
                device.sample(bad, z, [20])

    def test_series_through_has_identical_normalized_modes(self):
        z = np.array([0, 1+2j, 100., .02-8e4j])
        loaded = device.series(through(len(z)), z)
        reflection, transmission = z/(100+z), 100/(100+z)
        expected = reflection[:, None, None]*np.eye(4) + transmission[:, None, None]*through(len(z))
        np.testing.assert_allclose(loaded, expected, atol=1e-13)
        for invalid in (-.01, np.nan, np.inf):
            with self.assertRaisesRegex(ValueError, "invalid series"):
                device.series(through(1), np.array([invalid]))

    def test_wrong_grid_order_reference_and_solver_rejected_before_loading(self):
        for change in (dict(pins=device.PINS[::-1]), dict(portOhm=100), dict(mixedOrder=["d1", "c1", "d2", "c2"]),
                       dict(portLocation="U9"), dict(numericalAgreement=False), dict(frequenciesHz=[1., 2., 3., 4.]),
                       dict(mixedReal=through(2)),
                       dict(frequenciesHz=[25., 20., 30., 40.]), dict(mixedImag=np.full((4, 4, 4), np.inf))):
            with self.subTest(change=change), patch.object(device, "_connected") as check, self.assertRaises(ValueError):
                device.analyze(line() | change, MODEL)
            check.assert_not_called()
        with self.assertRaisesRegex(ValueError, "S1P conversion"):
            device.analyze(line(), (MODEL[0], MODEL[1], .1))

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_four_samples_do_not_change_the_four_port_references(self):
        f = np.array([10., 20., 30., 40.])
        report = device.analyze(line(), (f, np.ones(4, complex), 0.))
        self.assertTrue(report["numericalAgreement"])
        np.testing.assert_allclose(report["loaded"]["sdd21Abs"], 100/101)

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_scikit_rf_with_mode_conversion_and_unequal_reflections(self):
        channel = line()
        s = through(4).astype(complex)*.7
        s[:, 0, 3] = s[:, 3, 0] = .1j
        s[:, 1, 1] = -.2j
        s[:, 3, 3] = .05
        channel.update(mixedReal=s.real.tolist(), mixedImag=s.imag.tolist())
        report = device.analyze(channel, MODEL)
        self.assertTrue(report["numericalAgreement"])
        self.assertEqual(report["frequenciesHz"], [20., 30.])
        self.assertEqual(report["excludedHz"], [10., 40.])
        self.assertLess(report["checks"]["maxDeltaMixedS"], 1e-12)
        self.assertEqual(report["bare"]["scd21Abs"], [.1, .1])
        self.assertNotEqual(report["bare"]["sdd11Abs"], report["loaded"]["sdd11Abs"])
        self.assertIsNone(report["productAcceptance"])
        json.dumps(report, allow_nan=False)
        with self.assertRaisesRegex(ValueError, "active"):
            device.analyze(line() | dict(mixedReal=through(4)*1.1), MODEL)
