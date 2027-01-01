"""A solver may only use the proposed bridges if the trusted editor sample matches."""
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts import lceda_hdi_repair as repair
from scripts.lceda_hdi_repair import reconcile


class Readback(unittest.TestCase):
    def setUp(self):
        state = {kind: [] for kind in ("Arc", "Pad", "Pour", "Poured", "Fill", "Region", "Polyline")}
        state.update(Line=[dict(PrimitiveId="protected", Net="P")], Via=[dict(PrimitiveId="via", Net="P")],
                     Component=[dict(PrimitiveId="C", Component=dict(uuid="C1"), Footprint=dict(uuid="F1"))])
        self.before = dict(rats=dict(hasMore=False, total=0, items=[]), drc=[], layers=[16], rules={}, state=state)
        self.lines = [dict(net="GND", layer=16, width=26, x1=735, x2=809, y1=300, y2=300)]
        self.after = deepcopy(self.before)
        self.after["state"]["Line"].append(dict(PrimitiveId="new", PrimitiveLock=False, PrimitiveType="Line",
                                                 Net="GND", Layer=16, StartX=735, EndX=809.0000000001,
                                                 StartY=300, EndY=300, LineWidth=26))

    def test_reconcile_by_identity_and_geometry(self):
        self.after["state"]["Line"].reverse()
        self.after["state"]["Component"][0]["Footprint"]["libraryUuid"] = "copied"
        reconcile(self.before, self.after, self.lines)
        self.assertEqual(len(self.before["state"]["Line"]), 1)
        self.after["state"]["Component"][0]["Footprint"]["uuid"] = "changed"
        with self.assertRaisesRegex(ValueError, "Component"):
            reconcile(self.before, self.after, self.lines)

    def test_reject_mismatched_or_incomplete_copper(self):
        for change in [dict(Layer=31), dict(EndX=809.0001), dict(Net="P"), dict(PrimitiveLock=True),
                       dict(PrimitiveId="protected"), dict(LineWidth=float("nan"))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                sample = deepcopy(self.after)
                sample["state"]["Line"][-1].update(change)
                reconcile(self.before, sample, self.lines)
        for kind in ("Via", "Line"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sample = deepcopy(self.after)
                sample["state"][kind][0]["Net"] = "other"
                reconcile(self.before, sample, self.lines)
        with self.assertRaises(ValueError):
            reconcile(self.before, self.after, self.lines*2)

    def test_reject_incomplete_or_unclean_check(self):
        for changes in [dict(rats=dict(hasMore=True, total=0, items=[])), dict(drc=[{}]),
                        dict(layers=[]), dict(rules=dict(clearance=0))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                reconcile(self.before, dict(self.after, **changes), self.lines)


class SweepReplay(unittest.TestCase):
    def test_pinned_comparison_replays_every_mesh_and_checks_raw_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        drive = root/"fine-1"
        drive.mkdir()
        probe = drive/"port_ut_1"
        probe.write_bytes(b"probe")
        path = root/"summary.json"
        (root/"model.json").write_text('{"z":{"16":0}}')
        raw = repair.wave.raw_hashes(root)
        row = dict(samples=[dict(s21=[.8, -.1])], drives=[{}, {}])
        levels = dict(coarse=row, fine=row, laser=row)
        record = dict(levels, inputDigest="input", rawSha256=raw, diagnostics={"energyDecayed": False})
        path.write_text(json.dumps(record))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        candidates = dict(top=dict(inputDigest="input", lines=[]))

        def run(*pins):
            return repair._replay({}, dict(lines=[]), candidates, pins)

        entry = ("top", path, digest)
        with patch.object(repair.wave, "model", return_value={"z": {16: 0}}), \
                patch.object(repair.wave, "analyze", return_value=(levels, record["diagnostics"])) as analyze:
            self.assertEqual(run(entry), ({"top": record}, {"top": digest}))
            analyze.assert_called_once_with(root, {"z": {16: 0}}, True, audit=True, bipolar=False)
            with self.assertRaisesRegex(ValueError, "wrong excitation"):
                repair._replay({}, dict(lines=[]), candidates, [entry], bipolar=True)
            alternate = root/"bipolar.json"
            alt = dict(record, excitation="bipolar", pulseHz=dict(center=1.9e9, max=1.9e9),
                       maxSteps=120000, fineMaxSteps=180000, laserMaxSteps=390000)
            alternate.write_text(json.dumps(alt))
            pulse = ("top", alternate, hashlib.sha256(alternate.read_bytes()).hexdigest())
            with self.assertRaisesRegex(ValueError, "wrong excitation"):
                run(pulse)
            repair._replay({}, dict(lines=[]), candidates, [pulse], bipolar=True)
            analyze.assert_called_with(root, {"z": {16: 0}}, True, audit=True, bipolar=True)
            alternate.write_text(json.dumps(dict(alt, fineMaxSteps=64000)))
            with self.assertRaisesRegex(ValueError, "wrong bipolar sampling"):
                repair._replay({}, dict(lines=[]), candidates,
                               [("top", alternate, hashlib.sha256(alternate.read_bytes()).hexdigest())], bipolar=True)
            with self.assertRaisesRegex(ValueError, "repeated"):
                run(entry, entry)
            with self.assertRaisesRegex(ValueError, "evidence digest"):
                run(("top", path, "x"*64))
            analyze.return_value = (levels, {"energyDecayed": True})
            with self.assertRaisesRegex(ValueError, "replay mismatch"):
                run(entry)
            analyze.return_value = (dict(levels, laser=dict(row, samples=[])), record["diagnostics"])
            with self.assertRaisesRegex(ValueError, "replay mismatch"):
                run(entry)
            probe.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "records"):
                run(entry)


class PostRepair(unittest.TestCase):
    def test_only_reopened_winner_can_be_solved_again(self):
        from scripts import lceda_hdi_feedback as feedback

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        device = dict(voltageV=3.3)
        programs = {"solver": "hash"}
        receipt = dict(run="baseline")
        study = dict(receipt=receipt, receiptSha256="pin", reopenedCandidate="1", device=device,
                     model=dict(apertureMm=1.4, programs=programs),
                     decision=dict(winner="1", inputDigests={"1": "original"}))
        plan, geometry = {}, {}
        checked = dict(readbackSha256="snapshot", net="LED_X", apertureMm=1.4, after=["coverage"],
                       inputDigest=repair.joint.input_digest(plan, geometry), receiptSha256="pin",
                       originalInputDigest="original")
        path = root/"report.json"
        path.write_text(json.dumps(study))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()

        def run(**changes):
            repair.rescore(plan, geometry, dict(checked, **changes), receipt, (path, digest, root), root)

        self.enterContext(patch.object(feedback.bias, "load", return_value=device))
        sources = self.enterContext(patch.object(feedback, "solver_programs", return_value=programs))
        result = dict(referenceCoverage={"LED_X": ["coverage"]})
        solve = self.enterContext(patch.object(feedback, "solve", return_value=result))
        for changes in (dict(readbackSha256=None), dict(receiptSha256="other"), dict(net="V_LED"),
                        dict(originalInputDigest="wrong"), dict(inputDigest="other"), dict(apertureMm=3)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "reopened winner"):
                run(**changes)
        sources.return_value = {}
        with self.assertRaisesRegex(ValueError, "solver"):
            run()
        solve.assert_not_called()
        sources.return_value = programs
        run()
        solve.assert_called_once()
        evidence = json.loads((root/"result.json").read_bytes())
        self.assertEqual(evidence["referenceReportSha256"], digest)
        self.assertEqual(evidence["readbackSha256"], "snapshot")
        self.assertIsNone(evidence["productAcceptance"])
