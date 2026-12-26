"""Exercise the generated three-via entry with a local controller stub and no IPC."""
import hashlib
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from route_agent.integrations.lceda import chain_entry

CHAIN = ["TopInner1", "Inner1Inner2", "TopInner2"]


class ChainEntryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.job = self.root / "job"
        self.job.mkdir()
        (self.job / "source.epcb2").write_bytes(b"board")
        (self.job / "snapshot.json").write_text("{}")
        request = dict(schemaVersion=1, runId="chain", boardUuid="pcb", nets=["LED_X"],
                       sourcePath="source.epcb2", sourceDigest=hashlib.sha256(b"board").hexdigest(),
                       snapshotPath="snapshot.json")
        (self.job / "request.json").write_text(json.dumps(request))
        spans = [[1, 15], [15, 16], [1, 16]]
        plan = dict(lines=[dict(layer=layer, x1=i, y1=0, x2=i+1, y2=0) for i, layer in enumerate((1, 15, 16))],
                    vias=[dict(blindRule=name, layers=span, x=i+1, y=0)
                          for i, (name, span) in enumerate(zip(CHAIN, spans, strict=True))])
        self.reply = dict(plan=plan, config=dict(viaLayer=15), evidence=dict(build="abc"))
        self.engine = dict(sha256="binary", cpp_hash="abc")
        self.identity = Mock(return_value=self.engine)
        self.workboards = Mock()
        self.publish = Mock()
        modules = {
            "agent_solver": SimpleNamespace(engine_identity=self.identity),
            "agent_entry": SimpleNamespace(solve=self.solve, publish=self.publish, encode=json.dumps),
            "agent_evidence": SimpleNamespace(workboards=self.workboards),
            "pcb_world.lceda.agent": SimpleNamespace(prepare_board=Mock(), extract_delta=Mock()),
        }
        self.enterContext(patch.dict(sys.modules, modules))
        self.enterContext(patch.object(chain_entry, "require_pcbworld"))
        self.route = self.enterContext(patch.object(chain_entry, "run_workboard"))
        # Simulate -I locally, keeping changes to the controller import path private.
        self.enterContext(patch.object(chain_entry, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=1), path=[])))
        self.controller = self.root / "controller"
        self.controller.mkdir()
        for name in ("project_route.py", "agent_solver.py", "agent_entry.py", "agent_evidence.py"):
            (self.controller / name).touch()
        self.entry = self.root / "entry.py"
        chain_entry.main(["--controller", str(self.controller / "project_route.py"), "--via-chain", *CHAIN,
                          "--out", str(self.entry)])

    def solve(self, request, load, prepare, route, extract):
        route("board", "rules", "LED_X", self.job / "routing", prepared={}, via_layer=self.reply["config"]["viaLayer"])
        delta = dict(report=dict(copperLayers=[1, 15, 16, 2]), plan=self.reply["plan"])
        (self.job / "delta.json").write_text(json.dumps(delta))
        return self.reply

    def launch(self):
        args = ["entry.py", "--request", "request.json", "--result", "result.json"]
        with chdir(self.job), patch.object(sys, "argv", args):
            runpy.run_path(str(self.entry))

    def test_routes_chain_and_replays_workboards_before_publish(self):
        self.launch()
        self.route.assert_called_once_with("board", "rules", "LED_X", self.job / "routing", prepared={}, via_chain=CHAIN)
        self.workboards.assert_called_once_with(self.job, self.reply, self.reply["plan"], self.reply["evidence"],
                                                self.engine, None, [], [])
        self.publish.assert_called_once_with(Path("result.json"), json.dumps(self.reply))

    def test_engine_drift_before_or_during_solve_blocks_publication(self):
        changed = dict(self.engine, sha256="replacement")
        self.identity.side_effect = [changed, self.engine, changed]
        with self.assertRaisesRegex(ValueError, "engine"):
            self.launch()
        self.route.assert_not_called()
        with self.assertRaisesRegex(ValueError, "engine"):
            self.launch()
        self.route.assert_called_once()
        self.workboards.assert_not_called()
        self.publish.assert_not_called()

    def test_exit_inner_layer_cannot_be_selected_as_entry(self):
        self.reply["config"]["viaLayer"] = 16
        with self.assertRaisesRegex(ValueError, "entry layer"):
            self.launch()
        self.publish.assert_not_called()

    def test_manual_layer_request_rejected_before_routing(self):
        request = self.job / "request.json"
        request.write_text(json.dumps({**json.loads(request.read_bytes()), "manualLayer": 15}))
        with self.assertRaisesRegex(ValueError, "automatic"):
            self.launch()
        self.route.assert_not_called()
        self.publish.assert_not_called()

    def test_workboard_rejection_blocks_publication(self):
        self.workboards.side_effect = ValueError("engine evidence mismatch")
        with self.assertRaisesRegex(ValueError, "engine evidence mismatch"):
            self.launch()
        self.publish.assert_not_called()

    def test_changed_controller_rejected_before_routing(self):
        (self.controller / "agent_evidence.py").write_text("# changed")
        with self.assertRaisesRegex(ValueError, "controller"):
            self.launch()
        self.route.assert_not_called()
        self.publish.assert_not_called()

    def test_generated_script_cannot_change_the_pinned_controller(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            chain_entry.main(["--controller", str(self.controller / "project_route.py"), "--via-chain", *CHAIN,
                              "--out", str(self.controller / "entry.py")])
