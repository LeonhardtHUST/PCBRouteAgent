"""Net-level stage (loop/netstage.py) and ``--routing``, on the sim engine."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.core.session import BoardSession
from route_agent.core.types import AutorouteRequest, AutorouteResult, NetRequest, ViaRec
from route_agent.engines.sim.driver import SimDriver
from route_agent.exec.executor import ScriptedDetailed
from route_agent.loop.netstage import FENCE_MARGIN_MM, NetStage, RoutingUnavailable, edge_joined, net_requests, resolve_routing
from route_agent.schema.tasks import DetailedSubtask, StageSpec
from route_agent.testing.conformance import standard_sim_board


def task(tid, net, stages, src=(2, 2), dst=(18, 2)):
    anchors = lambda p: [{"pad_id": "x", "x_mm": float(p[0]), "y_mm": float(p[1]), "layers": ["TOP", "BOTTOM"]}]  # noqa: E731
    return DetailedSubtask(task_id=tid, net_code=net, net_name=f"N{net}", source_cluster="a", target_cluster="b",
                           source_anchors=anchors(src), target_anchors=anchors(dst),
                           stages=[StageSpec(f"{tid}_c{i}", layer, box) for i, (layer, box) in enumerate(stages)],
                           transitions=[], profile={}, dependencies={}, budget={})


def run_bench(board: dict, *argv) -> tuple[int, dict, str]:
    """``pipeline bench`` on a sim board; returns (exit code, bench_report or {}, stderr)."""
    from route_agent.cli.pipeline import main
    with tempfile.TemporaryDirectory() as d:
        path = Path(d, "b.simboard.json")
        path.write_text(json.dumps(board))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = main(["bench", str(path), "--out", str(Path(d, "out")), *argv])
        rep = Path(d, "out", "bench_report.json")
        return rc, (json.loads(rep.read_text()) if rep.exists() else {}), err.getvalue()


class TestNetRequests(unittest.TestCase):
    def test_net_requests_fence_and_layers(self):
        tasks = [task("e0", 1, [("TOP", [1, 1, 6, 3]), ("BOTTOM", [5, 3, 19, 1])]),
                 task("e1", 2, [("BOTTOM", [1, 9, 19, 11])]),
                 task("e2", 1, [("TOP", [10, 0, 12, 8])])]
        reqs = net_requests(tasks)
        self.assertEqual([r.net_code for r in reqs], [1, 2])
        m = FENCE_MARGIN_MM
        self.assertEqual(reqs[0].fence, [1 - m, 0 - m, 19 + m, 8 + m])
        self.assertEqual((reqs[0].layers, reqs[1].layers), (["TOP", "BOTTOM"], ["BOTTOM"]))
        self.assertEqual(net_requests(tasks, margin_mm=0.0)[1].fence, [1, 9, 19, 11])

    def test_resolve_routing_table(self):
        plain = BoardSession(SimDriver(standard_sim_board()))
        router = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        self.assertEqual([resolve_routing(plain, m) for m in ("hops", "auto")], [False, False])
        self.assertEqual([resolve_routing(router, m) for m in ("hops", "auto", "router")], [False, True, True])
        with self.assertRaisesRegex(RoutingUnavailable, "no autorouter"):
            resolve_routing(plain, "router")
        with self.assertRaises(ValueError):
            resolve_routing(plain, "fast")


class TestSessionAutoroute(unittest.TestCase):
    def setUp(self):
        self.s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        self.code = {n: c for c, n in self.s.driver.nets().items()}

    def test_session_refuses_without_capability(self):
        s = BoardSession(SimDriver(standard_sim_board()))
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(1)]))
        self.assertEqual((res.ok, res.reason.startswith("unsupported")), (False, True))
        self.assertEqual(s.tracks(), [])

    def test_autoroute_routes_and_reports_per_net(self):
        rev = self.s.state.revision
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(c) for c in sorted(self.code.values())]))
        self.assertTrue(res.ok, res.reason)
        self.assertEqual([(r.status, r.groups_after) for r in res.nets], [("routed", 1)] * 3)
        self.assertEqual([r.groups_before for r in res.nets], [2, 2, 3])
        self.assertTrue(all(r.tracks_added >= 1 for r in res.nets))
        self.assertEqual((self.s.state.revision, self.s.log.by_name["autoroute"]), (rev + 1, 1))

    def test_fence_and_layers_are_respected(self):
        n1 = self.code["N1"]
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1, fence=[0, 0, 20, 4], layers=["BOTTOM"])]))
        self.assertEqual(res.nets[0].status, "routed")
        for t in self.s.tracks(n1):
            self.assertEqual(t.layer, "BOTTOM")
            self.assertTrue(max(t.y1_mm, t.y2_mm) <= 4.0)
        # a fence the route cannot fit in: nothing is routed, nothing is left behind
        n2 = self.code["N2"]
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n2, fence=[0, 9, 10, 11])]))
        self.assertEqual((res.ok, res.nets[0].status, self.s.tracks(n2)), (True, "failed", []))

    def _session_with(self, autoroute):
        class Driver(SimDriver):
            def capabilities(self):
                return frozenset(set(self.CAPABILITIES) | {"autoroute"})
        Driver.autoroute = autoroute
        s = BoardSession(Driver(standard_sim_board()))
        code = {n: c for c, n in s.driver.nets().items()}
        for net, a, b in (("N1", (2, 2), (18, 2)), ("N2", (2, 10), (18, 10))):
            s.select_net(code[net]); s.start_route(*a, "TOP"); s.route_to(*b); s.end_net()
        return s, code

    def test_final_readback_failure_keeps_checkpoint_and_recovers(self):
        s, code = self._session_with(lambda drv, request: drv.kit_autoroute(request))
        sig, calls = s._copper_signature, []
        def read(nets):
            calls.append(tuple(nets))
            if len(calls) == 4:
                raise ValueError("last read failed")
            return sig(nets)
        before = s.driver.recovery_evidence()
        with patch.object(s, "_copper_signature", read):
            result = s.autoroute(AutorouteRequest([NetRequest(code["N3"])]))
        self.assertTrue(result.rolled_back, result.reason)
        self.assertFalse(result.recovery_failed)
        self.assertEqual(before, s.driver.recovery_evidence())

    def test_lying_restore_detected_and_does_not_fall_through(self):
        def bad(drv, request):
            drv.delete_net_routing([request.protected[0]])
            return AutorouteResult(ok=False, reason="reject")
        s, code = self._session_with(bad)
        stage = NetStage(s, frozen=[code["N1"]], work_set=[code["N3"]])
        with patch.object(s.driver, "restore", return_value=True), self.assertRaisesRegex(RuntimeError, "restored geometry or connectivity differs"):
            stage._call("first", [NetRequest(code["N3"])], [])

    def test_protected_net_change_rolls_back(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.protected[0]])            # a router that moves what it must not
            return drv.kit_autoroute(request)
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N3"])], protected=[code["N1"], code["N2"]]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertIn("protected nets changed", res.reason)
        self.assertEqual(s._copper_signature(code.values()), before)
        self.assertEqual(res.nets[0].status, "failed")

    def test_exact_protected_track_width_and_submicron_motion(self):
        for change in (dict(width_mm=.19),dict(x1_mm=2.0000002),dict(layer="BOTTOM")):
            with self.subTest(change=change):
                def bad(drv,request):
                    drv.model.tracks[0]=replace(drv.model.tracks[0],**change)
                    drv._changed()
                    return AutorouteResult(ok=True)
                session,code=self._session_with(bad)
                before=session._copper_signature([code["N1"]])
                result=session.autoroute(AutorouteRequest([NetRequest(code["N3"])],protected=[code["N1"]]))
                self.assertFalse(result.ok)
                self.assertTrue(result.rolled_back,result.reason)
                self.assertIn("protected nets changed",result.reason)
                self.assertEqual(before,session._copper_signature([code["N1"]]))

    def test_protected_via_dimensions_and_physical_span(self):
        for change in (dict(diameter_mm=.61),dict(drill_mm=.31),dict(x_mm=2.0000002),dict(layers=["TOP","I1"])):
            with self.subTest(change=change):
                def bad(drv,request):
                    drv.model.vias[0]=replace(drv.model.vias[0],**change)
                    drv._changed()
                    return AutorouteResult(ok=True)
                session,code=self._session_with(bad)
                drv=session.driver
                drv.model.layer_names.insert(1,"I1")
                v=drv._adopt(ViaRec(2,2,.6,.3,["TOP","BOTTOM"],code["N1"],"test-via"))
                drv.model.vias.append(v)
                before=session._copper_signature([code["N1"]])
                result=session.autoroute(AutorouteRequest([NetRequest(code["N3"])],protected=[code["N1"]]))
                self.assertFalse(result.ok)
                self.assertTrue(result.rolled_back,result.reason)
                self.assertIn("protected nets changed",result.reason)
                self.assertEqual(before,session._copper_signature([code["N1"]]))

    def test_unobserved_protected_projection_refused_before_backend(self):
        session,code=self._session_with(lambda drv,request: AutorouteResult(ok=True))
        drv=session.driver
        drv.model.tracks[0]=replace(drv.model.tracks[0],width_mm=0)
        with patch.object(drv,"autoroute") as backend:
            result=session.autoroute(AutorouteRequest([NetRequest(code["N3"])],protected=[code["N1"]]))
            backend.assert_not_called()
        self.assertFalse(result.ok)
        self.assertIn("unobserved track",result.reason)

    def test_endpoint_and_span_orientation_not_a_change(self):
        session,code=self._session_with(lambda drv,request: AutorouteResult(ok=True))
        drv=session.driver
        drv.model.layer_names.insert(1,"I1")
        drv.model.vias.append(drv._adopt(ViaRec(2,2,.6,.3,["TOP","BOTTOM"],code["N1"],"v")))
        before=session._copper_signature([code["N1"]])
        t=drv.model.tracks[0]
        drv.model.tracks[0]=replace(t,x1_mm=t.x2_mm,y1_mm=t.y2_mm,x2_mm=t.x1_mm,y2_mm=t.y1_mm)
        drv.model.vias[0]=replace(drv.model.vias[0],layers=["BOTTOM","I1","TOP"])
        self.assertEqual(before,session._copper_signature([code["N1"]]))

    def test_worse_connectivity_rolls_back(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.nets[0].net_code])        # rips the net up and adds nothing
            return AutorouteResult(ok=True)
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertIn("worse connected", res.reason)
        self.assertEqual(s._copper_signature(code.values()), before)

    def test_engine_exception_is_a_failed_transaction(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.nets[0].net_code])
            raise RuntimeError("router crashed")
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])]))
        self.assertEqual((res.ok, res.rolled_back, "router crashed" in res.reason), (False, True, True))
        self.assertEqual(s._copper_signature(code.values()), before)


    def test_unknown_net_rejected_without_calling_backend_or_touching_board(self):
        n1 = self.code["N1"]
        before = self.s.driver.recovery_evidence()
        with patch.object(self.s.driver, "autoroute", wraps=self.s.driver.autoroute) as backend:
            res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1), NetRequest(999999)]))
            backend.assert_not_called()
        self.assertFalse(res.ok)
        self.assertFalse(res.rolled_back)
        self.assertIn("unknown net codes [999999]", res.reason)
        self.assertEqual(len(res.nets), 2)
        self.assertTrue(all(r.status != "routed" and r.status == "failed" for r in res.nets))
        bad = next(r for r in res.nets if r.net_code == 999999)
        self.assertEqual((bad.groups_before, bad.groups_after), (-1, -1))
        self.assertFalse(bad.already_connected or bad.newly_connected)
        self.assertEqual(self.s.driver.recovery_evidence(), before)
        self.assertEqual(self.s.tracks(n1), [])

    def test_known_net_missing_from_pad_groups_baseline_rejected(self):
        n1, n2 = self.code["N1"], self.code["N2"]
        real_groups = self.s.driver.pad_groups

        def omit_n2():
            out = real_groups()
            out.pop(n2, None)
            return out

        with patch.object(self.s.driver, "pad_groups", omit_n2):
            with patch.object(self.s.driver, "autoroute", wraps=self.s.driver.autoroute) as backend:
                res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1), NetRequest(n2)]))
                backend.assert_not_called()
        self.assertFalse(res.ok)
        self.assertFalse(res.rolled_back)
        self.assertIn("unobserved or empty baseline pad groups", res.reason)
        r2 = next(r for r in res.nets if r.net_code == n2)
        self.assertEqual((r2.groups_before, r2.groups_after, r2.status), (-1, -1, "failed"))
        self.assertEqual(self.s.tracks(n1), [])

    def test_missing_post_run_pad_group_measurement_rolls_back(self):
        n1 = self.code["N1"]
        real_groups = self.s.driver.pad_groups
        before = self.s.driver.recovery_evidence()
        seq = {"n": 0}

        def scripted():
            seq["n"] += 1
            out = real_groups()
            if seq["n"] == 2:  # post-run measurement drops N1; restore verification sees baseline again
                out.pop(n1, None)
            return out

        with patch.object(self.s.driver, "pad_groups", scripted):
            res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1)]))
        self.assertFalse(res.ok)
        self.assertTrue(res.rolled_back, res.reason)
        self.assertIn("missing or empty pad-group measurement", res.reason)
        self.assertEqual(res.nets[0].status, "failed")
        self.assertFalse(res.nets[0].newly_connected)
        self.assertEqual(self.s.driver.recovery_evidence(), before)

    def test_already_connected_and_newly_routed_reported_separately(self):
        n1, n2 = self.code["N1"], self.code["N2"]
        first = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1)]))
        self.assertTrue(first.ok, first.reason)
        self.assertEqual((first.nets[0].status, first.nets[0].newly_connected, first.nets[0].already_connected),
                         ("routed", True, False))
        tracks_after_first = len(self.s.tracks(n1))
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1), NetRequest(n2)]))
        self.assertTrue(res.ok, res.reason)
        r1, r2 = res.nets
        self.assertEqual((r1.status, r1.groups_before, r1.groups_after), ("already_connected", 1, 1))
        self.assertEqual((r1.already_connected, r1.newly_connected, r1.tracks_added, r1.vias_added), (True, False, 0, 0))
        self.assertEqual((r2.status, r2.groups_after), ("routed", 1))
        self.assertGreater(r2.groups_before, 1)
        self.assertEqual((r2.already_connected, r2.newly_connected), (False, True))
        self.assertGreaterEqual(r2.tracks_added, 1)
        self.assertEqual(len(self.s.tracks(n1)), tracks_after_first)

    def test_failed_transaction_on_already_connected_net_never_reports_routed_or_already(self):
        n1, n2 = self.code["N1"], self.code["N2"]
        self.s.select_net(n1)
        self.s.start_route(2, 2, "TOP")
        self.s.route_to(18, 2)
        self.s.end_net()
        self.assertEqual(self.s.pad_groups([n1])[n1], 1)
        before = self.s.driver.recovery_evidence()

        # protected N2 is modified underneath -> rollback must report failed, never already_connected/routed
        def bad_autoroute(drv, request):
            for t in list(drv.model.tracks):
                if t.net_code == n2:
                    drv.model.tracks.remove(t)
            drv._changed()
            return AutorouteResult(ok=True)

        with patch.object(self.s.driver, "autoroute", bad_autoroute):
            res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1)], protected=[n2]))
        self.assertFalse(res.ok)
        self.assertTrue(res.rolled_back, res.reason)
        self.assertEqual(res.nets[0].status, "failed")
        self.assertFalse(res.nets[0].already_connected or res.nets[0].newly_connected)
        self.assertEqual(self.s.driver.recovery_evidence(), before)


class TestEdgeJoinedLayers(unittest.TestCase):
    """Cross-layer XY coincidence without covering copper is not a joined edge."""

    def _board(self, via_layers):
        b = {"layers": ["TOP", "I1", "BOTTOM"], "bbox": [0, 0, 20, 20],
             "pads": [{"ref": "A", "pad": "1", "x": 2, "y": 2, "net": "N", "layers": ["TOP"]},
                      {"ref": "B", "pad": "1", "x": 18, "y": 2, "net": "N", "layers": ["BOTTOM"]}],
             "tracks": [{"net": "N", "layer": "TOP", "x1": 2, "y1": 2, "x2": 18, "y2": 2, "width": .2}],
             "vias": ([{"x": 18, "y": 2, "net": "N", "diameter": .6, "drill": .3, "layers": via_layers}]
                      if via_layers else [])}
        return b

    def _task(self, target_layer="BOTTOM"):
        return SimpleNamespace(
            source_anchors=[{"x_mm": 2, "y_mm": 2, "layers": ["TOP"]}],
            target_anchors=[{"x_mm": 18, "y_mm": 2, "layers": [target_layer]}],
            stages=[SimpleNamespace(layer=target_layer)])

    def test_cross_layer_same_xy_without_via_not_joined(self):
        s = BoardSession(SimDriver(self._board(None)))
        try:
            self.assertEqual(s.driver.pad_groups()[1], 2)
            t = self._task("BOTTOM")
            self.assertFalse(edge_joined(s, t))
            # hop executor shares the same layer-aware predicate
            ex = ScriptedDetailed.__new__(ScriptedDetailed)
            ex._call = lambda name, **kw: {"points": s.driver.connected_points(kw["x"], kw["y"], kw["layer"])}
            self.assertFalse(ex._edge_joined(t))
        finally:
            s.close()

    def test_through_via_covers_bottom_and_joins(self):
        s = BoardSession(SimDriver(self._board(["TOP", "I1", "BOTTOM"])))
        try:
            self.assertEqual(s.driver.pad_groups()[1], 1)
            self.assertTrue(edge_joined(s, self._task("BOTTOM")))
        finally:
            s.close()

    def test_blind_via_only_joins_layers_in_its_span(self):
        s = BoardSession(SimDriver(self._board(["TOP", "I1"])))
        try:
            self.assertFalse(edge_joined(s, self._task("BOTTOM")))
            self.assertTrue(edge_joined(s, self._task("I1")))
        finally:
            s.close()

    def test_top_only_target_covered_by_top_copper_still_joins(self):
        # Control: same-layer reachability is preserved when source and target layers match.
        b = self._board(None)
        b["pads"][1]["layers"] = ["TOP"]
        s = BoardSession(SimDriver(b))
        try:
            self.assertTrue(edge_joined(s, self._task("TOP")))
        finally:
            s.close()


class TestStageInTheLoop(unittest.TestCase):
    def test_stage_then_hops_on_sim(self):
        rc, rep, _err = run_bench(standard_sim_board(autoroute=True))
        ex = rep["execution"]
        self.assertEqual((rc, ex["routing"]["mode"], ex["routing"]["autoroute"], ex["routing"]["downgraded"]), (0, "auto", True, ""))
        self.assertEqual((len(ex["final"]["done"]), ex["final"]["failed"]), (4, []))
        self.assertEqual(ex["adapter_calls"].get("route_to", 0) + ex["adapter_calls"].get("finish", 0), 0)   # the router did it all
        self.assertEqual(ex["routing"]["stage"]["calls"], 1)
        self.assertEqual(len(ex["routing"]["stage"]["passes"][0]["edges_joined"]), 4)
        self.assertEqual((rep["summary"]["routing"]["calls"], rep["summary"]["score"]["clean_pass"]), (1, True))

    def test_hops_mode_ignores_the_router(self):
        rc, rep, _err = run_bench(standard_sim_board(autoroute=True), "--routing", "hops")
        ex = rep["execution"]
        self.assertEqual((rc, ex["routing"]["autoroute"], ex["routing"]["stage"]), (0, False, None))
        self.assertEqual(len(ex["final"]["done"]), 4)
        self.assertGreater(ex["adapter_calls"].get("finish", 0), 0)
        self.assertNotIn("autoroute", ex["adapter_calls"])

    def test_engines_without_autoroute_behave_as_before(self):
        _rc, auto, _ = run_bench(standard_sim_board())
        _rc, hops, _ = run_bench(standard_sim_board(), "--routing", "hops")
        for key in ("final", "budget", "adapter_calls"):
            self.assertEqual(auto["execution"][key], hops["execution"][key], key)
        self.assertEqual([t["outcome"] for t in auto["execution"]["tasks"]], [t["outcome"] for t in hops["execution"]["tasks"]])
        self.assertFalse(auto["execution"]["routing"]["autoroute"])

    def test_router_mode_without_capability_exits_2(self):
        rc, rep, err = run_bench(standard_sim_board(), "--routing", "router")
        self.assertEqual((rc, rep), (2, {}))
        self.assertIn("no autorouter", err)
        self.assertNotIn("Traceback", err)

    def test_rounds_cap_stops_retries(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [9, 1, 10, 3])])            # a fence nothing fits in: stays open
        stage = NetStage(s, frozen=[], work_set=list(code.values()), rounds=2)
        self.assertEqual(stage.run([t1])["edges_joined"], [])
        self.assertEqual(len(stage.retry([t1])), 1)
        self.assertEqual(stage.retry([t1]), [])                          # cap of 2 calls reached
        self.assertEqual(stage.report["calls"], 2)

    def test_one_retry_per_net_and_other_nets_keep_theirs(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [9, 1, 10, 3])])            # stays open whatever the router does
        t2 = task("e1", code["N2"], [("TOP", [9, 9, 10, 11])], (2, 10), (18, 10))
        stage = NetStage(s, frozen=[], work_set=list(code.values()))
        stage.run([t1, t2])
        self.assertEqual([len(stage.retry([t1])) for _ in range(4)], [1, 0, 0, 0])   # N1: one retry, then hops
        self.assertEqual(len(stage.retry([t2])), 1)                                   # N2 still has its own
        self.assertEqual([p["kind"] for p in stage.report["passes"]], ["first", "retry", "retry"])

    def test_retry_skips_joined_edges_and_protects_the_rest(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [1, 1, 19, 3])])
        stage = NetStage(s, frozen=[code["N2"]], work_set=list(code.values()))
        first = stage.run([t1, task("e1", code["N2"], [("TOP", [1, 9, 19, 11])], (2, 10), (18, 10))])
        self.assertEqual(first["edges_joined"], ["e0"])                   # the frozen net was left out
        self.assertEqual([r["net_code"] for r in first["nets"]], [code["N1"]])
        self.assertEqual(stage.retry([t1]), [])                          # already joined: no call

    def test_unavailable_router_downgrades_or_fails(self):
        class Driver(SimDriver):
            def capabilities(self):
                return frozenset(set(self.CAPABILITIES) | {"autoroute"})

            def autoroute(self, request):
                return AutorouteResult(ok=False, reason="unavailable: no router license")
        t1 = task("e0", 1, [("TOP", [1, 1, 19, 3])])
        stage = NetStage(BoardSession(Driver(standard_sim_board())), frozen=[], work_set=[1])
        stage.run([t1])
        self.assertEqual((stage.disabled, stage.retry([t1])), ("unavailable: no router license", []))
        strict = NetStage(BoardSession(Driver(standard_sim_board())), frozen=[], work_set=[1], strict=True)
        with self.assertRaisesRegex(RoutingUnavailable, "no router license"):
            strict.run([t1])


if __name__ == "__main__":
    unittest.main()
