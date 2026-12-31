"""A prior shared return calibrates only matching local supply antipads."""
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from shapely import Point, box

from scripts import lceda_transition_pdn as pdn


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        # A merged void leaves a semicircle at the calibration via.
        outer = [-8, -8, 8, -8, 8, 8, -8, 8, -8, -8]
        hole = [0, 3, "ARC", 180, 0, -3, "L", 3, -3, "CARC", 180, 3, 3, 0, 3]
        self.fill = dict(pourFill=[dict(fill=True, strokeWidth=0, path=[outer, hole])])
        self.via = dict(netName="GND", viaType="NORMAL", viaDiameter=18, holeDiameter=8,
                        unusedInnerLayers=[], centerX=0, centerY=0)
        self.spec = dict(referenceNet="GND", copperOrder=[1, 15, 20, 32, 2], affectedPours=["P"],
                         candidate=dict(diameterMil=18, drillMil=8, unusedInnerLayers=[]))
        self.disk = {("VIA", "V"): self.via, ("POURED", '["POURED","P"]'): self.fill,
                     ("POUR", "P"): dict(layerId=20)}

    def calibrate(self, gap=20):
        spacing = {20: ({pdn.native.ZONE: gap}, {pdn.native.ZONE: 5})}
        with patch.object(pdn.native, "_rules", return_value=(spacing, 8, {})):
            return pdn.calibration(self.disk, {}, self.spec, "V")

    def test_visible_arc_of_merged_antipad_and_rule_floor(self):
        self.assertEqual(self.calibrate(), {20: 30})
        with self.assertRaisesRegex(ValueError, "undersized"):
            self.calibrate(gap=22)

    def test_reject_different_barrel_or_missing_land(self):
        for override in (dict(holeDiameter=10), dict(viaDiameter=22), dict(netName="VCC"),
                         dict(viaType="BLIND"), dict(unusedInnerLayers=[20])):
            with patch.dict(self.via, override), self.assertRaisesRegex(ValueError, "template"):
                self.calibrate()
        del self.disk["VIA", "V"]
        with self.assertRaisesRegex(ValueError, "missing calibration"):
            self.calibrate()

    def test_no_centered_arc_or_copper_closer_than_arc(self):
        with patch.dict(self.via, centerX=4), self.assertRaisesRegex(ValueError, "centered"):
            self.calibrate()
        self.fill["pourFill"].append(dict(fill=False, strokeWidth=.1, path=[[-6, 1, 6, 1]]))
        with self.assertRaisesRegex(ValueError, "centered"):
            self.calibrate()

    def test_reproduce_first_fit_and_exhaustive_reviews_without_ignoring_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root/"project/pcb/A.epcb2"
            snapshot = root/"evidence/reopened.json"
            board.parent.mkdir(parents=True)
            snapshot.parent.mkdir()
            board.write_bytes(b"board")
            snapshot.write_bytes(b'{"rules":{"config":{}}}')
            proof = dict(board=pdn.digest(board), snapshot=pdn.digest(snapshot))
            first = dict(self.spec, net="P", mate={"net": "N"}, trialMaxMm=.8, rejectedSites={"Via": 2})
            all_sites = dict(first, rejectedSites={"Via": 3})
            with (patch.object(pdn.feedback, "rebind", return_value=all_sites),
                  patch.object(pdn.native, "review", return_value=first)):
                for spec in (first, all_sites):
                    self.assertEqual(pdn._review(root, proof, spec), {})
                with self.assertRaisesRegex(ValueError, "stale"):
                    pdn._review(root, proof, dict(first, rejectedSites={}))
                board.write_bytes(b"stale")
                with self.assertRaisesRegex(ValueError, "changed source"):
                    pdn._review(root, proof, first)


@unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "benchmark mesher and quadratic FEM")
class TransitionSheetTests(unittest.TestCase):
    def setUp(self):
        self.window = box(-11, -8, 11, 8)
        self.site = Point(1, 1)
        self.local = {"P": ("VCC", 20, 17., 75, self.window)}
        self.args = self.local, self.window, self.site, {20: 3}

    def test_cross_assembly_and_fixed_electrodes_for_reopened_void(self):
        sheet = self.window - self.site.buffer(3, quad_segs=64)
        report = pdn._compare(*self.args, changed={"P": ("VCC", 20, 17., 75, sheet)})
        self.assertEqual(len(report["linear"]), 3)
        self.assertEqual(len(report["quadratic"]), 2)
        self.assertEqual(report["summary"]["maxPredictionErrorMicroOhm"], 0)
        result = report["summary"]["reopened"]
        self.assertGreater(result["worstDeltaMicroOhm"], 0)
        self.assertLess(result["crossDifferenceMicroOhm"], .01 * result["worstDeltaMicroOhm"])

    def test_incomplete_electrodes_changed_identity_and_invalid_hypothesis(self):
        damaged = self.window - Point(11, 0).buffer(1)
        with self.assertRaisesRegex(ValueError, "electrodes"):
            pdn._compare(*self.args, changed={"P": ("VCC", 20, 17., 75, damaged)})
        with self.assertRaisesRegex(ValueError, "changed power"):
            pdn._compare(*self.args, changed={"P": ("VDD", 20, 17., 75, self.window)})
        for radii in ({}, {20: True}, {20: -1}, {20: float("nan")}, {20: 8}):
            with self.assertRaisesRegex(ValueError, "antipad"):
                pdn._compare(*self.args[:-1], radii)
