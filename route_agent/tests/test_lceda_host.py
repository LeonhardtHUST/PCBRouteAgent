"""Host review must fail closed and never request a new editor action."""
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from route_agent.integrations.lceda.host import _diagnostic_refresh, main, summarize

CHAIN = ["TopInner1", "Inner1Inner4", "TopInner4"]


class HostReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "example.eprj3"
        self.source.write_bytes(b"index")
        self.run = self.root / "project-example"
        (self.run / "project").mkdir(parents=True)
        (self.run / "agent").mkdir()
        self.board = "board.epcb2"
        (self.root / self.board).write_bytes(b"before")
        (self.run / "project" / self.board).write_bytes(b"after")
        self.write("request", dict(run=self.run.name, engine="pcbrouteagent", pcb="id",
                                   files={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in (self.source, self.root / self.board)},
                                   nets=["A"], board=self.board, index=self.source.name))
        self.write("disk", {self.board: hashlib.sha256(b"after").hexdigest()})
        self.write("agent/snapshot", dict(copperLayers=[1, 2], boardUuid="id",
                                          sourceDigest=hashlib.sha256(b"before").hexdigest()))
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

    def read(self, name):
        return json.loads((self.run / (name + ".json")).read_bytes())

    def multilayer(self, stack, rule=None):
        layer = stack[1]
        req = self.read("request") | dict(viaLayer=layer, manualLayer=layer)
        req.pop("blindRule", None)
        if rule == "inner":
            del req["manualLayer"]  # Both buried endpoints must be routable.
        physics = {}
        span = stack
        totals = self.recovery["summary"]
        for key in ("blindViasAdded", "buriedViasAdded", "throughViasAdded"):
            totals.pop(key, None)
        if rule:
            req["blindRule"] = rule
            span = stack[:2] if rule == "outer" else stack[1:-1]
            # The API may present the endpoints in either order.
            table = [dict(name=rule, startLayer=span[-1], endLayer=span[0])]
            physics["Blind/Buried Via"] = dict(blindVia=dict(isSetDefault=True, table=table))
            totals.update(blindViasAdded=int(rule == "outer"), buriedViasAdded=int(rule != "outer"),
                          throughViasAdded=0)
        self.write("request", req)
        self.write("agent/snapshot", self.read("agent/snapshot") | dict(copperLayers=stack))
        self.write("plan", dict(lines=[dict(net="A", layer=layer)],
                                vias=[dict(net="A", layers=span) | (dict(blindRule=rule) if rule else {})]))
        totals.update(copperLayers=len(stack), viasAdded=1,
                      linesAddedByLayer={str(i): int(i == layer) for i in stack})
        for stage in ("base", "after", "reopened"):
            lines = [dict(PrimitiveId="existing", Net="A", Layer=stack[2])]
            vias = [dict(PrimitiveId="existing-via", Net="B", ViaType=0, DesignRuleBlindViaName="")]
            if stage != "base":
                lines.append(dict(PrimitiveId="new-line", Net="A", Layer=layer,
                                  StartX=3.123456 if stage == "after" else 3.1235))
                vias.append(dict(PrimitiveId="new-via", Net="A", ViaType=int(bool(rule)),
                                 DesignRuleBlindViaName=rule or ""))
            self.write(stage, self.read(stage) | dict(state=dict(Line=lines, Via=vias),
                                                     rules=dict(config=dict(Physics=physics))))

    def test_inner_layer_and_via_spans(self):
        for stack, rule, kind, span in (
            ([1, 16, 15, 2], "outer", "blind", [1, 16]),
            ([1, 18, 16, 15, 17, 2], "inner", "buried", [18, 16, 15, 17]),
            *(([1, *range(15, end), 2], None, "through", [1, *range(15, end), 2]) for end in range(25, 34, 2)),
        ):
            with self.subTest(kind=kind):
                self.multilayer(stack, rule)
                report = summarize(self.run, self.source, self.recovery)
                self.assertEqual(report["layerOrder"], stack)
                self.assertEqual(report["viaLayer"], stack[1])
                if kind == "buried":
                    self.assertNotIn("manualLayer", report)
                else:
                    self.assertEqual(report["manualLayer"], stack[1])
                self.assertEqual(report["linesAddedByLayer"][str(stack[2])], 0)
                self.assertEqual(report[kind + "ViasAdded"], 1)
                self.assertEqual(report["viaSpans"], [dict(kind=kind, layers=span, count=1) |
                                                       (dict(blindRule=rule) if rule else {})])

    def test_mixed_via_spans_cannot_claim_a_single_rule(self):
        stack = [1, 15, 16, 17, 18, 2]
        self.multilayer(stack, "inner")
        for stage in ("after", "reopened"):
            sample = self.read(stage)
            sample["state"]["Via"].append(dict(PrimitiveId="through", Net="A", ViaType=0, DesignRuleBlindViaName=""))
            self.write(stage, sample)
        plan = self.read("plan")
        plan["vias"].append(dict(net="A", layers=stack))
        self.write("plan", plan)
        self.recovery["summary"].update(throughViasAdded=1, viasAdded=2)
        with self.assertRaisesRegex(ValueError, "requested via rule"):
            summarize(self.run, self.source, self.recovery)
        req = self.read("request")
        del req["blindRule"]
        self.write("request", req)
        result = summarize(self.run, self.source, self.recovery)
        self.assertEqual({v["kind"] for v in result["viaSpans"]}, {"through", "buried"})
        self.write("request", req | dict(manualLayer=15))
        with self.assertRaisesRegex(ValueError, "manual layer"):
            summarize(self.run, self.source, self.recovery)

    def chain_job(self):
        stack = [1, 15, 16, 17, 18, 2]
        spans = [stack[:2], stack[1:-1], stack[:-1]]
        lines = [dict(net="A", layer=layer, x1=x, y1=0, x2=x + 10, y2=0, width=1)
                 for x, layer in zip((0, 10, 20, 30), (1, 15, 18, 1), strict=True)]
        vias = [dict(net="A", blindRule=name, layers=span, x=x, y=0, diameter=4, drill=2)
                for x, name, span in zip((10, 20, 30), CHAIN, spans, strict=True)]
        self.write("request", self.read("request") | dict(viaLayer=15, agent=dict(bundled=False)))
        self.write("plan", dict(unit="mil", lines=lines, vias=vias))
        self.recovery["summary"].update(copperLayers=6, linesAdded=4, viasAdded=3,
                                        linesAddedByLayer={str(i): [1, 15, 18, 1].count(i) for i in stack},
                                        blindViasAdded=2, buriedViasAdded=1, throughViasAdded=0)
        table = [dict(name=v["blindRule"], startLayer=v["layers"][0], endLayer=v["layers"][-1]) for v in vias]
        physics = {"Blind/Buried Via": dict(default=dict(isSetDefault=True, table=table))}
        for stage in ("base", "after", "reopened"):
            state = dict(Line=[], Via=[])
            if stage != "base":
                state["Line"] = [dict(PrimitiveId=str(i), Net="A", Layer=row["layer"]) for i, row in enumerate(lines)]
                state["Via"] = [dict(PrimitiveId=name, Net="A", ViaType=1, DesignRuleBlindViaName=name) for name in CHAIN]
            self.write(stage, self.read(stage) | dict(state=state, rules=dict(config=dict(Physics=physics))))

        job = self.run / "agent"
        baseline = job / "conversion" / "baseline"
        baseline.mkdir(parents=True)
        (job / "routing").mkdir()
        self.write("agent/snapshot", self.read("agent/snapshot") | dict(copperLayers=stack))
        (job / "source.epcb2").write_bytes(b"before")
        (baseline / "board.epcb2").write_bytes(b"before")
        (baseline / "snapshot.json").write_bytes((job / "snapshot.json").read_bytes())

        def artifact(file, contents):
            file.write_bytes(contents)
            return hashlib.sha256(contents).hexdigest()

        board = artifact(baseline / "board.kicad_pcb", b"baseline")
        rules = artifact(baseline / "board.kicad_pro", b"rules")
        host = artifact(baseline / "host.json", b"{}")
        artifact(job / "host.json", b"{}")
        routed = artifact(job / "routing/routed.kicad_pcb", b"routed")
        project = artifact(job / "routing/routed.kicad_pro", b"project")
        engine = dict(cpp_hash="build", sha256="binary")
        identity = dict(schemaVersion=1, runId=self.run.name, boardUuid="id", nets=["A"],
                        sourceDigest=self.read("agent/snapshot")["sourceDigest"])
        self.write("agent/request", identity | dict(sourcePath="source.epcb2", snapshotPath="snapshot.json"))
        identity["snapshotDigest"] = hashlib.sha256((job / "snapshot.json").read_bytes()).hexdigest()
        plan = dict(unit="mil", lines=lines, vias=[dict(v, layers=[v["layers"][0], v["layers"][-1]]) for v in vias])
        evidence = dict(build="build", files={"rules.kicad_pro": rules})
        self.write("agent/result", identity | dict(status="planned", config=dict(viaLayer=15), plan=plan, evidence=evidence))
        self.write("agent-receipt", dict(resultDigest=hashlib.sha256((job / "result.json").read_bytes()).hexdigest()))
        report = dict(engine=engine, copperLayers=stack, added=dict(lines=4, vias=3), baselineDigest=board,
                      template="Default", hostDigest=host,
                      rulesDigest=rules, routedDigest=routed, sourceDigest=identity["sourceDigest"],
                      snapshotDigest=identity["snapshotDigest"], airwires=[1, 0], padGroups=[2, 1], drcCounts=[2, 1])
        self.write("agent/delta", dict(plan=plan, report=report))
        self.write("agent/routing/offline", dict(status="offline", net="A", added=7, viaChain=CHAIN, runtime=engine,
                                                inputs={"board.kicad_pcb": board, "board.kicad_pro": rules},
                                                routedDigest=routed, projectDigest=project))

    def test_chain_requires_explicit_order_and_successful_controller_recovery(self):
        self.chain_job()
        cli = ["--run", str(self.run), "--source", str(self.source), "--controller", "controller.py",
               "--python", "python3.13", "--collector", "collector", "--via-chain", *CHAIN]
        for verified in (True, False):
            response = self.recovery if verified else dict(self.recovery, ok=False, reason="disk-changed")
            proc = subprocess.CompletedProcess([], 0, stdout=json.dumps(response).encode())
            with patch("subprocess.run", return_value=proc) as launch, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(cli), 0 if verified else 1)
            self.assertEqual(launch.call_args.args[0][-2:], ["--recover", self.run])
            result = json.loads(out.getvalue())
            self.assertEqual(result["status"], "verified" if verified else "unverified")
            if verified:
                self.assertEqual(result["viaChain"], CHAIN)
                self.assertEqual(result["chainInnerLayers"], [15, 18])
                self.assertEqual(result["buriedViasAdded"], 1)
        for chain in (None, CHAIN[::-1], CHAIN[:2], [CHAIN[0]] * 3):
            with self.subTest(chain=chain), self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery, via_chain=chain)

    def test_chain_rejects_workboard_and_entry_drift(self):
        self.chain_job()
        for name, keys, value in (
            ("request", ["viaLayer"], 18),
            ("agent/result", ["config", "viaLayer"], 18),
            ("agent/routing/offline", ["viaChain"], CHAIN[::-1]),
            ("agent/routing/offline", ["runtime", "sha256"], "changed"),
            ("agent/delta", ["plan", "vias", 1, "layers"], [15, 16, 17, 18]),
            ("agent/delta", ["report", "snapshotDigest"], "other"),
            ("agent/delta", ["report", "hostDigest"], "other"),
            ("agent/delta", ["report", "drcCounts"], [1, 2]),
            ("agent/delta", ["report", "copperLayers"], [1, 15, 18, 2]),
        ):
            original = self.read(name)
            modified = data = self.read(name)
            for k in keys[:-1]:
                data = data[k]
            data[keys[-1]] = value
            self.write(name, modified)
            with self.subTest(name=name, keys=keys), self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery, via_chain=CHAIN)
            self.write(name, original)
        (self.run / "agent/routing/routed.kicad_pcb").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "workboard"):
            summarize(self.run, self.source, self.recovery, via_chain=CHAIN)

    def test_bundled_chain_with_diagnostic_refresh(self):
        self.chain_job()
        intent = dict(manualLayers=[15, 18], viaChain=CHAIN)
        req = self.read("request")
        del req["viaLayer"]
        self.write("request", req | intent | dict(agent=dict(bundled=True)))
        self.write("agent/request", self.read("agent/request") | intent)
        self.write("agent/result", self.read("agent/result") | intent | dict(config=intent))
        self.write("agent-receipt", dict(resultDigest=hashlib.sha256((self.run / "agent/result.json").read_bytes()).hexdigest()))
        delta = self.read("agent/delta")
        delta["report"].update(intent)
        self.write("agent/delta", delta)
        self.write("agent/routing/offline", self.read("agent/routing/offline") | intent)
        self.write("agent/conversion/baseline/board.geometry", dict(pads=[
            dict(net="A", layer=1, x=0, y=0), dict(net="A", layer=1, x=1.016, y=0)]))
        geometry = self.run / "agent/conversion/baseline/board.geometry.json"
        self.write("agent/conversion/baseline/mapping", intent | dict(digests={
            "board.geometry.json": hashlib.sha256(geometry.read_bytes()).hexdigest()}))
        gap = dict(net="A", length=0, start=dict(x=10,y=0), end=dict(x=10,y=0))
        def diagnostics(stage, items, errors):
            self.write(stage, self.read(stage) | dict(rats=dict(hasMore=False, items=items, total=len(items)),
                                                      drc=[dict(errorType="Connection Error") for _ in range(errors)]))
        diagnostics("base", [dict(net="A")], 2)
        diagnostics("after", [gap], 2)
        diagnostics("reopened", [], 0)
        self.write("refreshed", self.read("reopened"))
        self.write("after-intent", self.read("base-intent"))
        self.write("refreshed-intent", dict(session="refresh", renderer=2,binding=dict(pcb="id")))
        names = ("after", "after-intent", "refreshed", "refreshed-intent", "reopened", "reopened-intent", "disk")
        self.write("agent-host", {name: hashlib.sha256((self.run / (name + ".json")).read_bytes()).hexdigest()
                                  for name in names})
        self.recovery["summary"].update(ratlinesBefore=1, ratlinesAfter=0, drcBefore=2, drcAfter=0, diagnosticReload=True)
        result = summarize(self.run, self.source, self.recovery)
        self.assertEqual(result["chainInnerLayers"], [15, 18])
        self.assertEqual(result["after"]["ratlines"], 1)
        self.assertEqual(result["refreshed"]["ratlines"], 0)
        with self.assertRaises(ValueError):
            summarize(self.run, self.source, self.recovery, via_chain=CHAIN[::-1])
        self.write("refreshed-intent", self.read("reopened-intent"))
        with self.assertRaisesRegex(ValueError, "independent"):
            summarize(self.run, self.source, self.recovery)

    def test_multinet_recovered_chain_and_other_manual_net(self):
        self.chain_job()
        routes = [dict(net="A", manualLayers=[15, 18], viaChain=CHAIN), dict(net="B", manualLayer=16)]
        req = self.read("request")
        del req["viaLayer"]
        self.write("request", req | dict(nets=["A", "B"], netRoutes=routes, agent=dict(bundled=True)))
        for file in ("agent/request", "agent/result"):
            self.write(file, self.read(file) | dict(nets=["A", "B"], netRoutes=routes))
        form = self.read("agent/result")
        form["config"] = dict(netRoutes=routes)
        extra = dict(net="B", layer=16, x1=0, y1=20, x2=40, y2=20, width=1)
        form["plan"]["lines"].append(extra)
        self.write("agent/result", form)
        self.write("agent-receipt", dict(netRoutes=routes, resultDigest=hashlib.sha256(
            (self.run / "agent/result.json").read_bytes()).hexdigest()))
        plan = self.read("plan")
        plan["lines"].append(extra)
        self.write("plan", plan)
        delta = self.read("agent/delta")
        delta["plan"] = form["plan"]
        per_net = {name: dict(airwires=[1, 0], padGroups=[2, 1]) for name in ("A", "B")}
        delta["report"].update(netRoutes=routes, perNet=per_net, airwires=[2, 0], padGroups=[4, 2], added=dict(lines=5, vias=3))
        self.write("agent/delta", delta)
        offline = self.read("agent/routing/offline")
        offline.pop("net")
        self.write("agent/routing/offline", offline | dict(nets=["A", "B"], netRoutes=routes, perNet=per_net, added=8))
        self.write("agent/conversion/baseline/board.geometry", dict(netRoutes=routes, rules=dict(routing_layers=[1, 2], template="Default"),
                   copper_layers=[dict(id=i) for i in (1, 15, 16, 17, 18, 2)],
                   pads=[dict(net="A", layer=1, x=0, y=0), dict(net="A", layer=1, x=1.016, y=0)]))
        geometry = self.run / "agent/conversion/baseline/board.geometry.json"
        self.write("agent/conversion/baseline/mapping", dict(netRoutes=routes, digests={
            "board.geometry.json": hashlib.sha256(geometry.read_bytes()).hexdigest()}))
        for stage in ("after", "reopened"):
            snap = self.read(stage)
            snap["state"]["Line"].append(dict(PrimitiveId="b", Net="B", Layer=16))
            snap.update(rats=dict(hasMore=False, items=[], total=0), drc=[])
            self.write(stage, snap)
        totals = self.recovery["summary"]
        totals.update(linesAdded=5, ratlinesAfter=0, drcAfter=0)
        totals["linesAddedByLayer"]["16"] = 1
        result = summarize(self.run, self.source, self.recovery)
        self.assertEqual(result["perNet"]["A"]["buriedViasAdded"], 1)
        self.assertEqual(result["perNet"]["B"]["linesAddedByLayer"]["16"], 1)
        self.assertEqual(result["reopened"]["targetRatlinesByNet"], {"A": 0, "B": 0})
        snap = self.read("reopened")
        snap["state"]["Line"][-1]["Layer"] = 15
        self.write("reopened", snap)
        with self.assertRaises(ValueError):
            summarize(self.run, self.source, self.recovery)

    def test_multinet_diagnostic_refresh_retains_verified_import_changes(self):
        self.multilayer([1, 15, 16, 2], "outer")
        req = self.read("request") | dict(nets=["A", "B"], netRoutes=[dict(net="A"), dict(net="B")])
        gap = dict(net="A", length=0, start=dict(x=10, y=0), end=dict(x=10, y=0))
        imported = dict(errorType="Netlist Error", ruleName="Import Changes")
        connection = dict(errorType="Connection Error")
        for stage, items, drc in (
                ("base", [dict(net="A"), dict(net="B")], [connection, connection, imported]),
                ("after", [gap], [connection, imported]),
                ("reopened", [], [imported])):
            sample = self.read(stage)
            if stage != "base":
                sample["state"]["Line"].append(dict(PrimitiveId="b", Net="B", Layer=16))
            self.write(stage, sample | dict(rats=dict(hasMore=False, items=items, total=len(items)), drc=drc))
        self.write("after-intent", self.read("base-intent"))
        self.write("refreshed", self.read("reopened"))
        self.write("refreshed-intent", dict(session="refresh", renderer=2, binding=dict(pcb="id")))
        summary = dict(diagnosticReload=True, explicitSave=False, netlistErrorsBefore=1, netlistErrorsAfter=1,
                       importChangesBefore=1, importChangesAfter=1)

        def review(request, totals):
            names = ("after", "after-intent", "refreshed", "refreshed-intent", "reopened", "reopened-intent", "disk")
            self.write("agent-host", {name: hashlib.sha256((self.run / (name + ".json")).read_bytes()).hexdigest()
                                      for name in names})
            return _diagnostic_refresh(self.run, request, totals, self.read("base-intent"),
                                       self.read("reopened-intent"), [self.read(s) for s in ("base", "after", "reopened")])

        result = review(req, summary)
        self.assertEqual(result["ratlines"], 0)
        self.assertEqual(result["drc"], {"Netlist Error": 1})
        with self.assertRaisesRegex(ValueError, "baseline DRC"):
            review({k: v for k, v in req.items() if k != "netRoutes"}, summary)
        for key in ("netlistErrorsBefore", "netlistErrorsAfter", "importChangesBefore", "importChangesAfter"):
            with self.subTest(summary=key), self.assertRaisesRegex(ValueError, "baseline DRC"):
                review(req, summary | {key: 0})
        for stage, drc in (
                ("base", [connection, dict(errorType="Clearance Error")]),
                ("after", [connection]),
                ("after", [connection, imported, imported]),
                ("refreshed", []),
                ("reopened", [connection, imported])):
            original = self.read(stage)
            self.write(stage, original | dict(drc=drc))
            with self.subTest(stage=stage, drc=drc), self.assertRaisesRegex(ValueError, "diagnostic"):
                review(req, summary)
            self.write(stage, original)

    def test_unsupported_and_unbound_stacks(self):
        frozen = self.read("agent/snapshot")
        for change in (dict(copperLayers=[1, 15, 2]), dict(copperLayers=[1, *range(15, 35), 2]),
                       dict(copperLayers=[1, 15, 15, 2]), dict(copperLayers=[1, 2, 15, 16]), dict(copperLayers=[1, 3, 4, 2]),
                       dict(boardUuid="other"), dict(sourceDigest="changed")):
            self.write("agent/snapshot", frozen | change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "stack"):
                summarize(self.run, self.source, self.recovery)

    def test_requested_layer_and_rule_must_match_new_copper(self):
        self.multilayer([1, 15, 16, 2], "outer")
        req = self.read("request")
        for change in (dict(manualLayer=16), dict(viaLayer=16, manualLayer=16),
                       dict(viaLayer=1, manualLayer=1), dict(blindRule="other")):
            self.write("request", req | change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize(self.run, self.source, self.recovery)
        self.write("request", req)
        plan = self.read("plan")
        plan["vias"][0]["layers"] = [1, 15, 16, 2]
        self.write("plan", plan)
        with self.assertRaisesRegex(ValueError, "plan"):
            summarize(self.run, self.source, self.recovery)

    def test_layer_totals_and_readback_drift(self):
        self.multilayer([1, 15, 16, 2], "outer")
        for stage in ("after", "reopened"):
            original = self.read(stage)
            for kind, change in (("Line", dict(Layer=16)), ("Line", dict(PrimitiveId="existing")),
                                 ("Via", dict(PrimitiveId="changed")),
                                 ("Via", dict(Net="B")), ("Via", dict(ViaType=0)),
                                 ("Via", dict(DesignRuleBlindViaName="other"))):
                sample = self.read(stage)
                sample["state"][kind][-1].update(change)
                self.write(stage, sample)
                with self.subTest(stage=stage, change=change), self.assertRaises(ValueError):
                    summarize(self.run, self.source, self.recovery)
                self.write(stage, original)
        totals = self.recovery["summary"]
        for change in (dict(copperLayers=6), dict(linesAddedByLayer={"15": 1}),
                       dict(blindViasAdded=0), dict(viasAdded=2)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "totals"):
                summarize(self.run, self.source, self.recovery | dict(summary=totals | change))
        sample = self.read("reopened")
        sample["rules"]["config"]["Physics"]["Blind/Buried Via"]["blindVia"]["table"][0]["startLayer"] = 16
        self.write("reopened", sample)
        with self.assertRaisesRegex(ValueError, "drift"):
            summarize(self.run, self.source, self.recovery)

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

    def test_failed_recovery_keeps_disk_warning_and_never_retries(self):
        for ok, reason, expected in [(False, "disk-changed", "disk-changed"), (True, "verified", "CalledProcessError")]:
            reply = dict(self.recovery, ok=ok, reason=reason)
            proc = subprocess.CompletedProcess([], 1, stdout=json.dumps(reply).encode())
            with patch("subprocess.run", return_value=proc) as launch, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--run", str(self.run), "--source", str(self.source), "--controller", "controller.py",
                                       "--python", "python3.13", "--collector", "collector"]), 1)
            launch.assert_called_once()
            result = json.loads(out.getvalue())
            self.assertEqual(result["status"], "unverified")
            self.assertIs(result["retry"], False)
            self.assertEqual(result["reason"], expected)

    def test_isolated_controller_can_import_sibling_before_initialization(self):
        folder = self.root / "trusted controller"
        folder.mkdir()
        (folder / "agent_zones.py").write_text(f"response = {json.dumps(self.recovery)!r}")
        script = folder / "project_route.py"
        script.write_text(
            "import agent_zones, sys\n"
            "assert __name__ == '__main__' and sys.flags.isolated and sys.dont_write_bytecode\n"
            f"assert sys.argv == {[str(script), '--collector', str(self.root), '--recover', str(self.run)]!r}\n"
            f"assert {str(self.run)!r} not in sys.path and {str(self.root)!r} not in sys.path\n"
            "print(agent_zones.response)\n")
        (self.run / "agent_zones.py").write_text("raise RuntimeError()")
        with patch.dict("os.environ", PYTHONPATH=str(self.run)), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--run", str(self.run), "--source", str(self.source), "--controller", str(script),
                                   "--python", sys.executable, "--collector", str(self.root)]), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "verified")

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
