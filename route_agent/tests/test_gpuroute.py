"""Solver-independent gates plus the real BoardSession transaction, exercised on a test board."""
import fnmatch
import unittest
from collections import Counter
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from route_agent.core.registry import get_engine, resolve_engine
from route_agent.core.session import BoardSession
from route_agent.core.types import AutorouteRequest, AutorouteResult, NetRequest, Violation
from route_agent.engines.gpuroute.candidate import check_saved_delta, literal, nm, proposals, records
from route_agent.engines.gpuroute.replay import execute
from route_agent.engines.sim.driver import SimDriver
from route_agent.loop.netstage import NetStage, net_requests
from route_agent.testing.conformance import standard_sim_board
from route_agent.tests.test_netstage import task


def solution(name="N1", layer="TOP", a=(2, 2), b=(18, 2)):
    return {"format": "gpuroute-solution", "version": 1, "tracks": [dict(net_name=name, a=a, b=b, width=.2, layer=layer)],
            "vias": [], "unrouted": [], "conflicts": {}}


class TestGates(unittest.TestCase):
    def test_explicit_registry_only(self):
        self.assertEqual(get_engine("gpuroute").name, "gpuroute")
        self.assertEqual(resolve_engine("x.kicad_pcb"), "kicad")

    def test_net_selector_literal(self):
        for text in ("BUS[0]", "a[!*]?", "-V*", "brack]et", "x[[]", "?"):
            self.assertTrue(fnmatch.fnmatchcase(text, literal(text)))
        self.assertFalse(fnmatch.fnmatchcase("BUS0", literal("BUS[0]")))
        self.assertFalse(fnmatch.fnmatchcase("-V123", literal("-V*")))

    def test_width_not_center_line(self):
        self.assertEqual(len(proposals(solution(), "N1", "TOP", (1.9, 1.9, 18.1, 2.1))), 1)
        with self.assertRaisesRegex(ValueError, "envelope"):
            proposals(solution(), "N1", "TOP", (1.9, 1.900001, 18.1, 2.1))

    def test_unknown_or_unsupported_output(self):
        for d in ({"extra": None}, {"vias": [{}]}, {"unrouted": [{}]}, {"pin_swaps": []}, {"conflicts": {"N1": 1}},
                  {"version": True}, {"tracks": [{**solution()["tracks"][0], "arc": True}]},
                  {"tracks": solution(name="N2")["tracks"]}, {"tracks": solution(layer="INNER")["tracks"]}):
            with self.subTest(d=d), self.assertRaises(ValueError):
                proposals(solution() | d, "N1", "TOP", None)
        for v in (float("inf"), float("nan"), True, 0.0000001):
            with self.subTest(v=v), self.assertRaises(ValueError):
                nm(v)

    def test_sub_nm_digits_never_round_onto_grid(self):
        for value in ("1.00000000000000000000000000000001", "1e-10000000", "-100000.000000000000000000000001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                proposals(solution(a=(Decimal(value), 2)), "N1", "TOP", None)
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(nm("-3.12112300"), -3121123)
            self.assertEqual(nm("0e999999"), 0)

    def test_whole_saved_board_delta(self):
        base = '(kicad_pcb (version 1) (footprint "USB (locked)" (property "quoted" "a ; b")))'
        added = '(segment (start 2 2) (end 18 2) (width .2) (layer "TOP") (net "N1") (uuid "a"))'
        expected = proposals(solution(), "N1", "TOP", None)
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/"board.kicad_pcb"
            p.write_text(base)
            before = records(p)
            def check(delta):
                p.write_text(base[:-1] + delta + ")")
                check_saved_delta(before, records(p), "N1", 1, expected)
            check(added)
            with self.assertRaisesRegex(ValueError, "net in stored"):
                check(added.replace('"N1"', "1"))  # integer ID without a file-level mapping is not evidence
            p.write_text(base[:-1] + '(net 1 "KEEP") (net 2 "N1"))')
            conflicting = records(p)
            p.write_text(p.read_text()[:-1] + added.replace('"N1"', "1") + ")")
            with self.assertRaisesRegex(ValueError, "net in stored"):
                check_saved_delta(conflicting, records(p), "N1", 1, expected)
            for change in (added*2, added.replace(".2)", ".19)"), added.replace('"N1"', "2"), '(via (at 2 2))', added.replace("(uuid", "(locked yes) (uuid")):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    check(change)
            p.write_text(base.replace("locked", "unlocked"))
            with self.assertRaisesRegex(ValueError, "pre-existing"):
                check_saved_delta(before, records(p), "N1", 1, [])
            with self.assertRaises(ValueError):
                check_saved_delta(before, Counter(), "N1", 1, [])


class ReplayStandIn(SimDriver):
    """Synthetic KiCad serializer only; this is NOT the PNS native binding."""
    _project_path, _board_path, backend = "", "input.kicad_pcb", "cpu"

    def __init__(self, make_solution):
        super().__init__(standard_sim_board(autoroute=True))
        self._board_path = "input.kicad_pcb"
        self.make_solution = make_solution

    def set_track_width(self, width_mm):
        if not self.is_routing():
            raise RuntimeError("PNS imports the net class at route start")
        super().set_track_width(width_mm)

    def save(self, target):
        text = "(kicad_pcb (version 1) (footprint keep)" + "".join(f'(net {c} "{n}")' for c, n in self.nets().items())
        for t in self.tracks():
            text += f'(segment (start {t.x1_mm} {t.y1_mm}) (end {t.x2_mm} {t.y2_mm}) (layer "{t.layer}") (net {t.net_code}) (width {t.width_mm}))'
        Path(target).write_text(text + ")")

    def autoroute(self, request):
        execute(self, request, self.make_solution)
        return AutorouteResult(ok=True)


class TestSession(unittest.TestCase):
    def setUp(self):
        self.driver = ReplayStandIn(lambda b, n, l, ls, backend, until: solution(n, l))
        self.session = BoardSession(self.driver)
        self.addCleanup(self.session.close)
        self.codes = {v:k for k, v in self.driver.nets().items()}
        self.request = AutorouteRequest([NetRequest(self.codes["N1"], [1, 1, 19, 3], ["TOP"])], [self.codes["N2"]])

    def test_transaction_and_old_checkpoint(self):
        h = self.driver.checkpoint()
        result = self.session.autoroute(self.request)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(self.driver.pad_groups()[self.codes["N1"]], 1)
        self.assertEqual(len(self.driver.tracks()), 1)
        self.assertTrue(self.driver.restore(h))
        self.assertEqual(self.driver.tracks(), [])
        self.driver.release_checkpoint(h)

    def test_hard_corridor_not_flattened(self):
        tasks = [task("A", self.codes["N1"], [("TOP", [1, 1, 19, 3])])]
        tasks[0].stages[0].soft = False
        self.request.nets = net_requests(tasks)
        with patch.object(self.driver, "make_solution") as solver:
            result = self.session.autoroute(self.request)
            self.assertIn("hard stage corridor", result.reason)
            solver.assert_not_called()

    def test_protected_rejected_before_solve(self):
        self.request.protected.append(self.codes["N1"])
        with patch.object(self.driver, "make_solution") as solver:
            self.assertTrue(self.session.autoroute(self.request).rolled_back)
            solver.assert_not_called()

    def test_new_drc_restores(self):
        with patch.object(self.driver, "run_drc", side_effect=[[], [Violation("clearance")]]):
            result = self.session.autoroute(self.request)
        self.assertTrue(result.rolled_back, result.reason)
        self.assertIn("DRC", result.reason)
        self.assertEqual(self.driver.tracks(), [])

    def test_fatal_if_rollback_fails(self):
        stage = NetStage(self.session, frozen=[], work_set=[self.codes["N1"]])
        with patch.object(self.driver, "make_solution", side_effect=TimeoutError("budget")), patch.object(self.driver, "restore", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "discard working copy"):
                stage._call("first", self.request.nets, [])

    def test_later_net_fails_whole_batch(self):
        self.request.nets.append(NetRequest(self.codes["N3"], None, ["TOP"]))
        result = self.session.autoroute(self.request)
        self.assertTrue(result.rolled_back, result.reason)
        self.assertEqual(self.driver.tracks(), [])


if __name__ == "__main__":
    unittest.main()
