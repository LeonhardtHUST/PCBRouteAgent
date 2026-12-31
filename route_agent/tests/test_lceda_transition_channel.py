"""BGA via-in-pad paths, coupled stripline and C77/C78 cascade checks."""

import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import numpy as np
from scipy.constants import c
from shapely import LineString, box

from scripts import lceda_transition_channel as channel


def fixture(i):
    x = 30.*i
    net = channel.FAR[i]
    pads = [dict(PrimitiveId=p, pin=p, X=x, Y=y, Layer=k, Pad=["RECT", 20., 20., 0], Rotation=0,
                 Net=net, Hole=None, SpecialPad=[]) for p, (k, y) in zip(channel.PINS[i], [(2, 40.), (1, -80.)])]
    vias = [dict(PrimitiveId=f"{i}-{k}", Net=net, X=x, Y=y, Diameter=18.,
                 unused=[l for l in range(15, 33) if l != 27]) for k, y in enumerate((0., -80.))]
    lines = [dict(id=f"line{i}-{k}", layer=k, xyMil=((x, y), (x, 0.)), widthMil=3., lengthMm=abs(y)*channel.MIL)
             for k, y in ((27, -80.), (2, 40.))]
    return dict(lines=lines, pads=pads, vias=vias, ratlines=0, pours=[])


class Contacts(unittest.TestCase):
    def test_reverse_line_order_and_clip_annuli_and_terminal(self):
        data = {n: fixture(i) for i, n in enumerate(channel.FAR)}
        paths = [channel.downstream(d, i) for i, d in enumerate(data.values())]
        self.assertEqual([[p["pin"] for p in d["ports"]] for d in paths], channel.PINS)
        self.assertEqual([v["Y"] for v in paths[0]["vias"]], [0., -80.])
        self.assertEqual([r[2][0].length for r in channel.traces(paths)], [40., 80.])
        lands = channel.si.regions(data, channel.FAR)
        self.assertEqual([r[2][0].length for r in channel.traces(paths, lands)], [21., 62.])
        lands["C77.1"] = lands["C78.1"]
        with self.assertRaisesRegex(ValueError, "clipping"):
            list(channel.traces(paths, lands))

    def test_reject_any_unverified_path_before_solving(self):
        for issue in ("ball", "annulus", "polarity", "open", "branch", "duplicate", "ratline", "offset", "pad", "layer"):
            net = fixture(0)
            if issue == "ball":
                net["pads"][1]["pin"] = "U9.AG39"
            elif issue == "annulus":
                net["vias"][1]["unused"].append(27)
            elif issue == "polarity":
                net["pads"][0]["Net"] = channel.FAR[1]
            elif issue == "open":
                net["lines"].pop()
            elif issue == "branch":
                net["lines"].append(dict(net["lines"][0], id="extra", xyMil=((0., 0.), (40., 0.))))
            elif issue == "duplicate":
                net["lines"].append(dict(net["lines"][0], id="extra", coincidentWith="line0-27"))
            elif issue == "ratline":
                net["ratlines"] = 1
            elif issue == "offset":
                net["vias"][0]["X"] = .1
            elif issue == "pad":
                net["pads"][1]["X"] += 2
            else:
                net["lines"][0]["layer"] = 26
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                channel.downstream(net, 0)

    def test_width_projection_requires_one_real_grid_value(self):
        paths = [channel.downstream(fixture(i), i) for i in (0, 1)]
        paths[0]["lines"][-1]["widthMil"] = 3.0999606
        other = paths[1]["lines"][-1]
        other["widthMil"] = 3.1
        self.assertEqual(list(channel.traces(paths))[-1][1], 3.1)
        for width in (3.0999607, 3.1001):
            other["widthMil"] = width
            with self.assertRaisesRegex(ValueError, "mixed downstream"):
                list(channel.traces(paths))

    def test_verified_graph_join_preserves_raw_disk_length(self):
        net = fixture(0)
        r = net["lines"][0]
        r.update(nodesMil=r["xyMil"], xyMil=((0., -80.00003), (0., 0.)), lengthMm=80.00003*channel.MIL)
        path = channel.downstream(net, 0)
        self.assertEqual(path["lines"][-1]["lengthMm"], 80.00003*channel.MIL)
        self.assertEqual(path["lines"][-1]["xyMil"][-1], (0., -80.))
        r["lengthMm"] = 80.*channel.MIL
        with self.assertRaisesRegex(ValueError, "off-centre"):
            channel.downstream(net, 0)

    def test_reference_void_at_edge_even_when_centre_is_covered(self):
        area = box(-10, -10, 110, 10) - box(50, 1, 60, 3)
        result = channel._projection(LineString([(0, 0), (100, 0)]), 4., area)
        self.assertEqual(result["centerGapMm"], 0.)
        self.assertGreater(result["fullWidthGapMm"], 10*channel.MIL)
        self.assertEqual(len(result["gaps"]), 1)

    def test_active_barrels_only_and_original_planar_lengths(self):
        data = {name: fixture(i) for pair in (channel.device.PAIR, channel.FAR) for i, name in enumerate(pair)}
        vias = [dict(leg=i, axialMm=d, stubMm=4.-d, layers=layers) for i in (0, 1)
                for d, layers in ((4., [1, 2]), (1.5, [2, 27]), (2.5, [27, 1]))]
        data[channel.FAR[0]]["lines"][0]["lengthMm"] += .2
        result = channel.lengths(data, vias)
        self.assertEqual(result["total"]["axialMm"], [8., 8.])
        self.assertAlmostEqual(result["total"]["pMinusNMm"], .2)
        self.assertAlmostEqual(result["far"]["pathMm"][1], 4.+120*channel.MIL)

    def test_repour_rejects_stale_hash_session_and_diagnostics(self):
        info = dict(board="new", pcb="pcb")
        sessions = [dict(session=i) for i in (1, 2)]
        request = dict(board="old", pcb="pcb", returnVia="via")
        report = dict(saved="new", original="old", clean=True, layers=20, sessions=sessions, rebuilt=89,
                      returnVia=dict(review="via", id="G1"), reopened=dict(drc=0, ratlines=0))
        records = {"repour.json": report, "request.json": request, "save-intent.json": sessions[0],
                   "reopened-intent.json": sessions[1]}
        with patch.object(channel, "read", side_effect=lambda path: records[path.name]):
            self.assertEqual(channel._repour(Path(), info), report)
            binding = dict(request, viaId="G1", rebuilt=89)
            self.assertEqual(channel._repour(Path(), info, binding), report)
            for change in (dict(viaId="G2"), dict(rebuilt=88), dict(board="other")):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "verified repour"):
                    channel._repour(Path(), info, binding | change)
            for change in (dict(saved="old"), dict(original="new"), dict(clean=False), dict(sessions=sessions[::-1]),
                           dict(layers=19), dict(returnVia=dict(review="other")), dict(reopened=dict(ratlines=1, drc=0))):
                with self.subTest(change=change), patch.dict(report, change), self.assertRaisesRegex(ValueError, "repour"):
                    channel._repour(Path(), info)


class Modes(unittest.TestCase):
    def test_homogeneous_odd_even_delay_and_impedance(self):
        modes = channel.strip(3., 8., 10., 4., 1.35, 4., 4., "fd", False)
        self.assertLess(modes[0]["Z_ohm"], modes[1]["Z_ohm"])
        for mode in modes:
            self.assertAlmostEqual(mode["delay_ps_mm"], 2e9/c)
        with self.assertRaisesRegex(ValueError, "invalid coupled"):
            channel.strip(3., 3., 10., 4., 1., 4., 4., "fd", False)

    @unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "benchmark FEM unavailable")
    def test_asymmetric_inner_layer_overlap_and_isolated_lengths(self):
        profile = dict(thickness_mm=.035, height_mm=.254, upper_mm=.09652, dk=4.3, upper_dk=3.75, ground_mm=.035,
                       rho=1.724e-8, df=.02, mask_df=0.)
        tracks = [(27, 3.1, [LineString([(0, 0), (0, 103)]), LineString([(8, 0), (8, 100)])])]
        result, s = channel.solve(tracks, {27: profile}, np.array([20., 1e7, 1e8]))
        self.assertLess(result["checks"]["fieldRelative"], .005)
        self.assertAlmostEqual(result["layers"][27]["coupledMm"], 100*channel.MIL)
        self.assertAlmostEqual(result["pMinusNMm"], 3*channel.MIL)
        self.assertGreater(result["pMinusNPs"], 0.)
        self.assertLess(result["sections"][0]["zDiffOhm"], 2*result["sections"][1]["isolatedOhm"])
        self.assertGreater(abs(s[-1, 3, 0]), 1e-6)

    def test_nonzero_internal_reflections(self):
        a, b = np.array([[[.1, .5], [.5, -.2]]]), np.array([[[.4, .3], [.3, -.1]]])
        result = channel.cascade(np.kron(np.eye(2), a), np.kron(np.eye(2), b))
        self.assertAlmostEqual(result[0, 1, 0], .5*.3/(1+.2*.4))
        self.assertAlmostEqual(result[0, 0, 0], .1+.5**2*.4/(1+.2*.4))
        self.assertEqual(result[0, 3, 0], 0.)
        with self.assertRaisesRegex(ValueError, "four-ports"):
            channel.cascade(np.zeros((1, 5, 5)), np.zeros((1, 5, 5)))

    def test_numerical_disagreement_is_not_a_channel_result(self):
        tracks = [(27, 3., [LineString([(0, 0), (0, 40)]), LineString([(8, 0), (8, 40)])])]
        mode = dict(L_H_m=2.5e-7, C_F_m=1e-10, delay_ps_mm=5., Z_ohm=50., filling=1., mask_filling=0.)
        profile = dict(thickness_mm=.035, height_mm=.1, ground_mm=.035, rho=1.724e-8, df=.02, mask_df=0.)

        def inconsistent(key, profile, method, fine):
            return [dict(mode, Z_ohm=50. if method == "fd" else 55.), mode]

        with patch.object(channel, "_modes", inconsistent), self.assertRaisesRegex(ValueError, "unresolved field"):
            channel.solve(tracks, {27: profile}, np.array([1e7]))

    def test_signed_phase_skew_under_differential_drive(self):
        f = np.array([1e7, 1e8])
        p = np.exp(-2j*np.pi*f*13e-12)
        s = np.zeros((len(f), 4, 4), dtype=complex)
        s[:, 1, 0], s[:, 3, 0] = (p+1)/2, (p-1)/2
        np.testing.assert_allclose(channel.phase_skew(s, f), 13.)
        s[:, 3, 0] *= -1
        np.testing.assert_allclose(channel.phase_skew(s, f), -13.)
        with self.assertRaisesRegex(ValueError, "frequencies"):
            channel.solve([], {}, f[::-1])

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_mixed_unequal_reflections_cross_check_and_extrapolation(self):
        freq = np.array([20., 1e7, 1e8, 120e6])
        near = np.tile(np.eye(4)[[1, 0, 3, 2]], (4, 1, 1))*.6+0j
        far = near.copy()
        near[:, 0, 3] = near[:, 3, 0] = .2j
        far[:, 0, 0], far[:, 2, 2] = .1j, -.1
        model = freq, np.array([.1-8e4j, .1-.1j, .1+.3j, .1+.4j]), 0.
        result = channel.embed(near, far, model, freq)
        self.assertLess(result["checks"]["maxDeltaMixedS"], 1e-10)
        self.assertGreater(result["scd21Abs"][-1], .1)
        with self.assertRaisesRegex(ValueError, "out-of-band"):
            channel.embed(near, far, model, freq+1)
        with self.assertRaisesRegex(ValueError, "active"):
            channel.embed(near*2, far, model, freq)
