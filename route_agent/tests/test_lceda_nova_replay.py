"""NOVA replay checks using synthetic records only."""

import tempfile
import unittest
from pathlib import Path

from scripts import check_lceda_nova_replay as replay


class NovaReplay(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name, "nova")
        self.copy = Path(temp.name, "replay")
        for root in self.source, self.copy:
            (root / "touchstone").mkdir(parents=True)

    def test_unpinned_manifest_or_inputs(self):
        release = self.source / replay.RELEASE
        release.mkdir(parents=True)
        (release / "SHA256SUMS").write_text("")
        with self.assertRaisesRegex(ValueError, "SHA256SUMS"):
            replay.verify_files(self.source, self.copy)
        for name in replay.BOARD, "audit/redteam_pi.json", "audit/redteam_si.json":
            path = self.copy / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed NOVA inputs"):
            replay.inputs(self.copy)

    def test_last_complex_element_and_local_digests(self):
        name = "PCIE_RX00"
        ref, new = (root / "touchstone" / f"{name}.s4p" for root in (self.source, self.copy))
        header = f"! AX16 Rev 0.6 {name}, ports {replay.PORTS}\n! test\n# Hz S RI R 42.5\n"
        body = "".join(f"{f:g} " + "0 0 0 0 0 0 0 0\n" * 4 for f in replay.FREQUENCIES)
        data = header + body
        ref.write_text(data)
        new.write_text(data[:-2] + "1e-9\n")
        result = replay.compare_s4p(ref, new)
        self.assertEqual(result, dict(element="S44", max_abs=1e-9, frequency_Hz=100e9))
        for root, s4p in ((self.source, ref), (self.copy, new)):
            (root / "summary.csv").write_text(f"pair,reference_ohm,s4p_sha256\n{name},85,{replay.digest(s4p)}\n")
        paths = self.source / "summary.csv", self.copy / "summary.csv"
        replay.compare_csv(*paths, 1, replay.SI_ATOL)
        new.write_text(data[:-2] + "1e-6\n")
        with self.assertRaisesRegex(ValueError, "S44"):
            replay.compare_s4p(ref, new)
        with self.assertRaisesRegex(ValueError, "stale S4P"):
            replay.compare_csv(*paths, 1, replay.SI_ATOL)
        for bad in (
            data.replace("1 2 connector", "2 1 connector"),
            data.replace("42.5", "50"),
            header + body.replace("1.25e+07", "1", 1),
            data[:-2] + "nan\n",
            data[:-3],
            data + body,
        ):
            new.write_text(bad)
            with self.subTest(tail=bad[-20:]), self.assertRaises(ValueError):
                replay.s4p(new)

    def test_csv_rejects_changed_load_identity_grid_shape_and_nonfinite(self):
        ref, new = self.source / "dc.csv", self.copy / "dc.csv"
        raw = "ball,load_A,drop_mV\nA,1,17\nB,1,18\n"
        ref.write_text(raw)
        new.write_text(raw.replace("18", "18.00001"))
        result = replay.compare_csv(ref, new, 2, replay.DC_ATOL_MV)
        self.assertAlmostEqual(result["columns"]["drop_mV"]["max_abs"], 1e-5)
        for change in ("B,1,inf", "B,1,18.1", "B,1.00001,18", "B,1", "A,1,18", "C,1,18", ""):
            new.write_text(raw.replace("B,1,18", change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                replay.compare_csv(ref, new, 2, replay.DC_ATOL_MV)
        ref.write_text("frequency_Hz,nominal_mOhm,stress_mOhm\n1e4,2,2.1\n")
        for bad in ("1e5,2,2.1", "1e4,2,2.100001", "1e4,2,nan"):
            new.write_text(f"frequency_Hz,nominal_mOhm,stress_mOhm\n{bad}\n")
            with self.subTest(change=bad), self.assertRaises(ValueError):
                replay.compare_csv(ref, new, 1, replay.PDN_ATOL_MOHM)

    def test_model_fields(self):
        ref = dict(board_sha256="board", valid=True, measurements=[1.0, 2.0])
        replay.compare_model(ref, dict(ref, measurements=[1.0 + 1e-9, 2.0]), {})
        for changes in (dict(board_sha256="other"), dict(valid=1), dict(measurements=[1.0]), dict(measurements=[1.0, float("nan")])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay.compare_model(ref, dict(ref, **changes), {})
        with self.assertRaises(ValueError):
            replay.compare_model(ref, {}, {})

    def test_expected_negative_control(self):
        row = dict(static_pass=False, static_ohm=94.5, tdr_pass=True)
        pairs = {f"QSFP{i}": row for i in range(16)}
        model = {"dielectric_sensitivity": {"95": {"by_pair": pairs}}}
        self.assertEqual(replay.thin_stack(model)["static_failures"], 16)
        for changes in (dict(static_ohm=95), dict(static_pass=True), dict(tdr_pass=False)):
            pairs["QSFP1"] = dict(row, **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replay.thin_stack(model)
        del pairs["QSFP1"]
        with self.assertRaises(ValueError):
            replay.thin_stack(model)
