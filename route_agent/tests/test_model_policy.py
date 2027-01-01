"""Offline checks for the fork's provider boundaries; never need a service key."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from route_agent.cli import pipeline
from route_agent.env import parse_env
from route_agent.providers import LLMDetailed, OpenAIGlobalProvider, check_model_route, make_global_provider

ROOT = Path(__file__).resolve().parents[2]


class TestModelPolicy(unittest.TestCase):
    def test_cli_defaults_and_rejection_before_loading_snapshot_or_keys(self):
        commands = (["global", "missing"], ["execute", "missing", "missing", "--out", "out"],
                    ["bench", "missing", "--out", "out"], ["benchset", "--list", "missing", "--out", "out"])
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertEqual(pipeline.build_parser().parse_args(cmd).provider, "none")
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as rejected:
                    pipeline.main(cmd + ["--provider", "anthropic"])
                self.assertEqual(rejected.exception.code, 2)
                with patch.dict(os.environ, {"ROUTEAGENT_ENV": os.devnull}, clear=True), redirect_stderr(io.StringIO()):
                    self.assertEqual(pipeline.main(cmd + ["--provider", "openai", "--model", "anthropic/claude"]), 2)
        with self.assertRaisesRegex(ValueError, "unknown provider"):
            make_global_provider("anthropic")

    def test_global_detailed_and_env_model_names(self):
        with patch.dict(os.environ, {}, clear=True):
            for model in ("claude-3", "Anthropic/Claude-Opus", "bedrock/us.anthropic.claude-3-haiku", "CLAUDE3"):
                for provider in (lambda: OpenAIGlobalProvider(model), lambda: LLMDetailed(None, None, model=model)):
                    with self.subTest(model=model), self.assertRaisesRegex(ValueError, "unsupported model"):
                        provider()
            with patch.dict(os.environ, {"ROUTEAGENT_OPENAI_MODEL": "anthropic/claude"}):
                with self.assertRaises(ValueError):
                    make_global_provider("openai")
            check_model_route("local-qwen", "http://localhost:8080/v1")

    def test_actual_client_and_global_endpoint_checked_before_requests(self):
        fake = Mock(base_url="https://API.Anthropic.COM.:443/v1")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "unsupported endpoint"):
                OpenAIGlobalProvider(base_url="https://api.anthropic.com/v1")
            with self.assertRaisesRegex(ValueError, "unsupported endpoint"):
                OpenAIGlobalProvider(client=fake).plan({"system": "test", "user": "test", "images": []})
            with self.assertRaisesRegex(ValueError, "unsupported endpoint"):
                LLMDetailed(None, None, client=fake)._client()
        fake.chat.completions.create.assert_not_called()

    def test_status_probe_only_uses_the_checked_openai_client(self):
        fake = Mock(base_url="https://approved.example/v1")
        constructor = Mock(return_value=fake)
        excluded_sdk = Mock()
        modules = {"openai": SimpleNamespace(OpenAI=constructor), "anthropic": excluded_sdk}
        args = SimpleNamespace(engine="sim", probe=True)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"ANTHROPIC_API_KEY": "dummy"}, clear=True):
            with redirect_stdout(io.StringIO()) as status:
                self.assertEqual(pipeline.cmd_status(args), 0)
            report = json.loads(status.getvalue())
            self.assertEqual(report["openai_key_valid"], "missing")
            self.assertFalse(any("anthropic" in key for key in report))
            constructor.assert_not_called()
            with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy", "OPENAI_BASE_URL": "https://api.anthropic.com/v1"}):
                self.assertIn("error:", pipeline._probe_openai())
                constructor.assert_not_called()
            with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}):
                self.assertEqual(pipeline._probe_openai(), "ok")
            fake.models.list.assert_called_once_with()
            self.assertEqual(excluded_sdk.mock_calls, [])

    def test_no_sdk_in_install_metadata_or_stale_secrets_in_loaded_env(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        all_deps = project["dependencies"] + sum(project["optional-dependencies"].values(), [])
        self.assertFalse(any("anthropic" in dep.lower() for dep in all_deps))
        self.assertEqual(parse_env("ANTHROPIC_API_KEY=former\nROUTEAGENT_ANTHROPIC_MODEL=old\nOTHER=ok"), {"OTHER": "ok"})

    def test_usage_tally_does_not_treat_an_unpriced_model_as_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "split" / "bench_report.json"
            report.parent.mkdir()
            report.write_text(json.dumps({"execution": {"global_usage": [
                {"model": "gpt-4o", "prompt_tokens": 1_000_000, "completion_tokens": 2_000_000}
            ]}}))
            proc = subprocess.run([sys.executable, str(ROOT / "scripts/api_spend.py"), tmp], cwd=ROOT,
                                  text=True, capture_output=True, check=True)
            self.assertIn("1.00M", proc.stdout)
            self.assertIn("2.000M", proc.stdout)
            self.assertIn("total unknown", proc.stdout)
            self.assertNotIn("$0.00", proc.stdout)

    @unittest.skipUnless(shutil.which("bash"), "shell benchmark needs bash")
    def test_benchmark_preview_defaults_to_no_model_and_does_not_probe(self):
        script = str(ROOT / "scripts/run_pcbworld.sh")
        for args, expected in [((), "--provider none"), (("-m", "gpt-4o"), "--provider openai --model gpt-4o")]:
            with self.subTest(args=args):
                proc = subprocess.run(["bash", script, "-n", "-s", "d3b", *args], cwd=ROOT,
                                      env={**os.environ, "PYTHON": "/intentionally/missing"},
                                      text=True, capture_output=True, check=True)
                self.assertIn(expected, proc.stdout)
        proc = subprocess.run(["bash", script, "-n", "-m", "claude-opus"], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("benchset --engine", proc.stdout)
