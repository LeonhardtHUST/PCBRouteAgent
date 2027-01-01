"""Pair the real Connect validator with temporary jobs and synthetic offline reports."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from route_agent.integrations.lceda.candidate_evidence import inspect_candidate
from route_agent.integrations.lceda.request import load_request

CONNECT = Path(os.environ.get("LCEDA_CONNECT_ROOT") or Path(__file__).resolve().parents[3] / "lceda-connect")
M1 = CONNECT / "integrations/pcbworld-m1"
WORLD = CONNECT / "modules/pcbworld"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@unittest.skipUnless((M1 / "agent_evidence.py").is_file() and (WORLD / "integrations").is_dir(), "requires paired Connect")
class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, "path", [str(M1.resolve()), str(WORLD.resolve()), *sys.path]))
        import agent_entry
        import agent_evidence

        self.entry = agent_entry
        self.connect = agent_evidence
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def fixture(self, count=1):
        job = self.root / str(count) / "agent"
        base = job / "conversion/baseline"
        base.mkdir(parents=True)
        routing = job / "routing"
        routing.mkdir()
        nets = [f"N{i}" for i in range(count)]
        source = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb"}|\n'
        for net in [*nets, "OUT"]:
            source += json.dumps(dict(type="NET", ticket=1, id=json.dumps(["NET", net]))) + "||{}|\n"
        raw = source.replace('"DOCHEAD"', '"DOCHEAD","ticket":0').encode()
        state = {key: [] for key in "Component Pad Arc Via Pour Poured Fill Region Polyline".split()}
        state["Line"] = [dict(Net="OUT", Layer=2, StartX=1, EndX=10, StartY=200, EndY=200, LineWidth=6)]
        host = dict(source=source, state=state, rules=dict(config={}),
                    layers=[dict(id=i, type="SIGNAL", locked=False, layerStatus=1) for i in [1, 2]])
        engine = dict(cpp_hash="test", sha256="3"*64)
        agent = dict(bundled=True, config=self.connect.CONFIG, engine=engine)
        req = dict(run="run", pcb="pcb", engine="pcbrouteagent", agent=agent, board="b", files={"b": digest(raw)}, nets=nets)
        if count > 1:
            req["netRoutes"] = [dict(net=n) for n in nets]
        inputs = self.connect.inputs(req, host, raw)
        for name, data in inputs.items():
            (job / name).write_bytes(data)
        board = {"board.kicad_pcb": b"baseline", "board.kicad_pro": b'{"rules":1}'}
        for name, data in board.items():
            (base / name).write_bytes(data)
            (routing / name.replace("board", "routed")).write_bytes(b"routed" if name.endswith("pcb") else data)
        plan = dict(unit="mil", vias=[], lines=[dict(net=n, width=6, layer=1, x1=0, y1=i, x2=10, y2=i)
                                                for i, n in enumerate(nets)])
        audit = dict(engine=engine, sourceDigest=digest(raw), snapshotDigest=digest(inputs["snapshot.json"]),
                     baselineDigest=digest(b"baseline"), rulesDigest=digest(board["board.kicad_pro"]), routedDigest=digest(b"routed"),
                     airwires=[count, 0], padGroups=[count*2, count], drcCounts=[1, 0], empty=False,
                     protected=dict(lines=1, vias=0), added=dict(lines=count, vias=0))
        offline = dict(status="offline", added=count, runtime=engine, routedDigest=audit["routedDigest"],
                       projectDigest=audit["rulesDigest"], inputs={k: digest(v) for k, v in board.items()})
        if count > 1:
            per_net = {n: dict(airwires=[1, 0], padGroups=[2, 1]) for n in nets}
            audit.update(netRoutes=req["netRoutes"], perNet=per_net, autoLayers=[1, 2])
            offline.update(netRoutes=req["netRoutes"], perNet=per_net, nets=nets)
        else:
            offline.update(net=nets[0])
        (routing / "offline.json").write_bytes(self.connect.encode(offline))
        pcb = base / "board.kicad_pcb"
        prepared = dict(pcb=pcb, baseline=pcb, pro=pcb.with_suffix(".kicad_pro"), mapping=base / "mapping.json")
        prepared["mapping"].write_bytes(self.connect.encode(dict(
            boardUuid=req["pcb"], runId=req["run"], nets=nets, sourceDigest=digest(raw),
            digests={"snapshot.json": digest(inputs["snapshot.json"]), "board.epcb2": digest(raw)})))
        result = self.entry.solve(job / "request.json", load_request, Mock(return_value=prepared),
                                  Mock(return_value=offline), Mock(return_value=dict(plan=plan, report=audit)))
        (job / "result.json").write_bytes(self.connect.encode(result))
        pins = {name: digest((job / name).read_bytes()) for name in [*inputs, "result.json", "delta.json"]}
        return job, dict(pins=pins, controller=req, validate=self.connect.validate)

    def test_read_only_for_single_and_maximum_target_count(self):
        for count in (1, 32):
            job, args = self.fixture(count)
            files = {p: p.stat().st_mtime_ns for p in job.rglob("*")}
            summary = inspect_candidate(job, **args)
            self.assertEqual(summary["nets"], args["controller"]["nets"])
            self.assertEqual(summary["status"], "planned")
            self.assertEqual(summary["protected"], dict(lines=1, vias=0))
            self.assertEqual(summary["added"], dict(lines=count, vias=0))
            self.assertEqual(len(summary["digests"]), 11)
            for name, sha in summary["digests"].items():
                self.assertEqual(sha, digest((job / name).read_bytes()))
            self.assertEqual(files, {p: p.stat().st_mtime_ns for p in job.rglob("*")})

    def test_controller_engine_identity(self):
        job, args = self.fixture()
        agent = args["controller"]["agent"]
        self.assertTrue(inspect_candidate(job, **args)["enginePinned"])
        for engine in ({}, {"cpp_hash": "changed"}, {"sha256": "3"*64},
                       {"paths": {"PCBWORLD_KICAD_RL_BUILD_DIR": "/build"}}):
            with self.subTest(engine=engine), patch.dict(agent, engine=engine), self.assertRaises(ValueError):
                inspect_candidate(job, **args)
        agent["engine"] = {"paths": {"PCBWORLD_ROOT": "/world", "PCBWORLD_ENGINE_HOME": "/engine",
                                     "PCBWORLD_KICAD_RL_BUILD_DIR": None, "PCBWORLD_KICAD_RL_MODULE_DIR": None}}
        self.assertFalse(inspect_candidate(job, **args)["enginePinned"])

    def test_stale_missing_or_linked_files(self):
        job, args = self.fixture()
        for name in list(args["pins"]):
            with self.subTest(name=name), patch.dict(args["pins"], {name: "0"*64}), self.assertRaisesRegex(ValueError, "stale"):
                inspect_candidate(job, **args)
        with self.assertRaises(ValueError):
            inspect_candidate(job, **(args | dict(pins={})))
        (job / "alias.json").hardlink_to(job / "host.json")
        with self.assertRaises(ValueError):
            inspect_candidate(job, **args)

    def test_reject_unsolicited_offline_via_chain(self):
        job, args = self.fixture()
        path = job / "routing/offline.json"
        path.write_bytes(self.connect.encode(json.loads(path.read_bytes()) | dict(viaChain=["a", "b", "c"])))
        with self.assertRaisesRegex(ValueError, "via chain"):
            inspect_candidate(job, **args)

    def test_change_between_connect_and_agent_checks(self):
        job, args = self.fixture()

        def validate(*inputs):
            checked = self.connect.validate(*inputs)
            (job / "config.json").write_bytes(b"{}")
            return checked

        with self.assertRaisesRegex(ValueError, "changed during validation"):
            inspect_candidate(job, **(args | dict(validate=validate)))

    def test_repinned_contradictions_fail(self):
        job, args = self.fixture()
        for name, field, value in [("result", "status", "verified"), ("delta", "plan", dict(unit="mil", lines=[], vias=[])),
                                   ("delta", "report.protected", dict(lines=0, vias=0)), ("delta", "report.added", dict(lines=True, vias=0)),
                                   ("delta", "report.drcCounts", [True, 0]), ("delta", "report.airwires", [1, 0, 9]),
                                   ("delta", "report.copperLayers", [1, 15, 16, 2]), ("config", "provider", "other")]:
            key = name + ".json"
            path = job / key
            raw = path.read_bytes()
            obj = json.loads(raw)
            if field.startswith("report."):
                obj["report"][field.split(".")[1]] = value
            else:
                obj[field] = value
            path.write_bytes(self.connect.encode(obj))
            with self.subTest(field=field), patch.dict(args["pins"], {key: digest(path.read_bytes())}), self.assertRaises(ValueError):
                inspect_candidate(job, **args)
            path.write_bytes(raw)

    def test_consistent_rewrites_still_cannot_change_target_or_delete_old_copper(self):
        for count in (1, 2):
            job, args = self.fixture(count)
            result, delta, after = [json.loads((job / (key + ".json")).read_bytes()) for key in ("result", "delta", "after")]
            if count == 1:
                for data in (result["plan"], delta["plan"], after):
                    data["lines"][-1]["net"] = "OUT"
            else:
                after["lines"].pop(0)
            (job / "after.json").write_bytes(self.connect.encode(after))
            result["evidence"]["files"]["after.json"] = digest((job / "after.json").read_bytes())
            for key, data in [("result.json", result), ("delta.json", delta)]:
                (job / key).write_bytes(self.connect.encode(data))
                args["pins"][key] = digest((job / key).read_bytes())
            with self.assertRaisesRegex(ValueError, "targets|copper delta"):
                inspect_candidate(job, **args)
