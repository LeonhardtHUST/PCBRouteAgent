"""Host review must fail closed and never request a new editor action."""
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from route_agent.integrations.lceda.host import main, summarize


class HostReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "example.eprj3"
        self.source.write_bytes(b"index")
        self.run = self.root / "project-example"
        (self.run / "project").mkdir(parents=True)
        self.board = "board.epcb2"
        (self.root / self.board).write_bytes(b"before")
        (self.run / "project" / self.board).write_bytes(b"after")
        self.write("request", dict(run=self.run.name, engine="pcbrouteagent", pcb="id",
                                   files={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in (self.source, self.root / self.board)},
                                   nets=["A"], board=self.board, index=self.source.name))
        self.write("disk", {self.board: hashlib.sha256(b"after").hexdigest()})
        for renderer, name in enumerate(("base", "reopened")):
            self.write(name + "-intent", dict(session=name, renderer=renderer, binding=dict(pcb="id")))
        for name in ("base", "after", "reopened"):
            nets = ["A", "B"] if name == "base" else ["B"]
            self.write(name, dict(rats=dict(hasMore=False, items=[dict(net=n) for n in nets], total=len(nets)),
                                  drc=[{"list": [{"errorType": "Connection Error"} for _ in nets]}]))
        self.recovery = dict(ok=True, reason="verified", run=self.run.name, retry=False, summary=dict(
            reopened=True, explicitSave=False, ratlinesBefore=2, ratlinesAfter=1, drcBefore=2,
            drcAfter=1, linesAdded=1, viasAdded=0))

    def write(self, name, obj):
        (self.run / (name + ".json")).write_text(json.dumps(obj))

    def test_only_recover_and_report_existing_errors(self):
        proc = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.recovery).encode())
        with patch("subprocess.run", return_value=proc) as launch, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--run", str(self.run), "--source", str(self.source), "--controller", "controller.py",
                                   "--python", "python3.13", "--collector", "collector"]), 0)
        args = launch.call_args.args[0]
        self.assertEqual(args[-2:], ["--recover", self.run])
        self.assertNotIn("--confirm", args)
        result = json.loads(out.getvalue())
        self.assertEqual(result["save"], "editor-persisted")
        self.assertEqual(result["reopened"]["drc"], {"Connection Error": 1})
        self.assertEqual(result["reopened"]["targetRatlines"], 0)
        self.recovery["summary"]["explicitSave"] = True
        self.assertEqual(summarize(self.run, self.source, self.recovery)["save"], "explicit")

    def test_unknown_and_unrelated_runs(self):
        for change in (dict(run="other"), dict(retry=True), dict(ok=False), dict(reason="saved-unverified")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery | change)

    def test_independent_reopen_and_drc(self):
        for key, value in (("session", "base"), ("renderer", 0), ("binding", {"pcb": "other"})):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "reopen"):
                self.write("reopened-intent", dict(session="fresh", renderer=1, binding=dict(pcb="id")) | {key: value})
                summarize(self.run, self.source, self.recovery)

    def test_missing_ratlines_or_changed_drc(self):
        data = json.loads((self.run / "reopened.json").read_bytes())
        for changed in (dict(rats=data["rats"] | {"hasMore": True}), dict(drc=[]), dict(rats=data["rats"] | {"items": [{"net": "A"}]})):
            self.write("reopened", data | changed)
            with self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery)

    def test_source_or_saved_file_drift(self):
        for path in (self.source, self.run / "project" / self.board):
            before = path.read_bytes()
            path.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery)
            path.write_bytes(before)
