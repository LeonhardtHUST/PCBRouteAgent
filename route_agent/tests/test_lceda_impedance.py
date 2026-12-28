"""The section solver must run only after both source and native track checks."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import lceda_impedance


class ImpedanceInputs(unittest.TestCase):
    def test_native_tracks_gate_and_accompany_the_calibration(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        board = directory / "board.kicad_pcb"
        board.write_text("(kicad_pcb)")
        geometry = {"lines": []}
        (directory / "board.geometry.json").write_text(json.dumps(geometry))
        output = directory / "calibration.json"
        argv = ["impedance", "--baseline", str(directory), "--layer", "1", "--bare",
                "--width-mm", ".15", "--out", str(output)]
        self.enterContext(patch.object(sys, "argv", argv))

        pcbnew, orp, stack = Mock(), Mock(), Mock()
        orp.copper_section.return_value = ([], [])
        orp.source_tracks.return_value = []
        self.enterContext(patch.dict(sys.modules, {
            "pcbnew": pcbnew, "orp_layers": orp, "pcb_world.lceda.stack": stack,
            "pcb_world.lceda.serialized": Mock(),
        }))
        solver = self.enterContext(patch.object(lceda_impedance, "calibrate", return_value={}))
        stack.verify_tracks.side_effect = ValueError("track mismatch")
        with self.assertRaisesRegex(ValueError, "track mismatch"):
            lceda_impedance.main()
        orp.source_tracks.assert_called_once_with(pcbnew.LoadBoard.return_value, pcbnew)
        stack.verify_tracks.assert_called_once_with(geometry, [], board=board)
        solver.assert_not_called()
        self.assertFalse(output.exists())

        stack.verify_tracks.side_effect = None
        stack.verify_tracks.return_value = {}
        lceda_impedance.main()
        solver.assert_called_once_with(geometry, 1, [.15], 0., 1.)
        report = json.loads(output.read_bytes())
        self.assertEqual(report["sourceTracks"], [])
        self.assertEqual(report["trackRecordLengthMm"], {})
