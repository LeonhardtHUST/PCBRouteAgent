"""Synthetic reference cuts, protected records and quasi-static single-ended fields."""

import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from shapely import LineString, box

from scripts import lceda_gap_section as gap
from scripts.lceda_microstrip import solve


class GapSectionTests(unittest.TestCase):
    profile = dict(height_mm=.1, thickness_mm=.035, mask_mm=.01, ground_mm=.017, dk=3.75,
                   lower_dk=3.7, mask_dk=3.5)

    def test_worst_cut_in_each_gap_retains_far_copper(self):
        plane = box(-20, -5, 20, 100).difference(box(1, 20, 7, 25)).difference(box(-7, 60, -1.5, 70))
        old = dict(startX=0, endX=0, startY=0, endY=95, width=4)
        before = LineString([(0, 0), (0, 95)])
        after = LineString([(0, 0), (-2, 10), (-2, 30), (2, 50), (2, 80), (0, 95)])
        rows = gap.sections(old, (before, plane), (after, plane), 10)
        self.assertEqual([r["yMil"] for r in rows], [22.5, 65.])
        self.assertTrue(all(len(r["before"]["stripsMm"]) == 2 for r in rows))
        self.assertEqual([r["after"]["xMil"] for r in rows], [-2, 2])
        for key, edge in (("before", 1.), ("after", 3.)):
            self.assertAlmostEqual(rows[0][key]["stripsMm"][0][1], edge*gap.MIL)
        with self.assertRaisesRegex(ValueError, "missing centre"):
            gap.sections(old, (before, plane), (after, plane.difference(box(-3, 10, -1, 30))), 10)
        with self.assertRaisesRegex(ValueError, "no full-width"):
            gap.sections(old, (before, plane.envelope), (after, plane), 10)

    def test_unbound_or_unsaved_copies_rejected_before_solving(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"project/pcb").mkdir(parents=True)
            (root/"project/pcb/board.epcb2").write_bytes(b"test")
            (root/"evidence").mkdir()
            (root/"evidence/reopened.json").write_text("{}")
            (root/"evidence/disk.json").write_text('{"explicit": false}')
            with self.assertRaisesRegex(ValueError, "unbound baseline"):
                gap.load(root, {"board": "wrong"}, {}, True)
            with self.assertRaisesRegex(ValueError, "stale save"):
                gap.load(root, {}, {}, False)

    def test_protected_records_and_replacement_match(self):
        line = dict(netName="S", layerId=1, width=3, startX=0, startY=0, endX=0, endY=40, locked=False)
        base = {("LINE", "old"): line, ("VIA", "v"): {"locked": True}, ("POURED", "p"): {"id": "first"}}
        changed = {("LINE", "new"): line, ("VIA", "v"): {"locked": True}, ("POURED", "p"): {"id": "repour"}}
        spec = dict(net="S", layer=1, width=3, x1=0, y1=0, x2=0, y2=40)
        request = dict(changes=dict(removeLines=["old"], removeVias=[], moves={}, drills={}),
                       plan=dict(lines=[spec], vias=[], unit="mil"))
        self.assertEqual(gap.protected(base, changed, request, dict(net="S")), line)
        for key, value in ((("LINE", "new"), dict(line, width=5)), (("VIA", "v"), dict(locked=False)),
                           (("LINE", "extra"), line)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                gap.protected(base, changed | {key: value}, request, dict(net="S"))

    def test_ideal_plane_vacuum_mirror_and_offset(self):
        def field(strips, **kwargs):
            return gap.solve(self.profile | kwargs, .08, strips, 24, 4)

        ideal = field([(-2.4, 2.4)])
        edge = field([(-3., .03)])
        shifted = field([(-3., .06)])
        self.assertGreater(edge["Z_ohm"], shifted["Z_ohm"])
        self.assertGreater(shifted["Z_ohm"], ideal["Z_ohm"])
        self.assertAlmostEqual(edge["Z_ohm"], field([(-.03, 3.)])["Z_ohm"], places=6)
        vacuum = field([(-3., .03)], dk=1., lower_dk=1., mask_dk=1.)
        self.assertAlmostEqual(vacuum["Z_ohm"]*vacuum["C_F_m"]*gap.c, 1.)
        with self.assertRaisesRegex(ValueError, "no valid reference"):
            field([(4., 5.)])
        with self.assertRaisesRegex(ValueError, "invalid dielectric"):
            field([(-3., 3.)], lower_dk=0.)

    @unittest.skipUnless(find_spec("skfem") and find_spec("triangle"), "benchmark field solvers")
    def test_full_plane_matches_independent_fem(self):
        profile = {k: v for k, v in self.profile.items() if k not in ("ground_mm", "lower_dk")}
        fem = solve(.08, **profile, method="fem", fine=True)
        fd = gap.solve(self.profile, .08, [(-20., 20.)], 48, 6)
        self.assertLess(abs(fd["Z_ohm"]/fem["Z_ohm"] - 1), .003)
