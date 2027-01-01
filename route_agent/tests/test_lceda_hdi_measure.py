"""Synthetic input controls only. These traces have no laboratory provenance."""

import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_hdi_measure as measure


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Calibration(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(measure, "knowledge_digest", return_value="e"*64))
        self.target = dict(pcbSha256="a"*64, inputDigest="b"*64, si=dict(ports=measure.PORTS),
                           pdn=dict(port="R1.1 to GND 16", biasV=3.3))
        self.models = dict(si=(measure.FREQ, np.tile([0, .8j, .7j, .1], (10, 1))),
                           pdn=(np.array([1e4, 1e7, 3e7]), np.array([[.01], [.11], [.21]], complex)))
        self.record = measure.template(deepcopy(self.target))
        self.record.update(origin="synthetic", labRecordSha256=self.write("lab-record.bin", b"synthetic only"))
        for domain, (hz, data) in self.models.items():
            for i, phase in enumerate(measure.CAPTURES):
                name = f"{domain}-{phase}"
                row = self.record["captures"][domain][phase]
                row.update(dict.fromkeys(measure.FIELDS, "synthetic"))
                row.update(captureId=name, capturedUtc=f"2026-01-0{i+1}T00:00:00Z",
                           rawSha256=self.write(name+".raw", name.encode()), uncertaintyRadius=.002)
                trace = data+(.005j if i else .01j)
                self.csv(domain, phase, hz, trace)

    def write(self, name, data):
        (self.folder/name).write_bytes(data)
        return sha(data)

    def csv(self, domain, phase, hz, trace):
        name = self.folder/f"{domain}-{phase}.csv"
        np.savetxt(name, np.column_stack((hz, trace.view(float))), delimiter=",", header=measure.header(domain), comments="")
        self.record["captures"][domain][phase]["csvSha256"] = sha(name.read_bytes())

    def evaluate(self, record=None, pinned=None):
        digest = self.write("captures.json", json.dumps(record or self.record).encode())
        with patch.object(measure, "baseline", return_value=(self.target, self.models)):
            result = measure.evaluate(self.folder, "c"*64, self.folder, pinned or digest)
        self.assertEqual(result["status"], "HOLD")
        self.assertIsNone(result["productAcceptance"])
        return result

    def test_all_complex_terms_are_independent_and_synthetic_cannot_qualify(self):
        result = self.evaluate()
        self.assertIn("synthetic only", result["gaps"])
        for domain, keys in measure.COLUMNS.items():
            values = result["comparisons"][domain]
            self.assertTrue(values["covered"])
            for key in keys:
                row = values["observed"][key]
                self.assertAlmostEqual(row["radius"], .012)
                self.assertAlmostEqual(row["holdoutMax"], .007)
        hz, trace = self.models["si"]
        held = trace.copy()
        held[2, 1] += .02j
        self.csv("si", "holdout", hz, held)
        si = self.evaluate()["comparisons"]["si"]
        self.assertFalse(si["covered"])
        row = si["observed"]["s21"]
        self.assertAlmostEqual(row["radius"], .012)
        self.assertEqual(row["holdoutOutside"], 1)
        self.assertEqual(row["holdoutWorstHz"], 3e8)

    def test_uncertainty_alone_can_exceed_frozen_radius(self):
        self.record["captures"]["si"]["holdout"]["uncertaintyRadius"] = .1
        self.assertFalse(self.evaluate()["comparisons"]["si"]["covered"])

    def test_lab_rejects_one_copied_complex_column(self):
        self.record["origin"] = "declaredLab"
        hz, model = self.models["si"]
        for phase, source, offset in (("calibration", "model", 0), ("holdout", "model", 0),
                                      ("holdout", "calibration", .01j)):
            with self.subTest(phase=phase, source=source):
                self.csv("si", "calibration", hz, model+.01j)
                trace = model+(.01j if phase == "calibration" else .005j)
                trace[:, 2] = model[:, 2]+offset
                self.csv("si", phase, hz, trace)
                result = self.evaluate()
                self.assertEqual(set(result["comparisons"]), {"pdn"})
                self.assertIn(f"si: {phase} s12 matches {source}", result["gaps"])

    def test_lab_checks_interpolated_pdn_model_at_capture_frequencies(self):
        self.record["origin"] = "declaredLab"
        hz = np.array([1e4, 2e7, 3e7])
        grid, model = self.models["pdn"]
        predicted = np.interp(hz, grid, model[:, 0])[:, None]
        self.csv("pdn", "calibration", hz, predicted+.01j)
        self.csv("pdn", "holdout", hz, predicted)
        result = self.evaluate()
        self.assertEqual(set(result["comparisons"]), {"si"})
        self.assertIn("pdn: holdout zOhm matches model", result["gaps"])
        predicted[1, 0] += 1e-12j
        self.csv("pdn", "holdout", hz, predicted)
        result = self.evaluate()
        self.assertTrue(result["comparisons"]["pdn"]["covered"])
        self.assertIn("lab provenance requires independent review", result["gaps"])

    def test_lab_requires_same_board_within_domain(self):
        self.record["origin"] = "declaredLab"
        self.record["captures"]["si"]["holdout"]["boardSerial"] = "second-test-board"
        result = self.evaluate()
        self.assertEqual(set(result["comparisons"]), {"pdn"})
        self.assertIn("si: boardSerial mismatch requires review", result["gaps"])

    def test_lab_cross_domain_reuse_requires_review_of_both_captures(self):
        self.record["origin"] = "declaredLab"
        for field in ("captureId", "rawSha256"):
            with self.subTest(field=field):
                record = deepcopy(self.record)
                rows = record["captures"]
                rows["pdn"]["holdout"][field] = rows["si"]["calibration"][field]
                if field == "rawSha256":
                    self.write("pdn-holdout.raw", b"si-calibration")
                result = self.evaluate(record)
                self.assertEqual(result["comparisons"], {})
                self.assertIn(f"si-calibration and pdn-holdout: reused {field} requires review", result["gaps"])

    def test_interpolate_only_pdn_model_inside_measured_band(self):
        hz = np.array([1e4, 2e7, 3e7])
        for phase, offset in (("calibration", .01), ("holdout", .003)):
            self.csv("pdn", phase, hz, np.array([[.01], [.16], [.21]], complex)+offset)
        pdn = self.evaluate()["comparisons"]["pdn"]
        self.assertTrue(pdn["interpolatedModel"])
        self.assertAlmostEqual(pdn["observed"]["zOhm"]["radius"], .012)
        for phase in measure.CAPTURES:
            self.csv("pdn", phase, hz+1, self.models["pdn"][1]+(.01 if phase == "calibration" else .02))
        self.assertNotIn("pdn", self.evaluate()["comparisons"])

    def test_manifest_board_model_port_bias_or_lab_evidence_mismatch(self):
        for change in (dict(pcbSha256="c"*64), dict(inputDigest="d"*64),
                       dict(si=dict(ports=measure.PORTS[::-1])), dict(pdn=dict(port="R1.1 to GND 16", biasV=0))):
            record = deepcopy(self.record)
            record["target"].update(change)
            self.assertEqual(self.evaluate(record)["comparisons"], {})
        self.assertEqual(self.evaluate(pinned="e"*64)["comparisons"], {})
        self.write("lab-record.bin", b"edited")
        self.assertEqual(self.evaluate()["comparisons"], {})

    def test_incomplete_evidence_keeps_other_domain(self):
        for key in measure.FIELDS:
            with self.subTest(key=key):
                record = deepcopy(self.record)
                record["captures"]["si"]["holdout"][key] = None
                self.assertEqual(set(self.evaluate(record)["comparisons"]), {"pdn"})
        for value in (False, -1., 0., "0.1"):
            self.record["captures"]["si"]["holdout"]["uncertaintyRadius"] = value
            self.assertNotIn("si", self.evaluate()["comparisons"])

    def test_duplicate_run_or_changed_raw_file(self):
        for field in ("captureId", "capturedUtc"):
            record = deepcopy(self.record)
            rows = record["captures"]["si"]
            rows["holdout"][field] = rows["calibration"][field]
            self.assertNotIn("si", self.evaluate(record)["comparisons"])
        self.write("si-calibration.raw", b"edited")
        self.write("pdn-holdout.csv", b"edited")
        self.assertEqual(self.evaluate()["comparisons"], {})

    def test_repeated_invalid_or_missing_samples(self):
        hz, trace = self.models["si"]
        for grid in (hz[::-1], np.repeat(1e8, len(hz)), hz[1:]):
            self.csv("si", "holdout", grid, trace[:len(grid)])
            self.assertNotIn("si", self.evaluate()["comparisons"])
        for data in (trace+.01j, trace*np.nan):
            self.csv("si", "holdout", hz, data)
            self.assertNotIn("si", self.evaluate()["comparisons"])
        for phase in measure.CAPTURES:
            self.csv("si", phase, hz[::3], trace[::3].copy()+(.01 if phase == "calibration" else .02))
        self.assertNotIn("si", self.evaluate()["comparisons"])

    def test_missing_baseline_and_missing_captures(self):
        result = measure.evaluate(self.folder, "c"*64)
        self.assertIn("manifest.json", result["gaps"][0])
        with patch.object(measure, "baseline", return_value=(self.target, self.models)):
            result = measure.evaluate(self.folder, "c"*64)
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(result["comparisons"], {})
        self.assertGreater(len(result["gaps"]), 1)


class Baseline(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_evidence_directories_must_stay_in_baseline(self):
        def choose(folder):
            return measure.paths(self.root, dict(measurementPaths=dict(study=folder)))["study"]

        self.assertEqual(choose("runs/1"), "runs/1")
        (self.root/"redirect").symlink_to(self.root.parent, target_is_directory=True)
        for folder in ("", "/tmp", "old/../trial", "redirect/branch"):
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, "path"):
                choose(folder)

    def test_laser_is_explicit_and_needs_both_meshes_raw_drives(self):
        wave = dict(ports=measure.PORTS, rawSha256={})
        for i, level in enumerate(("fine", "laser"), 1):
            wave["refinements"] = i
            wave[level] = dict(samples=[dict(frequencyHz=f, **dict.fromkeys(measure.COLUMNS["si"], [0, i])) for f in measure.FREQ])
            for drive in (f"{level}-1", f"{level}-2"):
                (self.root/drive).mkdir()
                for file in ("geometry.xml", "port_it_1", "port_it_2", "port_ut_1", "port_ut_2"):
                    name = drive+"/"+file
                    (self.root/name).write_bytes(name.encode())
                    wave["rawSha256"][name] = sha(name.encode())
            selected, values = measure.network(self.root, wave)
            self.assertEqual(selected, level)
            np.testing.assert_allclose(values, i*1j)
            for malformed in ([], [1], ["9j"], [False, True], [0, float("inf")]):
                with self.subTest(level=level, malformed=malformed), self.assertRaisesRegex(ValueError, "SI samples"):
                    bad = deepcopy(wave)
                    bad[level]["samples"][0]["s21"] = malformed
                    measure.network(self.root, bad)
        for name in ("fine-1/port_it_2", "laser-2/port_ut_1"):
            (self.root/name).write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "digest"):
                measure.network(self.root, wave)
            (self.root/name).write_bytes(name.encode())
