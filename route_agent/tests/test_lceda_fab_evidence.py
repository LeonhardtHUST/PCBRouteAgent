"""Fabrication references are bytes-bound advice, never production or geometry authorization."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from route_agent.integrations.lceda.cli import main


def encode(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode() + b"\n"


def sha(value):
    return hashlib.sha256(value).hexdigest()


class FabEvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.query_path = self.root / "query.json"
        self.receipt_path = self.root / "receipt.json"
        self.fixture()

    def fixture(self, provider="jlc-cn-2026-12-30", profile="FR4", attribute="trace_width_and_trace_space_min", row="JLC-CN-007", selection=None):
        # Synthetic consumer-contract samples, not transcriptions of vendor rules or observations.
        self.q = dict(schema="FabProfileQuery@1", providerId=provider, profileId=profile,
                      attribute=attribute, orderSelection={"layers": 2, "finished_copper_oz": 1} if selection is None else selection)
        self.catalog = sha(provider.encode())
        self.r = dict(schema="FabProfileResolution@1", providerId=provider, profileId=profile, catalogSha256=self.catalog,
                      orderSelection=self.q["orderSelection"], inputSha256=sha(encode(self.q)), applicableRecords=[row],
                      status="MATCHED_PUBLIC", reasons=[], productionDecision="HOLD")
        self.write()

    def write(self):
        self.query_path.write_bytes(encode(self.q))
        self.receipt_path.write_bytes(encode(self.r))
        self.pins = dict(provider=self.q["providerId"], profile=self.q["profileId"],
                         query=sha(self.query_path.read_bytes()), receipt=sha(self.receipt_path.read_bytes()), catalog=self.catalog)

    def run_cli(self, detail=False, **override):
        options = self.pins | override
        args = ["fab-evidence", "--query", str(self.query_path), "--receipt", str(self.receipt_path)]
        for k, v in options.items():
            args.extend(["--" + (k if k in ("provider", "profile") else f"expect-{k}-sha256"), v])
        if detail:
            args.append("--detail")
        with redirect_stdout(io.StringIO()) as out:
            code = main(args)
        result = json.loads(out.getvalue())
        self.assertEqual(result["productionDecision"], "HOLD")
        self.assertEqual(code, int(result["status"] == "HOLD"))
        return result

    def hold(self, **kwargs):
        self.assertEqual(self.run_cli(**kwargs)["status"], "HOLD")

    def test_two_providers_and_unregistered_customer_profile(self):
        for provider, profile, attr, row, selection in (
            ("jlc-cn-2026-12-30", "FR4", "trace_width_and_trace_space_min", "JLC-CN-007", {"layers": 2, "finished_copper_oz": 1}),
            ("euro-demo", "rigid-drill-demo", "end_to_tool_allowance", "EC-PTH", {"hole": "PTH", "basis": "finished", "viaReduction": "none"}),
            ("fab-C", "qa.2", "custom_option", "REC-13", {"选项": 1}),  # Unsupported key alphabet: HOLD, no guessing
            ("fab-C", "qa.2", "custom_option", "REC-13", {"finish": "夹芯型热电分离"}),
        ):
            with self.subTest(provider=provider, selection=selection):
                self.fixture(provider, profile, attr, row, selection)
                if not all(k.isascii() for k in selection):
                    self.hold()
                    continue
                res = self.run_cli()
                self.assertEqual((res["status"], res["recordId"]), ("PUBLIC_REFERENCE_ONLY", row))
                self.assertNotIn("applicableRecords", res)
                details = self.run_cli(detail=True)
                self.assertEqual((details["orderEvidence"], details["nativeDrc"], details["camReview"], details["boardGeometry"]),
                                 ("NOT_VERIFIED", "NOT_RUN", "NOT_RUN", "NOT_CHECKED"))
                self.assertNotIn("orderSelection", details)  # Never inject free-form selector values into agent prompts.

    def test_legacy_pins_cannot_select_a_dated_snapshot(self):
        self.fixture(provider="jlc-cn")
        self.assertEqual(self.run_cli()["recordId"], "JLC-CN-007")
        self.hold(provider="jlc-cn-2026-12-30")

    def test_wrong_identity_and_stale_query_receipt_or_catalog(self):
        for key, v in (("catalog", "a"*64), ("receipt", "f"*64), ("query", "0"*64), ("catalog", "bad"),
                       ("provider", "other"), ("profile", "HDI")):
            with self.subTest(key=key):
                self.hold(**{key: v})
        for target in (self.query_path, self.receipt_path):
            original = target.read_bytes()
            target.write_bytes(original + b"\n")
            self.hold()
            target.write_bytes(original)
        for field, change in (("providerId", "other"), ("profileId", "HDI"), ("catalogSha256", "b"*64), ("inputSha256", "c"*64)):
            old = self.r[field]
            self.r[field] = change
            self.write()
            self.hold()
            self.r[field] = old

    def test_hold_ambiguity_conflict_and_unknown(self):
        for rs, reasons, status in (([], [], "MATCHED_PUBLIC"), (["AA", "BB"], [], "MATCHED_PUBLIC"),
                                    (["AA", "BB"], ["conflict"], "HOLD"), ([], ["missing-basis"], "HOLD"),
                                    (["AA"], [], "PASS"), (["AA"], [], "HOLD"), (["AA"], ["conflict"], "MATCHED_PUBLIC"),
                                    (["AA","AA"], [], "MATCHED_PUBLIC"), (["Z","A"], [], "MATCHED_PUBLIC")):
            with self.subTest(rs=rs, status=status, reasons=reasons):
                self.r.update(applicableRecords=rs, reasons=reasons, status=status)
                self.write()
                self.hold()

    def test_no_moving_selector_or_manufacturing_promotion(self):
        for selected in ({"layers": True, "finished_copper_oz": 1}, {"layers": 2, "finished_copper_oz": True},
                         {"layers": 2}, {"layers": "2", "finished_copper_oz": 1}, {"layers": 2, "finished_copper_oz": 1, "extra": 1}):
            self.r["orderSelection"] = selected
            self.write()
            self.hold()
        self.fixture()
        for field, change in (("productionDecision","RELEASE"), ("nativeDrc","PASS"), ("fakeRules",{"min_mm": 0.01}),
                              ("status","MATCHED_ORDER"), ("schema","FabProfileResolution@2")):
            self.fixture()
            self.r[field] = change
            self.write()
            self.hold()

    def test_indistinguishable_floats_do_not_validate_as_same_selection(self):
        qraw = encode(self.q).replace(b'"layers": 2', b'"layers": 2.00000000000000001')
        rraw = encode(self.r | {"inputSha256":sha(qraw)}).replace(b'"layers": 2', b'"layers": 2.00000000000000002')
        self.query_path.write_bytes(qraw)
        self.receipt_path.write_bytes(rraw)
        self.hold(query=sha(qraw), receipt=sha(rraw))

    def test_missing_files_nonstrict_json_and_wrong_schemas(self):
        for target in (self.query_path, self.receipt_path):
            self.write()
            target.unlink()
            self.hold()
        for b in [b'{"schema":1,"schema":2}', b'{"N":NaN}', encode([]), b'\x00', b'['*2000+b']'*2000, b' '*131073]:
            self.receipt_path.write_bytes(b)
            self.hold(receipt=sha(b))
        self.r.pop("applicableRecords")
        self.write()
        self.hold()

    def test_repeatable_read_only(self):
        before = {p.name:p.read_bytes() for p in self.root.iterdir()}
        self.assertEqual(self.run_cli(detail=True), self.run_cli(detail=True))
        self.assertEqual(before, {p.name:p.read_bytes() for p in self.root.iterdir()})
