"""Closed-form checks and synthetic via pairs over actual cutouts."""

import math
import shutil
import subprocess
import unittest
from unittest.mock import patch

import numpy as np
from scipy.constants import epsilon_0, mu_0
from shapely import Point, box, union_all

from scripts import lceda_return as local
from scripts import lceda_return_peec as peec


def fixture():
    def via(name, x, y):
        return dict(PrimitiveId=name, X=x, Y=y, diskDrillMil=8, Diameter=14, unused=[])

    def path(net, x):
        lines = [dict(id=net+str(k), widthMil=5., xyMil=((x, y), (x, 0)), layer=k) for k, y in [(1, -20), (2, 20)]]
        pads = [dict(PrimitiveId=net+str(k), X=x, Y=y, pin=f"U{k}.{net}", Layer=k, SpecialPad=[], Pad=["ELLIPSE", 12, 12],
                     Hole=None, Rotation=0) for k, y in [(1, -20), (2, 20)]]
        return dict(ratlines=0, pours=[], vias=[via(net, x, 0)], lines=lines, pads=pads)

    order = [1, 361, 15, 362, 16, 363, 2]
    stack = {k: dict(thickness=4. if k >= 361 else 1., permittivity=4.) for k in order}
    data = dict(a=path("a", -15.), b=path("b", 15.), g=dict(vias=[via("left", -35., 0.), via("right", 35., 0.)], ratlines=0))
    plane = box(-80, -80, 80, 80) - union_all([Point(x, 0).buffer(10) for x in (-15, 15)])
    return data, stack, order, ["a", "b"], "g", {15: plane, 16: plane}


def model(args):
    data, stack, order, pair, ground, region = args
    paths, region, connections = local.window(data, pair, ground, region, .8)
    return local.discretize(paths, region, connections, stack, order, 20, .26)


class PartialElements(unittest.TestCase):
    def test_high_aspect_self_and_parallel_neighbour(self):
        # The original 4-point rule gave 139.387 pH instead of 130.992 pH
        # on this sheet edge. Independently integrate both coordinates.
        mesh = peec.Mesh()
        length, width, thickness = .284833333e-3, .0825e-3, .017272e-3
        for y in (0., 3e-5):
            a = mesh.node((0., y, 0.), 1e-5)
            b = mesh.node((length, y, 0.), 1e-5)
            mesh.edge(a, b, width, thickness)
        _, inductance = peec.partial(mesh, 4.)
        self.assertAlmostEqual(inductance[0, 0]*1e12, 130.992, places=3)
        knots, weights = np.polynomial.legendre.leggauss(96)
        scale = 2*mesh.spread[0]
        for k, y in enumerate((0., 3e-5)):
            distance = np.hypot(np.subtract.outer(knots, knots)*length/2, y)
            kernel = np.vectorize(lambda r: math.erf(r/scale)/r if r else 2/(math.sqrt(math.pi)*scale))(distance)
            expected = (length/2)**2 * mu_0/(4*np.pi) * (weights @ kernel @ weights)
            self.assertAlmostEqual(inductance[0, k]/expected, 1., places=9)

    def test_sheet_edge_width_limited_by_narrow_bridge(self):
        resistances = []
        for width in (.1, 2.):
            args = fixture()
            args[-1][15] -= box(-100, -17, -15-width/2, -16)
            args[-1][15] -= box(-15+width/2, -17, 100, -16)
            mesh = model(args)
            mesh.topology()
            xyz = np.array(mesh.xyz)/local.MIL
            bridge, = [i for i, (a, b) in enumerate(mesh.edges)
                       if abs(xyz[a, 2]-5.5) < 1e-8 and xyz[a, 1] < -17 and xyz[b, 1] > -16]
            self.assertAlmostEqual(mesh.width[bridge]/local.MIL, width)
            resistances.append(peec.resistance(mesh, 0.)[bridge])
        self.assertAlmostEqual(resistances[0]/resistances[1], 20.)

    def test_parallel_neumann_integral_and_opposite_orientation(self):
        mesh = peec.Mesh()
        for y in (0., .001):
            a = mesh.node((0, y, 0), .00005)
            b = mesh.node((.001, y, 0), .00005)
            mesh.edge(a, b, .0001, .000035)
        expected = mu_0/(2*np.pi)*.001*(math.asinh(1.)-math.sqrt(2.)+1)
        p, l = peec.partial(mesh, 4.)
        self.assertAlmostEqual(l[0, 1]/expected, 1., places=5)
        self.assertAlmostEqual(p[0, 2]*4*np.pi*epsilon_0*4*.001, 1.)
        mesh.edges[1] = mesh.edges[1][::-1]
        p2, l2 = peec.partial(mesh, 2.)
        self.assertAlmostEqual(l2[0, 1]/expected, -1., places=5)
        np.testing.assert_allclose(p2, 2*p)
        self.assertGreater(np.linalg.eigvalsh(l).min(), 0)

    def test_shell_resistance_and_coupled_ports(self):
        mesh = model(fixture())
        wall = 20e-6
        area = np.pi*wall*(8*local.MIL-wall)
        r = peec.resistance(mesh, 0)[mesh.vias["a"]].sum()
        self.assertAlmostEqual(r, 1.724e-8 * (15*local.MIL) / area)
        (s, current, checks), = peec.solve(mesh, 4., [1e8])
        for k, limit in local.LIMITS.items():
            self.assertLess(checks[k], limit, k)
        self.assertGreater(abs(s[1, 0]), .98)
        self.assertGreater(abs(s[2, 0]), 1e-6)
        self.assertGreater(abs(s[3, 0]), 1e-6)
        # Mirrored lines and planes have identical forward responses.
        self.assertAlmostEqual(abs(s[1, 0]-s[3, 2]), 0., places=8)
        left, right = [current[mesh.vias[k][0], 0] for k in ("left", "right")]
        self.assertGreater(abs(left), abs(right))
        self.assertAlmostEqual((left + right).real, -.02, places=4)
        mesh.ports[0] = mesh.ports[0][::-1]
        with self.assertRaisesRegex(ValueError, "return"):
            mesh.topology()

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_ngspice_mutual_inductors_and_maxwell_capacitance(self):
        # Two signal barrels and two coupled return paths. Give ngspice
        # individual elements, with a resistive DC reference for its OP.
        mesh = peec.Mesh()
        for x in (-.0003, .0003):
            for z in (0., .0006, .0001, .0005):
                mesh.node((x, .0003 if z in (.0001, .0005) else 0., z), .00003)
        mesh.ports = [(0, 2), (1, 3), (4, 6), (5, 7)]
        for a, b in ((0, 1), (4, 5), (2, 3), (6, 7), (2, 6), (7, 3)):
            mesh.edge(a, b, .0001, .00002)
        p, l = peec.partial(mesh, 4.)
        cap = np.linalg.inv(p)
        deck = ["* coupled conductors", "Rdc n2 0 1e12", "Itest n2 n0 DC 0 AC 0.04"]
        for k, (a, b) in enumerate(mesh.ports):
            deck.append(f"Rp{k} n{a} n{b} 50")
        for i, row in enumerate(cap):
            deck.append(f"Cs{i} n{i} 0 {sum(row)}")
            for j in range(i):
                deck.append(f"C{i}_{j} n{i} n{j} {-row[j]}")
        for i, ((a, b), r) in enumerate(zip(mesh.edges, peec.resistance(mesh, 1e8))):
            deck.extend([f"R{i} n{a} t{i} {r}", f"L{i} t{i} n{b} {l[i,i]}"])
            for j in range(i):
                if l[i, j]:
                    deck.append(f"K{i}_{j} L{i} L{j} {l[i,j]/math.sqrt(l[i,i]*l[j,j])}")
        deck.extend([".control", "set numdgt=16", "ac lin 1 1e8 1e8"])
        deck.extend(f"print v(n{a},n{b})" for a, b in mesh.ports)
        deck.extend(["quit", ".endc", ".end"])
        result = subprocess.run(["ngspice", "-n", "-b"], input="\n".join(deck)+"\n", text=True, capture_output=True, check=True)
        volts = [complex(*map(float, s.split("=")[1].split(","))) for s in result.stdout.splitlines() if s.startswith("v(")]
        (response, _, _), = peec.solve(mesh, 4., [1e8])
        np.testing.assert_allclose(volts, response[:, 0]+np.eye(4)[0], atol=1e-9)

    def test_refinement_is_not_a_repeated_mesh_or_product_acceptance(self):
        args = fixture()
        with patch.object(local, "PITCH_MM", [.48, .48, .48]):
            result, arrays = local.analyze(*args, 20, .8)
        self.assertTrue(result["algebraAgreement"])
        self.assertFalse(result["refinementAgreement"])
        self.assertEqual(result["meshes"][-1]["maxDeltaS"], 0)
        self.assertEqual(arrays["s"].shape, (3, 4, 4))
        self.assertLess(max(result["scd21Abs"]), 1e-8)
        np.testing.assert_allclose(result["nearAbsS"], abs(arrays["s"][:, 2, 0]))

    def test_all_pitches_preserves_default_early_stop_and_complex_waves(self):
        args = fixture()
        default, last = local.analyze(*args, 20, .7)
        full, arrays = local.analyze(*args, 20, .7, all_pitches=True)
        self.assertEqual(len(default["meshes"]), 3)
        self.assertTrue(default["refinementAgreement"])
        self.assertNotIn("meshS", last)
        self.assertEqual([m["pitchMm"] for m in full["meshes"]], local.PITCH_MM)
        self.assertEqual(arrays["meshS"].shape, (4, 3, 4, 4))
        np.testing.assert_allclose(arrays["meshS"][2], last["s"], atol=1e-10, rtol=1e-10)
        np.testing.assert_array_equal(arrays["meshS"][-1], arrays["s"])
        for a, b, row in zip(arrays["meshS"], arrays["meshS"][1:], full["meshes"][1:]):
            self.assertEqual(local.differences(b, a, False)["maxDeltaScd21"], row["maxDeltaScd21"])

    def test_sheet_anchor_matches_via_grid_without_connecting_planes(self):
        data, stack, order, pair, ground, planes = fixture()
        paths, region, returns = local.window(data, pair, ground, planes, .8)
        added = dict(returns[0], PrimitiveId="extra", X=0., Y=12.)
        with patch.object(local, "PITCH_MM", [.48]):
            report, mesh = local.analyze(data, stack, order, pair, ground, planes, 20, .8,
                                         reference_anchors_mil=[(0., 12.)])
        actual = local.discretize(paths, region, [*returns, added], stack, order, 20, .48)
        self.assertEqual(report["returnVias"], returns)
        self.assertNotIn("extra", mesh["viaIds"])
        self.assertIn("extra", actual.vias)
        self.assertEqual(mesh["ports"], actual.ports)
        np.testing.assert_array_equal(mesh["xyzM"], actual.xyz)
        self.assertEqual(mesh["edges"], [edge for i, edge in enumerate(actual.edges) if i not in actual.vias["extra"]])
        for xy in [(0.,), (float("nan"), 0.), (60., 0.), (-15., 0.)]:
            with self.subTest(xy=xy), self.assertRaisesRegex(ValueError, "reference anchor"):
                local.discretize(paths, region, returns, stack, order, 20, .48, reference_anchors_mil=[xy])
        data[ground]["vias"] = []
        with self.assertRaisesRegex(ValueError, "no return via"):
            local.analyze(data, stack, order, pair, ground, planes, 20, .8, reference_anchors_mil=[(0., 12.)])

    def test_complex_delta_and_cross_pair_semantics(self):
        s = np.zeros((1, 4, 4), complex)
        s[0, 2, 0], s[0, 3, 0] = .02j, -.01
        difference = local.differences(s, -s, False)
        self.assertAlmostEqual(difference["maxDeltaNear"], .04)
        self.assertAlmostEqual(difference["maxDeltaFar"], .02)
        self.assertAlmostEqual(difference["maxDeltaScd21"], .01)
        self.assertAlmostEqual(difference["maxDeltaMixedS"], .02)
        with patch.object(local, "PITCH_MM", [.48]):
            result, arrays = local.analyze(*fixture(), 20, .8, cross=True)
        self.assertEqual(result["coupling"], "cross-pair single-ended")
        self.assertNotIn("scd21Abs", result)
        self.assertNotIn("mixed", arrays)
        self.assertNotIn("maxAbsMixedS", result["meshes"][0]["checks"][0])
        self.assertIn("maxAbsCoupling", result["meshes"][0]["checks"][0])

    def test_via_coordinate_roundoff_and_displaced_trace(self):
        args = fixture()
        line = args[0]["a"]["lines"][1]
        line["xyMil"] = ((-15., 20), (-15.+1e-12, 0))
        model(args).topology()
        line["xyMil"] = ((-15., 20), (-15.+.05, 0))
        with self.assertRaisesRegex(ValueError, "off-centre"):
            model(args)

    def test_rounded_opposite_port_uses_one_reference_grid_axis(self):
        args = fixture()
        data, _, _, pair, ground, planes = args
        end = data["a"]["lines"][1]
        end["xyMil"] = ((-15.0000472, 20.), (-15., 0.))
        paths, region, _ = local.window(data, pair, ground, planes, .8)
        contacts = local.reference_contacts(paths, region)
        self.assertEqual(contacts[:2], [(-15.0000472, -20.), (-15.0000472, 20.)])
        self.assertEqual(paths[0]["ports"][0]["xyMil"], (-15., -20.))
        model(args).topology()
        region[15] -= box(-15.00003, -21, -15.00001, -19)
        with self.assertRaisesRegex(ValueError, "shift crosses"):
            local.reference_contacts(paths, region)
        end["xyMil"] = ((-15.0001, 20.), (-15., 0.))
        with self.assertRaisesRegex(ValueError, "degenerate"):
            model(args)

    def test_disconnected_or_misbound_reference(self):
        args = fixture()
        args[-1][15] -= box(-100, -11, 100, -10)
        with self.assertRaisesRegex(ValueError, "return"):
            model(args).topology()
        args = fixture()
        args[-1][16] -= Point(15, 20).buffer(3)
        with self.assertRaisesRegex(ValueError, "port over"):
            model(args)
        args = fixture()
        args[-1][15] = box(-100, -100, 100, 100)
        with self.assertRaisesRegex(ValueError, "touches signal"):
            model(args)
        args = fixture()
        args[-1][16] -= Point(35, 0).buffer(3)
        with self.assertRaisesRegex(ValueError, "via contact"):
            model(args)
        args = fixture()
        for via in args[0]["g"]["vias"]:
            via["unused"] = [15]
        with self.assertRaisesRegex(ValueError, "no return via"):
            model(args)

    def test_reject_unknown_ports_material_and_open_branches(self):
        args = fixture()
        args[0]["a"]["lines"][0]["layer"] = 16
        with self.assertRaises(ValueError):
            model(args)
        args = fixture()
        args[0]["a"]["ratlines"] = 1
        with self.assertRaisesRegex(ValueError, "two SMDs"):
            model(args)
        args = fixture()
        args[1][362]["permittivity"] = None
        with self.assertRaisesRegex(ValueError, "dielectric"):
            local.analyze(*args, 20, .8)
        args = fixture()
        with self.assertRaisesRegex(ValueError, "plating"):
            local.analyze(*args, 0, .8)
        args[3][1] = "a"
        with self.assertRaisesRegex(ValueError, "repeated net"):
            model(args)
