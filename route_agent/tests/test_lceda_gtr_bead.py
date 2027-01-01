"""Synthetic RF24 bead bindings and stand-alone small-signal checks."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from route_agent.tests.test_lceda_gtr_pins import fixture
from scripts import lceda_gtr_bead as bead


class InputBeads(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.parts, files = fixture()
        props = {"Value": "MPZ1608S221AT", "Description": "MPZ1608S221AT 220 OHMS/100MHz",
                 "ALTIUM_VALUE": "220 OHMS/100MHz", "MFG.#1": "TDK",
                 "PART DESC": "Ferite Bead 220 Ohms/100 MHZ 2.2A Type 0603"}
        for ref in ("FB13", "FB14"):
            part = self.parts[ref]
            part["properties"].update(props)
            part["excluded"] = "no supported passive model"
            for p in part["pads"]:
                p.update(layer=1, id=ref+p["number"])
        fields = "".join(f'\t\t(property "{k}" "{v}")\n' for k, v in props.items())
        files["regs1.kicad_sch"] = files["regs1.kicad_sch"].replace(
            b'\t\t(property "Value" "FB0603")\n\t\t(property "Description" "FB0603")\n', fields.encode())
        for name, raw in files.items():
            if name != bead.pins.PACKAGE:
                (self.folder/name).write_bytes(raw)
        self.enterContext(patch.dict(bead.pins.HASHES, {k: bead.pins.source.digest(v) for k, v in files.items()}))

    def test_input_only_with_unresolved_supplies(self):
        beads, audit = bead.bind(self.parts, self.folder)
        self.assertEqual({k: b["regulator"] for k, b in beads.items()}, {"FB13": "U6", "FB14": "U5"})
        self.assertTrue(audit["activeSupplyModelBlocked"])
        self.assertTrue(audit["regulators"]["U6"]["calculated"]["exceedsNominalInput"])
        self.assertEqual(set(audit["separateU2FeedbackConflicts"]), {"R81", "R170"})
        self.assertIsNone(audit["productAcceptance"])

    def test_wrong_part_terminal_or_conflict(self):
        fb = self.parts["FB13"]
        for target, change, message in (
            (fb["properties"], {"PART_NUMBER": "MPZ1608S221ATD25"}, "schematic"),
            (fb["pads"][0], dict(net="Net-(C108-2)"), "FB13"),
            (fb["pads"][0], dict(layer=2), "TDK"),
            (fb["pads"][1], dict(id="FB141"), "ambiguous"),
            (fb, dict(excluded="conflicting package"), "TDK"),
            (self.parts["R81"], dict(nominalSI=6650), "feedback"),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(ValueError, message):
                bead.bind(self.parts, self.folder)

    def test_wrong_maker_even_if_schematic_agrees(self):
        name = "regs1.kicad_sch"
        raw = (self.folder/name).read_bytes().replace(b'"TDK"', b'"other"')
        (self.folder/name).write_bytes(raw)
        for ref in ("FB13", "FB14"):
            self.parts[ref]["properties"]["MFG.#1"] = "other"
        with patch.dict(bead.pins.HASHES, {name: bead.pins.source.digest(raw)}), self.assertRaisesRegex(ValueError, "TDK"):
            bead.bind(self.parts, self.folder)


class BeadModel(unittest.TestCase):
    def test_dc_and_complex_catalogue_point(self):
        self.assertEqual(bead.impedance(0), .039)
        self.assertAlmostEqual(bead.impedance(100e6), 236.017681084537+75.289568703652j)
        self.assertAlmostEqual(abs(bead.impedance(1e6)), 6.282558370128)

    def test_reject_wrong_grid_nonfinite_or_reversed_phase(self):
        z = bead.impedance(bead.GRID)
        table = np.column_stack((bead.GRID, z.real, z.imag))
        for invalid in (table[:-1], table[::-1], table*np.nan, table*[1, 1, -1]):
            with self.assertRaises(ValueError):
                bead.compare(invalid)

    @unittest.skipUnless(shutil.which("ngspice"), "requires ngspice")
    def test_independent_spice_elements(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"check"
            result = bead.sweep(out)
            self.assertEqual(result["ngspicePoints"], len(bead.GRID))
            self.assertLess(result["maxNgspiceRelative"], 1e-9)
            self.assertAlmostEqual(result["magnitude100MHzOhm"], 247.735473721678)
            with self.assertRaises(FileExistsError):
                bead.sweep(out)
