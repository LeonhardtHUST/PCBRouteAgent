"""Synthetic charts for the RFSoC 47 uF sensitivity. No vendor files needed."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_gtr_bulk as bulk


def impedance(f):
    s = 2j*np.pi*f
    return (.002+s*.25e-9+1/(s*30e-6) + .006/(1+s*1e-5) + .0004/(1+s*8e-7)
            + 1/(100+1/(s*.35e-9)) + 1/(30+1/(s*.1e-9))
            + 1/(350+s*28e-6+1/(s*.21e-9)))


def plot(x, y):
    """Two antialiased rows over a gray grid."""
    image = np.full((354, 456, 3), 100, np.uint8)
    rows = y.astype(int)
    fraction = np.rint(255*(y-rows)).astype(np.uint8)
    image[rows, x] = image[rows+1, x] = 0
    image[rows, x, 2] = 255-fraction
    image[rows+1, x, 2] = fraction
    return image


def images():
    x = np.arange(155, 336)
    z = impedance(1e4 * 10**((x-155)/46))
    v = np.arange(321)/128
    return [plot(x, 271-217*np.log10(abs(z)*1e3)/5), plot(x, 271-217*np.log10(z.real*1e3)/3),
            plot(47+np.arange(len(v)), 271-217*((40-8*v)-10)/40)]


class Bulk(unittest.TestCase):
    def setUp(self):
        self.pdf = Path(self.enterContext(tempfile.TemporaryDirectory()))/"copy.pdf"
        self.pdf.write_bytes(b"synthetic")
        self.f = np.geomspace(1e4, 8e7, 301)

    def test_end_to_end_with_synthetic_pdf_decoder(self):
        charts = [im.tobytes() for im in images()]

        def decode(cmd, *, input, check):
            self.assertTrue(check)
            self.assertEqual(input, b"synthetic")
            self.assertEqual(cmd[:-1], ["pdfimages", "-f", "2", "-l", "2", "-"])
            for i, data in enumerate(charts):
                Path(f"{cmd[-1]}-{i:03d}.ppm").write_bytes(b"P6\n456 354\n255\n"+data)

        self.enterContext(patch.object(bulk.subprocess, "run", side_effect=decode))
        self.enterContext(patch.multiple(bulk, PDF_SHA256=bulk.source.digest(self.pdf.read_bytes()),
                                         _RASTERS=list(map(bulk.source.digest, charts))))
        z, info = bulk.load(self.pdf, self.f)
        json.dumps(info, allow_nan=False)
        np.testing.assert_allclose(z, impedance(self.f), rtol=.001)
        self.assertTrue(np.all(z.real > 0))
        p = info["parameters"]
        self.assertTrue(all(v > 0 for branch in [p["series"], *p["parallel"]] for v in branch.values()))
        self.assertEqual(info["sweepBiasV"], 0)
        self.assertFalse(info["biasApplied"])
        self.assertEqual(info["bias"]["acVrms"], .5)
        for key, value in (("0.85", 33.2e-6), ("1.8", 25.6e-6)):
            self.assertAlmostEqual(info["bias"]["effectiveF"][key], value, delta=1e-9)
            low, high = info["bias"]["strokeRangeF"][key]
            self.assertTrue(low < value < high)
        self.assertIsNone(info["productAcceptance"])
        self.assertEqual((info["fit"]["samples"], info["holdout"]["samples"]), (136, 45))
        r = info["resonance"]
        self.assertLess(r["modelMinimumHz"], r["zeroReactanceHz"])
        low, high = r["chartWithinOnePixelHz"]
        self.assertTrue(low <= r["modelMinimumHz"] <= high)
        self.assertLess(abs(r["relativeHz"]), info["pixelUncertainty"]["frequencyFactor"]-1)
        charts.reverse()
        with self.assertRaisesRegex(ValueError, "calibration"):
            bulk.load(self.pdf, self.f)

    def test_reserved_columns_and_bias_do_not_train_the_model(self):
        charts = images()
        self.enterContext(patch.object(bulk, "_images", return_value=charts))
        baseline, first = bulk.load(self.pdf, self.f)
        charts[0][:, 166] = np.roll(charts[0][:, 166], 1, axis=0)
        charts[2] = np.roll(charts[2], 8, axis=0)
        z, info = bulk.load(self.pdf, self.f)
        np.testing.assert_array_equal(z, baseline)
        self.assertNotEqual(first["bias"], info["bias"])
        self.assertAlmostEqual(info["holdout"]["magnitude"]["maxPixels"], 1, delta=.01)
        charts[0][:, 166] = np.roll(charts[0][:, 166], 5, axis=0)
        with self.assertRaisesRegex(ValueError, "pixels"):
            bulk.load(self.pdf, self.f)
        charts[0][:, 166] = 0
        with self.assertRaisesRegex(ValueError, "missing"):
            bulk.load(self.pdf, self.f)

    def test_reject_foreign_pdf_and_bad_grids_before_decoding(self):
        with patch.object(bulk.subprocess, "run") as decode:
            for f in ([], [9999], [80000001], [1e4, np.nan], [2e4, 1e4], [1e4, 1e4], [1e4+1j], [[1e4]]):
                with self.subTest(f=f), self.assertRaisesRegex(ValueError, "out-of-band"):
                    bulk.load(self.pdf, f)
            with self.assertRaisesRegex(ValueError, "unverified"):
                bulk.load(self.pdf, self.f)
            decode.assert_not_called()
