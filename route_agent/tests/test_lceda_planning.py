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


CHAIN = ("TopInner1", "Inner1Inner4", "TopInner4")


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
        geometry = baseline / "board.geometry.json"
        geometry_data = dict(pads=[dict(net="SDA", layer=1, x=x, y=-2.54) for x in (-6.35, 6.35)])
        if "netRoutes" in self.job:
            geometry_data.update(netRoutes=self.job["netRoutes"], rules=dict(routing_layers=[1, 2], template="test"),
                                 copper_layers=[dict(id=i) for i in (1, 15, 16, 17, 18, 2)])
        geometry.write_text(json.dumps(geometry_data))
        return dict(baseline=str(board), mapping=str(mapping), pcb=str(board), pro=str(rules), geometry=str(geometry))

    def route(self, board, project, net, root, *, prepared=None, via_chain=None):
        root.mkdir()
        (root / "routed.kicad_pcb").write_bytes(b"routed")
        (root / "routed.kicad_pro").write_bytes(b"saved")
        report = dict(status="offline", net=net, added=1, runtime=self.engine,
                      inputs={p.name: digest(p.read_bytes()) for p in (board, project)},
                      routedDigest=digest(b"routed"), projectDigest=digest(b"saved"))
        if via_chain is not None:
            self.assertEqual(prepared["pcb"], str(board))
            report.update(viaChain=list(via_chain), added=sum(self.delta["report"]["added"].values()))
            if "manualLayers" in self.job:
                report["manualLayers"] = self.job["manualLayers"]
        if isinstance(net, tuple):
            report.pop("net")
            report.update(nets=list(net), netRoutes=self.job["netRoutes"], perNet=self.delta["report"]["perNet"],
                          added=sum(self.delta["report"]["added"].values()))
        (root / "offline.json").write_text(json.dumps(report))
        return report

    def extract(self, baseline, routed, mapping, nets):
        self.assertEqual(nets, self.job["nets"])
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

    def test_multinet_plan_and_replay_bind_each_target(self):
        self.job.update(nets=["SDA", "SCL"], netRoutes=[dict(net="SDA"), dict(net="SCL", manualLayer=16)])
        self.request.write_text(json.dumps(self.job))
        self.delta["plan"]["lines"].append(dict(self.delta["plan"]["lines"][0], net="SCL", layer=16))
        per_net = {name: dict(airwires=[1, 0], padGroups=[2, 1]) for name in self.job["nets"]}
        self.delta["report"].update(added=dict(lines=2, vias=0), airwires=[2, 0], padGroups=[4, 2],
                                    netRoutes=self.job["netRoutes"], perNet=per_net,
                                    copperLayers=[1, 15, 16, 17, 18, 2])
        self.assertEqual(planning.plan(self.request, self.run)["status"], "planned")
        self.assertEqual(planning.verify_plan(self.request, self.run)["status"], "recomputed")
        with self.assertRaises(ValueError):
            planning.verify_plan(self.request, self.run, via_layer=16)
        self.delta["plan"]["lines"][-1]["layer"] = 15
        with self.assertRaises(ValueError):
            planning.verify_plan(self.request, self.run)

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

    def chain_delta(self):
        # The delta inventory is sorted independently of traversal order.
        vias = [dict(net="SDA", blindRule=CHAIN[i], layers=span, x=x, y=100, diameter=24, drill=12)
                for i, span, x in [(1, [15, 18], 0), (2, [1, 18], 100), (0, [1, 15], -100)]]
        lines = [dict(net="SDA", layer=layer, width=6, x1=a, x2=b, y1=100, y2=100)
                 for layer, a, b in [(1, -250, -100), (15, -100, 0), (18, 0, 100), (1, 100, 250)]]
        self.delta["plan"].update(lines=lines, vias=vias)
        self.delta["report"].update(copperLayers=[1, 15, 16, 17, 18, 2], added=dict(lines=4, vias=3))
        return self.delta["plan"]

    def test_chain_cli_binds_order_on_recompute(self):
        self.chain_delta()
        for command, flag, status in [("plan", "--out", "planned"), ("verify-plan", "--run", "recomputed")]:
            with redirect_stdout(io.StringIO()) as out:
                code = main([command, str(self.request), flag, str(self.run), "--via-chain", *CHAIN])
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["status"], status)
        self.assertEqual(tuple(self.solver.call_args.kwargs["via_chain"]), CHAIN)
        with self.assertRaises(ValueError):
            planning.verify_plan(self.request, self.run)
        with redirect_stdout(io.StringIO()) as out:
            code = main(["verify-plan", str(self.request), "--run", str(self.run), "--via-chain", *reversed(CHAIN)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "rejected")
        offline = self.run / "routing/offline.json"
        offline.write_text(json.dumps(dict(json.loads(offline.read_bytes()), viaChain=CHAIN[::-1])))
        with self.assertRaisesRegex(ValueError, "pad order"):
            planning.verify_plan(self.request, self.run, via_chain=CHAIN[::-1])
        self.solver.assert_called_once()

    def test_invalid_chain_options_rejected_before_routing(self):
        for options in [dict(via_layer=15), dict(blind_rule=CHAIN[0]), dict(via_chain=CHAIN[:2]),
                        dict(via_chain=(CHAIN[0], CHAIN[1], CHAIN[0])), dict(via_chain=(*CHAIN[:2], " "))]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                planning.plan(self.request, self.run, **{"via_chain": CHAIN, **options})
        self.job["manualLayer"] = 15
        self.request.write_text(json.dumps(self.job))
        with self.assertRaises(ValueError):
            planning.plan(self.request, self.run, via_chain=CHAIN)
        self.solver.assert_not_called()

    def test_frozen_chain_is_used_by_plan_and_replay(self):
        self.chain_delta()
        intent = dict(manualLayers=[15, 18], viaChain=list(CHAIN))
        self.job.update(intent)
        self.request.write_text(json.dumps(self.job))
        self.delta["report"].update(intent)
        self.assertEqual(planning.plan(self.request, self.run)["status"], "planned")
        self.assertEqual(planning.verify_plan(self.request, self.run)["status"], "recomputed")
        for options in (dict(via_layer=15), dict(via_chain=CHAIN[::-1]), dict(blind_rule=CHAIN[0])):
            with self.subTest(options=options), self.assertRaises(ValueError):
                planning.verify_plan(self.request, self.run, **options)
        self.delta["report"]["manualLayers"] = [18, 15]
        with self.assertRaisesRegex(ValueError, "chain audit"):
            planning.verify_plan(self.request, self.run)

    def test_chain_requires_two_blind_vias_and_one_matching_buried_via(self):
        plan = self.chain_delta()
        for bad in [dict(blindRule="different"), dict(x=1000), dict(x=100), dict(layers=[1, 18]), dict(layers=[15, 17]),
                    dict(layers=[18, 15]), dict(layers=[15.0, 18])]:
            with self.subTest(bad=bad), patch.dict(plan["vias"][0], bad), self.assertRaises(ValueError):
                planning._check_layer(self.delta, None, None, via_chain=CHAIN)
        for bad in [dict(vias=plan["vias"][1:]), dict(vias=plan["vias"] * 2),
                    dict(lines=[row for row in plan["lines"] if row["layer"] != 18])]:
            with self.subTest(bad=bad), patch.dict(plan, bad), self.assertRaises(ValueError):
                planning._check_layer(self.delta, None, None, via_chain=CHAIN)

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
