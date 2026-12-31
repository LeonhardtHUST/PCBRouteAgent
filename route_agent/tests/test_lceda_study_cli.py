"""Exercise the offline study CLI with a protocol double in place of Node."""
import io
import json
import os
import shutil
import subprocess
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from route_agent.integrations.lceda.cli import main
from route_agent.integrations.lceda.evidence_gate import fingerprint
from route_agent.tests.test_lceda_study_contract import FIXTURES, Port


class StudyCliTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.connect = self.root / "Connect package"
        self.entry = self.connect / "dist/cli.mjs"
        self.entry.parent.mkdir(parents=True)
        self.entry.touch()
        contracts = self.connect / "integrations/pcbphysics/contracts"
        contracts.mkdir(parents=True)
        for name in ("request-v1.json", "observation-v1.json", "artifacts-v1.json"):
            shutil.copyfile(FIXTURES / name, contracts / name)
        self.enterContext(patch.dict(os.environ, LCEDA_CONNECT_ROOT=str(self.connect), LCEDA_PHYSICS_CONFIG="",
                                     NODE_OPTIONS="ignored"))
        self.node = str(self.root / "node")
        self.enterContext(patch("shutil.which", return_value=self.node))
        self.dispatch = self.enterContext(patch("subprocess.run", side_effect=self.controller))
        self.port = Port()
        fixture = json.loads((FIXTURES / "mixed.json").read_bytes())
        self.si = fixture["si"]
        self.si.pop("exchange")
        self.heat = self.si | fixture["heatOverrides"]
        self.request = self.root / "request.json"
        self.request.write_text(json.dumps(self.si))
        self.out = self.root / "new decision"

    def controller(self, cmd, *, env, timeout, stdout, stdin, stderr):
        action = cmd[3]
        if action == "prepare":
            request = json.loads(Path(cmd[5]).read_bytes())
            original = request["ir"] == self.si["ir"]
            self.port.values["maxTemperature"] = (300 if original else 310, .1)
            args = {"request": request}
        else:
            args = {"jobId": cmd[5]}
            if action == "run":
                args["revision"] = cmd[7]
        reply = self.port("physics_" + action, args)
        stdout.write(json.dumps(reply).encode())
        return subprocess.CompletedProcess(cmd, 1 if reply.get("status") == "blocked" else 0)

    def cli(self, *flags, exit_code=0):
        with redirect_stdout(io.StringIO()) as stream:
            code = main(["study", str(self.request), "--out", str(self.out), *flags])
        self.assertEqual(code, exit_code, stream.getvalue())
        return json.loads(stream.getvalue())

    def test_real_argument_boundary_and_private_record(self):
        result = self.cli("--require-domain", "si")
        self.assertEqual(result["decision"], "PASS")
        self.assertEqual(result["winner"], "baseline")
        path = self.out / "decision.json"
        self.assertEqual(result["record"], str(path))
        record = json.loads(path.read_bytes())
        self.assertEqual(record.pop("decisionDigest"), result["decisionDigest"])
        self.assertEqual(fingerprint(record), result["decisionDigest"])
        self.assertIsNone(record["hostAcceptance"])
        self.assertIsNone(record["productAcceptance"])
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        branch = record["candidates"]["baseline"]["studies"]["study"]
        frozen = self.out / (branch["specDigest"] + ".json")
        self.assertEqual(json.loads(frozen.read_bytes()), branch["request"])
        observation = branch["observation"]
        commands = [
            ["prepare", "--request", str(frozen)],
            ["run", "--job", observation["jobId"], "--revision", observation["revision"]],
            ["result", "--job", observation["jobId"]],
        ]
        for call, flags in zip(self.dispatch.call_args_list, commands, strict=True):
            self.assertEqual(call.args[0], [self.node, str(self.entry), "physics", *flags, "--root", str(self.out / "jobs"), "--json"])
            self.assertNotIn("NODE_OPTIONS", call.kwargs["env"])
            self.assertLessEqual(call.kwargs["timeout"], 180)
        previous = path.read_bytes()
        self.assertEqual(self.cli(exit_code=1)["status"], "rejected")
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertEqual(previous, path.read_bytes())

    def test_multiple_studies_and_candidates_keep_partial_failures(self):
        self.request.write_text(json.dumps(dict(schemaVersion=1, studies={"signal": self.si, "heat": self.heat})))
        ir = deepcopy(self.si["ir"])
        ir["tracks"][0]["widthNm"] //= 2
        candidates = self.root / "boards.json"
        candidates.write_text(json.dumps({"baseline": {"ir": self.si["ir"]}, "narrow": {"ir": ir}}))
        result = self.cli("--candidates", str(candidates), "--mutable-track", "strip", "--max-calls", "4",
                          "--require-domain", "si", "--require-domain", "thermal")
        self.assertEqual(result["winner"], "baseline")
        data = json.loads(Path(result["record"]).read_bytes())
        self.assertEqual(data["budget"]["spent_calls"], 4)
        narrow = data["candidates"]["narrow"]
        self.assertEqual(narrow["decision"], "FAIL")
        self.assertEqual(narrow["studies"]["signal"]["decision"], "PASS")
        self.assertEqual(narrow["excluded"], {"heat": "replanRequired"})

    def test_unknown_run_and_invalid_json_are_never_retried(self):
        self.request.write_text(json.dumps(dict(schemaVersion=1, studies={"first": self.si, "same": self.si})))
        for i, bad in enumerate((None, "unknown", b'{"status":"unknown","status":"succeeded"}', b'{"value":1e999}')):
            self.out = self.root / str(i)

            def interrupted(cmd, **kwargs):
                if cmd[3] == "run":
                    if bad is None:
                        raise subprocess.TimeoutExpired(cmd, timeout=180)
                    if bad == "unknown":
                        reply = dict(status="unknown", jobId=cmd[5], revision=cmd[7], attemptId="f"*32)
                        kwargs["stdout"].write(json.dumps(reply).encode())
                        return subprocess.CompletedProcess(cmd, 1)
                    kwargs["stdout"].write(bad)
                    return subprocess.CompletedProcess(cmd, 0)
                return self.controller(cmd, **kwargs)

            self.dispatch.reset_mock()
            self.dispatch.side_effect = interrupted
            result = self.cli("--max-calls", "2")
            self.assertEqual(result["decision"], "HOLD")
            data = json.loads(Path(result["record"]).read_bytes())
            branches = data["candidates"]["baseline"]["studies"]
            self.assertIn("jobId", branches["first"])
            if bad == "unknown":
                self.assertEqual(branches["first"]["reason"], "unknown")
                self.assertEqual(branches["first"]["attemptId"], "f"*32)
            self.assertTrue(branches["same"]["cacheHit"])
            self.assertEqual(self.dispatch.call_count, 2)

    def test_reject_unsafe_or_oversized_input_before_dispatch(self):
        payloads = [
            '{"dup":{"x":1,"x":2}}', '{"value":NaN}', '{"value":1e999}', " " * (4 * 1024**2 + 1),
            json.dumps(dict(schemaVersion=True, studies={"a": self.si})),
            json.dumps(dict(schemaVersion=1, studies={"a": self.si}, command="no")),
            json.dumps(dict(schemaVersion=1, studies={str(i): self.si for i in range(65)})),
            json.dumps(self.si | {"command": "no"}),
            json.dumps(self.si | {"resourceBudget": self.si["resourceBudget"] | {"timeoutMs": 3600001}}),
        ]
        for i, payload in enumerate(payloads):
            self.out = self.root / str(i)
            self.request.write_text(payload)
            with self.subTest(case=i):
                self.assertEqual(self.cli(exit_code=1)["status"], "rejected")
        self.request.write_text(json.dumps(self.si))
        for count in ("0", "65"):
            self.assertIn("1–64", self.cli("--max-calls", count, exit_code=1)["reason"])
        self.out = self.root / "unbound"
        self.assertIn("coupon track", self.cli("--mutable-track", "unknown", exit_code=1)["reason"])
        self.out = self.root / "modified"
        candidates = self.root / "boards.json"
        candidates.write_text(json.dumps({"baseline": {"ir": self.si["ir"]},
                                          "other": {"ir": self.si["ir"], "conditions": {"currentA": 1}}}))
        self.assertIn("criteria", self.cli("--candidates", str(candidates), exit_code=1)["reason"])
        self.out = self.root / "expanded"
        self.request.write_text(json.dumps(self.si) + " " * (3 * 1024**2))
        candidates.write_text(json.dumps({str(i): {"ir": self.si["ir"]} for i in range(6)}))
        self.assertIn("16 MiB", self.cli("--candidates", str(candidates), exit_code=1)["reason"])
        self.dispatch.assert_not_called()

    def test_controller_comes_from_startup_environment_only(self):
        for key in ("LCEDA_CONNECT_ROOT", "LCEDA_PHYSICS_CONFIG"):
            with patch.dict(os.environ, {key: "relative"}):
                self.assertEqual(self.cli(exit_code=1)["status"], "rejected")
        self.request.write_text(json.dumps(dict(schemaVersion=1, studies={"a": self.si}, executable="no")))
        self.assertEqual(self.cli(exit_code=1)["status"], "rejected")
        self.dispatch.assert_not_called()
