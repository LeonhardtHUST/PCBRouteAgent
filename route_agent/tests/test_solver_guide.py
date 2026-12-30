import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from route_agent.cli.pipeline import main
from route_agent.solver_guide import guide


class GuideTests(unittest.TestCase):
    def test_three_profiles_and_pin(self):
        for scope, result in [("single-planar", "gpuroute"), ("guided-hop", "kicad")]:
            row = guide(scope)
            self.assertEqual((row["engine"], row["result"], row["installed"], row["hostWrite"]), (result, "advisory", "untested", False))
        self.assertEqual(guide("single-planar", "kicad")["engine"], "kicad")
        self.assertEqual(guide("single-planar", "orthoroute")["result"], "HOLD")

    def test_holds_and_bad_input(self):
        for scope in ("list", "guided-hop", "single-planar", "blank-regular-orp", "unclassified"):
            for engine in ("kicad", "auto", "orthoroute", "gpuroute"):
                answer = guide(scope, engine, "unknown-write", detail=True)
                self.assertEqual(answer["result"], "HOLD"); self.assertNotIn("next", answer)
        for unknown in ("unclassified", "blank-regular-orp", "layer-count-only", "ordinary-board"):
            for engine in ("auto", "orthoroute"):
                self.assertEqual(guide(unknown, engine)["result"], "HOLD")
        self.assertEqual(guide("backplane-benchmark")["result"], "HOLD")
        r = guide("backplane-benchmark", "orthoroute")
        self.assertEqual((r["result"], r["production"]), ("EVALUATION_ONLY", "HOLD"))
        self.assertEqual(guide("backplane-benchmark", "orthoroute", "unknown-write")["result"], "HOLD")
        detail = guide("list", "orthoroute", detail=True)
        self.assertIn("17 new native DRC", detail["evidence"])
        self.assertIn("523 errors", detail["measurements"])
        self.assertIn("timed out", detail["measurements"])
        self.assertEqual(detail["evidenceRef"], "PCBRouteAgent/docs/orthoroute-cpu-evidence-2026-12-31.md")
        self.assertNotIn("measurements", guide("backplane-benchmark", "orthoroute"))
        for values in [("invented",), ("list", "../bin"), ("list", "auto", "confirmed"), ("list", "auto", "clean", 1)]:
            with self.assertRaises(ValueError):
                guide(*values)

    def test_progressive_disclosure(self):
        raw = lambda *a: json.dumps(guide(*a), separators=(",", ":")).encode()
        compact = raw("single-planar")
        self.assertLess(len(compact), 256); self.assertLess(len(compact)*2, len(raw("single-planar", "auto", "unbound", True)))
        self.assertNotIn(b"OrthoRoute", compact)
        self.assertIn("requires", guide("list", "orthoroute", detail=True))

    def test_prompt_constraint_only_on_opt_in_engine(self):
        from types import SimpleNamespace

        from route_agent.prompts.bundle import _bound_engine
        for value in ["kicad", None, "untrusted-board-string", ["gpuroute"]]:
            self.assertEqual(_bound_engine("system", SimpleNamespace(board=SimpleNamespace(extra={"engine": value}))), "system")
        for value in ["orthoroute", "gpuroute"]:
            text = _bound_engine("system", SimpleNamespace(board=SimpleNamespace(extra={"engine": value})))
            self.assertIn(value, text.lower()); self.assertIn("switch", text)
            self.assertLess(len(text) - len("system"), 170)

    def test_real_cli_no_credentials_no_engine_load(self):
        with (patch("route_agent.env.load_env_file", side_effect=AssertionError),
              patch("route_agent.cli.pipeline.available_engines", side_effect=AssertionError),
              patch("route_agent.cli.pipeline.get_engine", side_effect=AssertionError)):
            for args, code in [(["--guide"], 0), (["--scope", "guided-hop"], 0),
                               (["--scope", "guided-hop", "--engine", "gpuroute"], 1), (["--engine", "native"], 2)]:
                with redirect_stdout(io.StringIO()) as o, redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["engines", *args]), code)
                if code != 2:
                    self.assertIs(json.loads(o.getvalue())["hostWrite"], False)
            with self.assertRaises(AssertionError):
                main(["engines"])  # legacy path remains separate
