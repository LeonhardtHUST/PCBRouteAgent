"""External PCBWorld checkout and engine identity, without loading a native router."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from route_agent.engines.kicad import paths


class KiCadPathsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"PCBWORLD_ROOT": str(self.root)}, clear=True))
        self.enterContext(patch.object(sys, "path", sys.path.copy()))
        self.lib = self.root / "external" / "pcbnew" / "python" / "rl"
        self.lib.mkdir(parents=True)
        os.environ["PCBWORLD_KICAD_RL_BUILD_DIR"] = str(self.root / "external")
        self.engine = SimpleNamespace(router_lib_dir=lambda: str(self.lib), router_client=SimpleNamespace(ipc_enabled=lambda: True),
                                      ensure_router_provenance=Mock(), engine_home=lambda: str(self.root / "engine"))
        self.packages = {n: SimpleNamespace(__file__=str(self.root / n / "__init__.py")) for n in ("pcb_world", "eval")}
        self.packages["pcb_world"].engine = self.engine
        self.enterContext(patch.dict(sys.modules, {**self.packages, "pcb_world.engine": self.engine}))

    def test_connect_module_and_explicit_external_checkout(self):
        with patch.object(paths, "PACKAGE_ROOT", self.root / "agent"):
            module = self.root / "lceda-connect/modules/pcbworld"
            (module / "pcb_world").mkdir(parents=True)
            self.assertEqual(paths.pcbworld_root(), self.root)
            del os.environ["PCBWORLD_ROOT"]
            self.assertEqual(paths.pcbworld_root(), module)
            os.environ["LCEDA_CONNECT_ROOT"] = str(self.root / "other")
            self.assertEqual(paths.pcbworld_root(), paths.PACKAGE_ROOT)
            vendor = paths.PACKAGE_ROOT / "third_party/PCBWorld"
            (vendor / "pcb_world").mkdir(parents=True)
            self.assertEqual(paths.pcbworld_root(), vendor)
            alternate = self.root / "other/modules/pcbworld"
            (alternate / "pcb_world").mkdir(parents=True)
            self.assertEqual(paths.pcbworld_root(), alternate)

    def test_external_build_and_module_override(self):
        (self.lib / "ENGINE_VERSION").write_text("external")
        (self.lib / ("kicad_rl_router" + paths.EXTENSION_SUFFIXES[0])).touch()
        with self.assertRaisesRegex(RuntimeError, "Missing ENGINE_CPP_HASH"):
            paths.require_pcbworld()
        (self.lib / "ENGINE_CPP_HASH").write_text("stamp")
        status = paths.require_pcbworld()
        self.engine.ensure_router_provenance.assert_called_once_with()
        self.assertTrue(status["engine_built"])
        self.assertEqual(status["engine_version"], "external")
        self.assertIn(str(self.lib), sys.path)
        os.environ["PCBWORLD_KICAD_RL_MODULE_DIR"] = str(self.root / "other")
        self.assertFalse(paths.installation_status()["engine_built"])
        self.assertEqual(paths.engine_version(), "unknown")
        with self.assertRaisesRegex(RuntimeError, "PCBWorld selected"):
            paths.require_pcbworld()

    def test_shadowed_import_is_reported_and_rejected(self):
        wrong = str(self.root / "another" / "eval" / "__init__.py")
        self.packages["eval"].__file__ = wrong
        self.assertEqual(paths.installation_status()["package_origins"]["eval"], wrong)
        with self.assertRaisesRegex(RuntimeError, "Expected pcb_world"):
            paths.require_pcbworld()
        self.engine.ensure_router_provenance.assert_not_called()

    def test_missing_build_and_disabled_guard(self):
        with self.assertRaisesRegex(RuntimeError, "Missing kicad_rl_router"):
            paths.require_pcbworld()
        os.environ["PCBWORLD_ENGINE_ALLOW_MISMATCH"] = "1"
        with self.assertRaisesRegex(RuntimeError, "ALLOW_MISMATCH"):
            paths.require_pcbworld()

    def test_reject_in_process_and_legacy_servers(self):
        self.engine.router_client.ipc_enabled = lambda: False
        with self.assertRaisesRegex(RuntimeError, "requires engine IPC"):
            paths.require_pcbworld()
        with self.assertRaisesRegex(RuntimeError, "Missing stamped"):
            paths.require_runtime_identity(SimpleNamespace())

    def test_live_handshake_requires_arc_detection_and_provenance(self):
        identity = {"cpp_hash": "source", "sha256": "module", "path": "router"}
        engine = SimpleNamespace(_r=SimpleNamespace(_conn=SimpleNamespace(module_identity=identity)))
        with self.assertRaisesRegex(RuntimeError, "arc detection"):
            paths.require_runtime_identity(engine)
        engine._r.has_track_arcs = True
        check = Mock()
        with patch.dict(sys.modules, {"pcb_world.engine.provenance": SimpleNamespace(check_runtime_module=check)}):
            self.assertEqual(paths.require_runtime_identity(engine), identity)
            check.assert_called_once_with(str(self.lib), identity)
            self.assertEqual(paths.require_runtime_identity(SimpleNamespace(ipc_module_identity=lambda: identity)), identity)
            engine.ipc_module_identity = lambda: None
            with self.assertRaisesRegex(RuntimeError, "Missing stamped"):
                paths.require_runtime_identity(engine)
            engine.ipc_module_identity = lambda: identity
            check.side_effect = ValueError("module mismatch")
            with self.assertRaisesRegex(RuntimeError, "module mismatch"):
                paths.require_runtime_identity(engine)
