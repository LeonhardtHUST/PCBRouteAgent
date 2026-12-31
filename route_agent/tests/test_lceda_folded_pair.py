"""Opposed projections, saved copper binding and the local folded two-port."""

import json
import math
import unittest
from importlib.util import find_spec
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from scripts import lceda_folded_pair as fold

PROFILE = dict(height_mm=.254, upper_mm=.09652, thickness_mm=.03429, ground_mm=.03429,
               dk=4.3, upper_dk=3.75, rho=1.724e-8, df=.02, mask_df=0.)
POINTS = [(0, 0), (10, 0), (12, 2), (12, 27), (14, 29), (38, 29), (40, 27), (40, 22), (28, 10)]


def segments(points=POINTS, width=3.1):
    return [dict(net=fold.channel.FAR[1], layer=27, width=width, x1=x, y1=y, x2=u, y2=v)
            for (x, y), (u, v) in pairwise(points)]


class Geometry(unittest.TestCase):
    def test_traverse_in_both_axes_and_keep_only_common_arms(self):
        for transform in (lambda x, y: [x, y], lambda x, y: [-y, -x], lambda x, y: [-x, y]):
            row = fold._dimensions(segments([transform(*p) for p in POINTS]))
            self.assertEqual(row["portsMil"], [transform(12, 22), transform(40, 22)])
            self.assertEqual(row["overlapMm"], 5*fold.MIL)
            self.assertAlmostEqual(row["gapMil"], 24.9)
            self.assertAlmostEqual(row["closureMm"], (24+4*math.sqrt(2))*fold.MIL)
            self.assertAlmostEqual(row["modelledMm"], (34+4*math.sqrt(2))*fold.MIL)

    def test_staggered_distal_end_stays_in_the_closure(self):
        points = POINTS.copy()
        points[6] = (40, 26)
        row = fold._dimensions(segments(points))
        self.assertEqual(row["overlapMm"], 4*fold.MIL)
        self.assertAlmostEqual(row["closureMm"], (1+24+math.sqrt(8)+math.sqrt(13))*fold.MIL)

    def test_reject_broken_projection_and_unknown_material(self):
        for edit in (dict(net="P"), dict(layer=26), dict(x1=13), dict(width=3.), dict(y2=math.nan)):
            lines = segments()
            lines[2].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                fold._dimensions(lines)
        for lines in (segments()[:-1], segments(width=28), segments([*POINTS[:7], (40, 30), POINTS[-1]]),
                      segments([*POINTS[:7], (41, 22), POINTS[-1]])):
            with self.assertRaises(ValueError):
                fold._dimensions(lines)
        for changes in ({"rho": None}, {"df": -1.}, {"upper_mm": math.inf}, {"dk": True}):
            with self.assertRaisesRegex(ValueError, "profile"):
                fold.solve(segments(), PROFILE | changes, [1e8])
        for freq in ([], [0], [1., 1.], [2., 1.], [math.nan]):
            with self.assertRaisesRegex(ValueError, "frequencies"):
                fold.solve(segments(), PROFILE, freq)

    def test_frozen_report_binds_the_actual_grid_and_ordered_ids(self):
        planned = segments([(x+1e-5, y+2e-5) for x, y in POINTS], width=3.0999606)
        actual = fold.terminal.editor_lines(planned)
        ids = [str(i) for i in range(8)]
        rows = {("LINE", k): dict(netName=r["net"], layerId=r["layer"], locked=False, width=r["width"],
                                  startX=r["x1"], startY=r["y1"], endX=r["x2"], endY=r["y2"])
                for k, r in zip(ids, actual)}
        raw, snapshot = b"board", b'{"source": "board"}'
        inputs = dict(pcb="pcb", board=fold.sha(raw), snapshot=fold.sha(snapshot))
        copper = [1, *range(15, 33), 2]
        order = [v for block in zip(copper, range(361, 381)) for v in block][:-1]
        report = dict(parent=dict(pcb="pcb"), request="q", verified="v", inputs=inputs, lineIds=ids,
                      projected=True, layerOrder=order, profiles={"27": PROFILE}, productAcceptance=None,
                      geometry=dict(opposedOverlapMil=5., minArmGapMil=24.9, referenceMarginMil=.1),
                      frequenciesHz=fold.terminal.FREQ.tolist())
        decision = dict(plan=dict(lines=planned)), dict(terminal=dict(nets=fold.channel.FAR))
        with (TemporaryDirectory() as tmp, patch.object(fold.terminal, "_bound", return_value=decision),
              patch.object(fold, "read", return_value=(raw, snapshot)),
              patch.object(fold.terminal.feedback, "_verified_lines", return_value=set(ids)),
              patch.object(fold.channel.geometry, "documents", return_value=("pcb", {"pcb": rows})),
              patch.object(fold.channel.geometry, "stackup", return_value=order),
              patch.object(fold.channel.fields, "section", return_value=PROFILE),
              patch.object(fold, "solve", return_value={}) as solve):
            path = Path(tmp)/"channel.json"

            def run(**changes):
                data = fold.encode(report | changes)
                path.write_bytes(data)
                return fold.simulate(Path(tmp), Path(tmp), path, fold.sha(data))

            self.assertEqual(run()["localOnlyHz"], [5e8, 1.5e9, 3e9])
            self.assertEqual(solve.call_args.args[:2], (actual, PROFILE))
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                fold.simulate(Path(tmp), Path(tmp), path, "stale")
            for changes in (dict(lineIds=ids[::-1]), dict(lineIds=ids[:-1]), dict(projected=False),
                            dict(profiles={"27": PROFILE | dict(dk=3.)}), dict(inputs=inputs | dict(snapshot="stale")),
                            dict(frequenciesHz=[1e7, 1e8]), dict(geometry=report["geometry"] | dict(opposedOverlapMil=9.))):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    run(**changes)
            self.assertEqual(solve.call_count, 1)


class Closure(unittest.TestCase):
    def test_far_ports_with_multiple_internal_reflections(self):
        pair = np.array([[[0., .5, 0., 0.], [.5, .2, 0., 0.], [0., 0., 0., .6], [0., 0., .6, .3]]])
        bridge = np.array([[[0., .4], [.4, 0.]]])
        result = fold._close(pair, bridge)
        self.assertAlmostEqual(result[0, 1, 0], .5*.4*.6/(1-.4**2*.2*.3))
        self.assertAlmostEqual(result[0, 0, 0], .5**2*.4**2*.3/(1-.4**2*.2*.3))

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_control_and_passivity_reject_a_wrong_connection_or_gain(self):
        mode = dict(L_H_m=2.5e-7, C_F_m=1e-10, filling=1., mask_filling=0.)
        args = [mode]*2, mode, dict(PROFILE, width_mm=.08), fold._dimensions(segments()), np.array([1e8])
        self.assertLess(fold._response(*args)["maxDeltaS"], 1e-10)
        wrong = np.array([[[0., .5], [.5, 0.]]])
        with patch.object(fold, "_close", return_value=wrong), self.assertRaisesRegex(ValueError, "closure"):
            fold._response(*args)
        with patch("skrf.network.connect") as connect, self.assertRaisesRegex(ValueError, "closure"):
            connect.return_value.s = wrong
            fold._response(*args)
        cascade = fold.channel.si._cascade
        gain = iter([1.2, 1.])
        with (patch.object(fold.channel.si, "_cascade", side_effect=lambda *a: cascade(*a)*next(gain)),
              self.assertRaisesRegex(ValueError, "active")):
            fold._response(*args)

    @unittest.skipUnless(all(find_spec(k) for k in ("triangle", "skfem", "skrf")), "benchmark solvers unavailable")
    def test_real_coupled_fields_agree_with_an_independent_port_connection(self):
        result = fold.solve(segments(), PROFILE, [20., 1.2e8, 3e9])
        self.assertIsNone(result["productAcceptance"])
        self.assertLess(result["checks"]["maxDelayDifferencePs"], .0003)
        for method in ("fem", "fd"):
            row = result[method]
            self.assertLess(row["odd"]["Z_ohm"], row["even"]["Z_ohm"])
            self.assertTrue(all(v < 0 for v in row["selfDelayCorrectionPs"]))
            self.assertGreater(row["maxDeltaS"], 1e-6)
            self.assertLess(row["checks"]["uncoupledMaxDeltaS"], 1e-10)
            self.assertLess(row["checks"]["skrfMaxDeltaS"], 1e-10)
            self.assertLessEqual(row["checks"]["maxSingular"], 1.000001)
            self.assertLess(row["checks"]["maxReciprocity"], 1e-8)
        json.dumps(result, allow_nan=False)
