"""Exercise the v1 exchange boundary without importing PCBWorld or starting a solver."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.integrations.lceda import planning
from route_agent.integrations.lceda.cli import main


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.request = self.root / "request.json"
        self.prepared = []
        self.run = self.root / "attempt"
        self.source = self.root / "board.epcb2"
        self.source.write_bytes(b"source")
        self.snapshot = self.root / "snapshot.json"
        self.snapshot.write_bytes(b"{}")
        self.job = dict(schemaVersion=1, boardUuid="pcb", runId="job", nets=["SDA"],
                        sourcePath=self.source.name, sourceDigest=digest(b"source"), snapshotPath=self.snapshot.name)
        self.request.write_text(json.dumps(self.job))
        self.engine = {"cpp_hash": "example"}
        self.delta = dict(
            plan=dict(unit="mil", lines=[dict(net="SDA", layer=1, width=6, x1=-250, y1=100, x2=250, y2=100)], vias=[]),
            report=dict(engine=self.engine, added=dict(lines=1, vias=0), sourceDigest=digest(b"source"), snapshotDigest=digest(b"{}"),
                        baselineDigest=digest(b"baseline"), rulesDigest=digest(b"rules"), routedDigest=digest(b"routed"),
                        airwires=[1, 0], padGroups=[2, 1], drcCounts=[3, 2]))
        api = SimpleNamespace(prepare_board=self.prepare, extract_delta=self.extract)
        self.enterContext(patch.dict(sys.modules, {"pcb_world.lceda": api}))
        self.enterContext(patch.object(planning, "require_pcbworld"))
        self.solver = self.enterContext(patch.object(planning, "run_workboard", side_effect=self.route))

    def prepare(self, task, root):
        self.assertEqual(task, {**self.job, "taskDir": str(self.root), "snapshotDigest": digest(b"{}")})
        self.prepared.append(root)
        baseline = root / "baseline"
        baseline.mkdir(parents=True)
        (baseline / "board.epcb2").write_bytes(b"source")
        (baseline / "snapshot.json").write_bytes(b"{}")
        board = baseline / "board.kicad_pcb"
        board.write_bytes(b"baseline")
        rules = baseline / "board.kicad_pro"
        rules.write_bytes(b"rules")
        mapping = baseline / "mapping.json"
        mapping.write_text(json.dumps({**self.job, "digests": {"snapshot.json": digest(b"{}")}}))
        return dict(baseline=str(board), mapping=str(mapping), pcb=str(board), pro=str(rules))

    def route(self, board, project, net, root):
        root.mkdir()
        (root / "routed.kicad_pcb").write_bytes(b"routed")
        (root / "routed.kicad_pro").write_bytes(b"saved")
        report = dict(status="offline", net=net, added=1, runtime=self.engine,
                      inputs={p.name: digest(p.read_bytes()) for p in (board, project)},
                      routedDigest=digest(b"routed"), projectDigest=digest(b"saved"))
        (root / "offline.json").write_text(json.dumps(report))
        return report

    def extract(self, baseline, routed, mapping, nets):
        self.assertEqual(nets, ["SDA"])
        self.assertEqual(Path(baseline).parent, Path(mapping).parent)
        self.assertEqual(routed, self.run / "routing/routed.kicad_pcb")
        return self.delta

    def test_recompute_from_request_without_routing_or_reusing_baseline(self):
        result = planning.plan(self.request, self.run)
        self.assertEqual(result["plan"], self.delta["plan"])
        self.assertEqual(result["status"], "planned")
        self.assertEqual(json.loads((self.run / "delta.json").read_bytes()), self.delta)
        with self.assertRaises(FileExistsError):
            planning.plan(self.request, self.run)
        self.assertEqual(planning.verify_plan(self.request, self.run)["status"], "recomputed")
        self.assertEqual(len(set(self.prepared)), 2)
        self.assertFalse(self.prepared[-1].exists())
        self.solver.assert_called_once()

    def test_requested_layer_bound_to_recomputed_lines(self):
        self.job["manualLayer"] = 15
        self.request.write_text(json.dumps(self.job))
        for mismatch in (None, 21, 15.0):
            with self.assertRaisesRegex(ValueError, "manualLayer"):
                planning.plan(self.request, self.run, via_layer=mismatch)
        self.delta["report"]["copperLayers"] = [1, 21, 15, 2]
        self.delta["plan"]["lines"][0]["layer"] = 15

        def route(board, project, net, root, **kwargs):
            self.assertEqual(kwargs["prepared"]["pcb"], str(board))
            self.assertEqual(kwargs["via_layer"], 15)
            return self.route(board, project, net, root)

        self.solver.side_effect = route
        self.assertEqual(planning.plan(self.request, self.run, via_layer=15)["status"], "planned")
        self.assertEqual(planning.verify_plan(self.request, self.run, via_layer=15)["status"], "recomputed")
        for other in [21, 14, True, 15.0]:
            with self.subTest(other=other), self.assertRaises(ValueError):
                planning.verify_plan(self.request, self.run, via_layer=other)
        self.solver.assert_called_once()

    def test_blind_rule_and_endpoint_must_match_every_via(self):
        self.delta["report"]["copperLayers"] = [1, 21, 15, 2]
        self.delta["plan"]["lines"][0]["layer"] = 15
        vias = self.delta["plan"]["vias"]
        with self.assertRaises(ValueError):
            planning._check_layer(self.delta, 15, "TopInner2")
        vias.append(dict(blindRule="TopInner2", layers=[1, 15]))
        planning._check_layer(self.delta, 15, "TopInner2")
        for bad in [dict(layers=[1, 2]), dict(blindRule="TopInner2", layers=[1, 21]),
                    dict(blindRule="TopInner1", layers=[1, 15])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vias.append(bad)
                planning._check_layer(self.delta, 15, "TopInner2")
            vias.pop()

    def test_reject_forged_records_and_wrong_request(self):
        planning.plan(self.request, self.run)
        for name in ("routing/routed.kicad_pcb", "routing/routed.kicad_pro", "conversion/baseline/board.kicad_pro"):
            path = self.run / name
            raw = path.read_bytes()
            path.write_bytes(b"changed")
            with self.subTest(name=name), self.assertRaises(ValueError):
                planning.verify_plan(self.request, self.run)
            path.write_bytes(raw)
        record = self.run / "delta.json"
        record.write_bytes(record.read_bytes().replace(b'"layer":1', b'"layer":true'))
        with self.assertRaisesRegex(ValueError, "recorded delta"):
            planning.verify_plan(self.request, self.run)
        self.request.write_text(json.dumps({**self.job, "runId": "other"}))
        with self.assertRaisesRegex(ValueError, "identity"):
            planning.verify_plan(self.request, self.run)
        self.solver.assert_called_once()

    def test_rejected_audit_never_publishes_a_plan(self):
        for key, value in (("airwires", [1, 1]), ("padGroups", [2, 2]), ("drcCounts", [1, 2]),
                           ("engine", {"cpp_hash": "other"}), ("snapshotDigest", "wrong"),
                           ("added", {"lines": 0, "vias": 1})):
            self.run = self.root / key
            with self.subTest(key=key), patch.dict(self.delta["report"], {key: value}), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["plan", str(self.request), "--out", str(self.run)]), 1)
                self.assertNotIn("plan", json.loads(out.getvalue()))
                self.assertFalse((self.run / "delta.json").exists())

    def test_changed_snapshot_during_routing(self):
        def mutate(*args):
            self.route(*args)
            self.snapshot.write_bytes(b'{"changed":true}')

        self.solver.side_effect = mutate
        with self.assertRaisesRegex(ValueError, "snapshot digest"):
            planning.plan(self.request, self.run)
        self.assertFalse((self.run / "delta.json").exists())
