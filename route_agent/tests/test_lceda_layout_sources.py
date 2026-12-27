"""Exercise layout estimates and private indexing without books, OCR or a host."""
import hashlib
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import lceda_layout_sources as sources

SKILL = Path(__file__).resolve().parents[2] / ".agents/skills/pcb-layout"
estimate = runpy.run_path(str(SKILL / "scripts/estimates.py"))


class LayoutEstimates(unittest.TestCase):
    def test_impedance_and_time_units(self):
        self.assertAlmostEqual(estimate["microstrip_ohm"](0.18, 0.035, 0.1, 4), 45.117, places=3)
        self.assertAlmostEqual(estimate["stripline_ohm"](0.075, 0.03, 0.1, 4), 47.409, places=3)
        self.assertAlmostEqual(estimate["delay_ps"](30, 4), 200.138, places=3)

    def test_next_saturates_and_homogeneous_fext_cancels(self):
        ratios = estimate["crosstalk_ratios"]
        self.assertEqual(ratios(25, 100, 0.04, 0.04), (0.01, 0))
        self.assertEqual(ratios(100, 100, 0.04, 0.04), (0.02, 0))
        self.assertAlmostEqual(ratios(100, 100, 0.02, 0.04)[1], -0.01)

    def test_supply_budget_and_complex_shunt_measurement(self):
        self.assertEqual(estimate["target_mohm"](24, 3), 8)
        self.assertAlmostEqual(estimate["srf_mhz"](1, 100), 15.915, places=3)
        self.assertAlmostEqual(estimate["shunt_ohm"](0.2 + 0.4j), 12.5j)
        self.assertEqual(estimate["shunt_ohm"](0), 0)

    def test_reject_invalid_physical_inputs(self):
        for name, args in (
            ("microstrip_ohm", (2, 0.035, 0.1, 4)),
            ("stripline_ohm", (0.1, 0.035, 0, 4)),
            ("delay_ps", (3, float("nan"))),
            ("crosstalk_ratios", (1, 1, -0.5, 0.2)),
            ("target_mohm", (24, 0)),
            ("srf_mhz", (float("inf"), 1)),
            ("shunt_ohm", (1,)),
            ("shunt_ohm", (-40,)),  # dB supplied instead of linear S21
        ):
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                estimate[name](*args)


class LayoutSources(unittest.TestCase):
    def test_editions_bound_to_content(self):
        expected = hashlib.sha256(b"edition").hexdigest()
        with tempfile.TemporaryDirectory() as tmp, patch.object(sources, "BOOKS", {"sample": (1, expected)}):
            directory = Path(tmp)
            pdf = directory / "renamed.pdf"
            pdf.write_bytes(b"edition")
            self.assertEqual(sources.identify(directory), {"sample": pdf})
            pdf.write_bytes(b"changed edition")
            with self.assertRaises(ValueError):
                sources.identify(directory)

    def test_reject_truncated_extraction(self):
        with patch.object(sources.subprocess, "check_output", return_value="one\ftwo\f"), self.assertRaises(ValueError):
            sources.text_pages("scope", Path("unused.pdf"))

    def test_preserve_page_numbers_and_report_empty_ocr(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sources, "OUTPUT", Path(tmp)), \
                patch.object(sources, "text_pages", return_value=["", ""]):
            pool = Mock()
            pool.map.return_value = iter([("", 0), ("synthetic", 80)])
            pages = sources.index_book("pdn2", Path("unused.pdf"), pool)
            self.assertEqual([p["method"] for p in pages], ["review", "ocr"])
            self.assertEqual(pages[1], {"page": 2, "method": "ocr", "chars": 9, "confidence": 80})
            self.assertEqual((Path(tmp) / "pdn2/0002.txt").read_text(), "synthetic")
