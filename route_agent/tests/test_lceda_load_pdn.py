"""Separate physical RFSoC pins, electrical ports and per-role checks."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import lceda_load_pdn as pdn


class PinFunctions(unittest.TestCase):
    def test_grounded_sense_pin_is_not_a_power_return(self):
        positive = dict(pin="U8.2", pinFunction="VSENSEP7_2")
        negative = dict(pin="U8.1", pinFunction="VSENSEM6_1")
        pair = pdn.port_info(positive, negative, "LTC2977")
        self.assertEqual(pair["group"], "sense")
        self.assertEqual(pair["pinRoles"], ["sense", "sense"])
        self.assertEqual(pair["pinFunctions"], ["VSENSEP7_2", "VSENSEM6_1"])
        supply = dict(pin="U8.15", pinFunction="VPWR_15")
        self.assertEqual(pdn.port_info(supply, negative, "LTC2977")["group"], "unknown")
        self.assertEqual(pdn.port_info(supply, dict(pin="U8.19", pinFunction="WP_19"), "LTC2977")["group"], "unknown")

    def test_supply_requires_both_explicit_functions(self):
        for name, ground in (("VCCINT_AB24_AB24", "GND_AB25_AB25"), ("VDDQ3_AB24", "VSSQ4_AB25"),
                             ("DAC_AVCCAUX_AB24_AB24", "DAC_GND_AB25_AB25"), ("VIN2_1_AB24", "PGND_AB25")):
            with self.subTest(name=name):
                info = pdn.port_info(dict(pin="U9.AB24", pinFunction=name), dict(pin="U9.AB25", pinFunction=ground), "")
                self.assertEqual(info["group"], "supply")
        for label in (None, "VOUT1_1_5", "VDDO_SEL_5", "VOUT_EN2_5", "VCC_6", "ADC_VIN_5", "OE_5"):
            info = pdn.port_info(dict(pin="U1.5", pinFunction=label), dict(pin="U1.3", pinFunction="GND_3"), "")
            self.assertEqual(info["group"], "unknown")
        v1 = dict(pin="U14.1", pinFunction="V1_1")
        self.assertEqual(pdn.pin_role(v1, "LTC2991CMS"), "sense")
        self.assertEqual(pdn.pin_role(v1, "other"), "unknown")


class DistinctPorts(unittest.TestCase):
    # The highest resistance belongs to the sense path. Two supply pads
    # share a node, also used by an unclassified pad.
    edges = [(1, 0, 100e-6, "C", "C1"), (2, 1, 12, "line", "s"), (3, 1, 1, "line", "p")]
    pairs = [(2, 0), (3, 0), (3, 0), (3, 0)]
    info = [dict(group=g) for g in ("sense", "supply", "supply", "unknown")]

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_supply_peak_gets_its_own_deck_and_duplicate_nodes_share_one_solve(self):
        with tempfile.TemporaryDirectory() as tmp:
            curves = {}
            with patch.object(pdn, "impedance", wraps=pdn.impedance) as solve:
                result = pdn.check_ports(self.edges, self.pairs, 4, self.info, "example", curves, Path(tmp))
                solve.assert_called_once_with(self.edges, [(2, 0), (3, 0)], 4)
            self.assertEqual(result["uniqueNodePairs"], 2)
            self.assertEqual(result["ngspiceChecks"], 2)
            self.assertEqual(result["ngspicePort"], 0)
            groups = result["groups"]
            self.assertEqual(groups["supply"]["physicalPairs"], 2)
            self.assertEqual(groups["supply"]["uniqueNodePairs"], 1)
            self.assertEqual(groups["supply"]["ngspicePort"], 1)
            self.assertEqual(groups["unknown"]["ngspicePort"], 3)
            self.assertGreater(groups["sense"]["peakOhm"], groups["supply"]["peakOhm"])
            for role, node in (("sense", 2), ("supply", 3), ("unknown", 3)):
                directory = Path(tmp)/groups[role]["ngspiceDirectory"]
                self.assertIn(f"Vtest {node} 0 ", (directory/"network.cir").read_text())
            self.assertLess(result["maxNgspiceRelative"], 1e-6)
            self.assertEqual(curves["example"].shape, (4, len(pdn.FREQ)))
            np.testing.assert_array_equal(curves["example"][1], curves["example"][2])

    def test_secondary_failure_is_exposed_when_overall_peak_agrees(self):
        z = pdn.impedance(self.edges, self.pairs[:2], 4)
        with patch.object(pdn, "spice", side_effect=[z[0], 1.02*z[1]]):
            report = pdn.check_ports(self.edges, self.pairs[:2], 4, self.info[:2], "test", {}, Path("."))
        self.assertAlmostEqual(report["ngspiceRelative"], 0)
        self.assertAlmostEqual(report["maxNgspiceRelative"], .02)
        self.assertEqual(report["groups"]["unknown"], dict(physicalPairs=0, uniqueNodePairs=0))

    def test_invalid_physical_pairs_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid physical ports"):
            pdn.simulate_network({}, None, {}, [("a", "b"), ("a", "b")], "test", {}, Path("."), [])
