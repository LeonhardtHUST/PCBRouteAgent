"""TI receiver direction, AC loading and frozen inputs."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_device_model as device


class Receiver(unittest.TestCase):
    def test_analytic_through_and_matched_load(self):
        through = np.array([0., 1., 1., 0.])
        y = np.array([0, 1/50, 1j/50])
        np.testing.assert_allclose(device.terminate(through, y), [[1, 2], [0, 1], [-1j, 1-1j]])
        channel = np.array([.1j, .7, .6, .3])
        np.testing.assert_array_equal(device.terminate(channel, .02), channel[:2])
        np.testing.assert_allclose(device.terminate(channel, 0.), [.6+.1j, 2])

    def test_invalid_load_or_singular_response(self):
        for y in (np.nan, -.01, np.inf):
            with self.assertRaisesRegex(ValueError, "invalid receiver"):
                device.terminate(np.zeros(4), y)
        with self.assertRaisesRegex(ValueError, "singular termination"):
            device.terminate(np.ones(4), 0.)

    def test_wrong_zip_or_report_rejected_before_running_spice(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            file = folder/"report.json"
            file.write_text("{}")
            with self.assertRaisesRegex(ValueError, "unverified TI model"):
                device.input_admittance(file, folder/"out")
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                device.simulate(folder, "wrong", folder, file, folder/"out")
            self.assertFalse((folder/"out").exists())

    def test_vtt_bias_is_limited_to_known_part_and_output_port(self):
        parts = dict(U22=dict(properties=dict(PART_NUMBER="TPS51200DRCT")),
                     C1=dict(properties=dict(PART_NUMBER="CC0603KRX5R5BB106"), nominalSI=10e-6,
                             pads=[dict(net="VTT"), dict(net="GND")]))
        model = dict(edges=[[1, 0, 10e-6, "C", "C1"], [2, 1, .1, "line", "trace"]],
                     curve="power_20um", portNodes=[[2, 0]], nodes=3)
        info = dict(pins=["U22.3", "U22.4"], pinFunctions=["VO_3", "PGND_4"])
        network = dict(models=[model], portInfo=[info], nominalF=10e-6)
        curves = {}
        expected = .1 + 1/(2j*np.pi*device.pdn.FREQ*9.83e-6)
        with patch.object(device.pdn, "spice", return_value=expected):
            result = device.vtt_bias("VTT", "U22", network, parts, curves, Path("."))
        self.assertTrue(result["numericalAgreement"])
        np.testing.assert_allclose(curves["VTT"][1], expected)
        self.assertLess(result["nominalOhm1kHz"], result["estimatedOhm1kHz"])
        with self.assertRaisesRegex(ValueError, "unverified VTT"):
            device.vtt_bias("other", "U22", network, parts, curves, Path("."))
        info["pins"][0] = "U22.5"
        with self.assertRaisesRegex(ValueError, "output port"):
            device.vtt_bias("VTT", "U22", network, parts, curves, Path("."))

    @patch.object(device, "RECEIVERS", {"U11"})
    def test_reverse_ports_and_reject_wrong_pads_or_power(self):
        nets = ["GND", "input", "GND", "output", "VCC_3.3V"]
        functions = ["OEN_1", "A_2", "GND_3", "Y_4", "VCCA_5"]
        pins = [dict(id=f"pad{i}", pinFunction=f, number=str(i), net=n)
                for i, (n, f) in enumerate(zip(nets, functions, strict=True), 1)]
        parts = dict(U11=dict(properties=dict(PART_NUMBER=device.PART, Value=device.PART), pads=pins,
                              footprint="my-footprints:SOT-23-5"),
                     U9=dict(properties=dict(PART_NUMBER=None), pads=[dict(id="d", number="D6", net="input")]))
        s = np.array([[1, 2, 3, 4]])
        models = {("input", "signal", ("U11.2", "U9.D6")): (("pad2", "d"), dict(open=[]), s)}
        (_, ports, _, oriented), = device.paths(parts, models)
        self.assertEqual(ports, ("U9.D6", "U11.2"))
        np.testing.assert_array_equal(oriented, [[4, 3, 2, 1]])
        for i, change, error in ((0, dict(net="EN"), "pinout"), (4, dict(net="VCC_5V"), "pinout"),
                                 (1, dict(id="different"), "pad identity"), (1, dict(net="lost"), "ambiguous")):
            with self.subTest(change=change), patch.dict(pins[i], change), self.assertRaisesRegex(ValueError, error):
                list(device.paths(parts, models))
        with self.assertRaisesRegex(ValueError, "inventory"):
            list(device.paths({}, {}))
