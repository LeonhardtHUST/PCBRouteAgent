"""Analytical reduction, via binding and numerical checks for PS-GTR sheet copper."""

import json
import math
import unittest
from importlib.util import find_spec
from unittest.mock import patch

import numpy as np
from scipy.sparse import csr_matrix

from scripts import lceda_gtr_sheet as sheet


def fixture(slot=False):
    order = [1, *(v for i in range(18) for v in (361+i, 15+i)), 379, 2]
    stack = {layer: dict(zIndex=i, thickness=.68) for i, layer in enumerate(order)}
    vias = [dict(PrimitiveId=k, Net=sheet.pins.AVCC, X=x, Y=y, ViaType=0, unused=[15],
                 diskDrillMil=8.1, HoleDiameter=8.2, Diameter=18)
            for k, x, y in (("b", 40, 20), ("c", 0, -20), ("a", -40, 20))]
    net = dict(vias=vias, pours=[("copper", 23)], ratlines=0, lines=[], pads=[])
    paths = [[-6, -4, "L", 6, -4, 6, 4, -6, 4, -6, -4]]
    if slot:
        paths.append([-.4, 0, "L", .4, 0, .4, 3.5, -.4, 3.5, -.4, 0])
    pours = dict(copper=dict(pourFill=[dict(path=paths, fill=True, strokeWidth=0)]))
    return net, stack, pours


class Reduction(unittest.TestCase):
    def test_star_to_delta_with_one_multipart_electrode(self):
        # Node 0 floats at the centre of a star. The first branch uses two
        # separate rim nodes in parallel, each supplying half its conductance.
        g = np.array([.5, .5, 2., 3.])
        k = np.diag([sum(g), *g])
        k[0, 1:] = k[1:, 0] = -g
        y, errors = sheet._reduce(csr_matrix(k), np.array([0, 2, 2, 3, 4]))
        branches = np.array([1, 2, 3])
        np.testing.assert_allclose(y, np.diag(branches)-np.outer(branches, branches)/6)
        self.assertAlmostEqual(-1/y[0, 1], 3)
        self.assertLess(max(errors.values()), 1e-12)

    def test_reject_leakage_nonreciprocity_and_negative_branch(self):
        k = np.full((4, 4), -1.)
        np.fill_diagonal(k, 3.)
        for deltas in ((1., 0., 0., 0.), (0., 1., -1., 0.), (-2., 2., 2., -2.)):
            changed = k.copy()
            changed[1:3, 1:3] += np.reshape(deltas, (2, 2))
            with self.subTest(deltas=deltas), self.assertRaises(ValueError):
                sheet._reduce(csr_matrix(changed), np.array([1, 2, 3, 4]))


class Island(unittest.TestCase):
    def test_inconsistent_but_passive_discretization_is_rejected(self):
        k = np.full((4, 4), -1.)
        np.fill_diagonal(k, 3.)
        systems = [(csr_matrix(k*factor), np.array([1, 2, 3, 4]), {}) for factor in (1., 1., 1.1, 1.)]
        with patch.object(sheet, "_system", side_effect=systems), self.assertRaisesRegex(ValueError, "discretization"):
            sheet.solve(*fixture())

    def test_bound_to_l10_active_lands_and_unrounded_drill(self):
        net, stack, pours = fixture()
        region, contacts, info = sheet._island(net, stack, pours)
        self.assertEqual(info["viaOrder"], list("abc"))
        self.assertEqual(contacts["a"]["diskDrillMil"], 8.1)
        self.assertAlmostEqual(info["thicknessUm"], 17.272)
        self.assertEqual(region.area, 120*80)
        via = net["vias"][0]
        for target, change in (
            (net, dict(pours=[("copper", 24)])), (net, dict(pours=[("missing", 23)])),
            (net, dict(ratlines=1)), (net, dict(lines=[dict(layer=23)])),
            (net, dict(pads=[dict(Net=sheet.pins.AVCC, Layer=12)])), (stack[23], dict(zIndex=stack[24]["zIndex"])),
            (stack[23], dict(thickness=np.nan)), (stack[23], dict(thickness=0)),
            (via, dict(Net=sheet.pins.AVTT)), (via, dict(unused=[23])), (via, dict(PrimitiveId="a")),
            (via, dict(diskDrillMil=18)), (via, dict(X=52)), (via, dict(X=-37)), (via, dict(Y=100)),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(ValueError):
                sheet.solve(net, stack, pours)


@unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "benchmark mesher and quadratic FEM")
class Field(unittest.TestCase):
    def test_two_bores_approach_the_infinite_sheet_from_above(self):
        net, stack, pours = fixture()
        net["vias"].pop()
        for x, via in zip((-6, 6), net["vias"], strict=True):
            via.update(X=x, Y=0, Diameter=8, diskDrillMil=4, HoleDiameter=4)
        pours["copper"]["pourFill"][0]["path"] = [[-8, -8, "L", 8, -8, 8, 8, -8, 8, -8, -8]]
        (_, _, resistance), = sheet.solve(net, stack, pours)[0]
        # Bipolar coordinates for two equal circles in an unbounded sheet.
        # A finite insulated 160 mil square excludes distant current paths.
        infinite = sheet.plane.RHO*1e6/17.272*math.acosh(12/4)/math.pi
        self.assertGreater(resistance, infinite)
        self.assertLess(resistance, 1.01*infinite)

    def test_complete_network_matches_each_drive_and_floating_pair(self):
        edges, result = sheet.solve(*fixture())
        info = json.loads(json.dumps(result, allow_nan=False))
        self.assertEqual(info["layer"], 23)
        self.assertEqual([(a, b) for a, b, _ in edges], [("a", "b"), ("a", "c"), ("b", "c")])
        laplace = np.zeros((3, 3))
        for a, b, r in edges:
            self.assertGreater(r, 0)
            v = np.eye(3)["abc".index(a)]-np.eye(3)["abc".index(b)]
            laplace += np.outer(v, v)/r
        np.testing.assert_allclose(laplace, info["fine"]["admittanceS"], rtol=1e-12)
        ab, ac, bc = [r for a, b, r in edges]
        self.assertAlmostEqual(info["fine"]["floatingPairOhm"][0], 1/(1/ab+1/(ac+bc)))
        self.assertLess(abs(ac/bc-1), .001)
        for case in ("coarse", "coarseBore", "linear", "fine"):
            self.assertLess(max(info[case]["relativeErrors"].values()), 1e-8)
        self.assertLess(info["coarse"]["maxFloatingPairRelative"], .002)
        self.assertLess(info["coarseBore"]["maxFloatingPairRelative"], .002)

    def test_insulating_slot_and_thickness_scaling(self):
        _, solid = sheet.solve(*fixture())
        net, stack, pours = fixture(slot=True)
        _, slotted = sheet.solve(net, stack, pours)
        self.assertEqual(slotted["fillHoles"], 1)
        self.assertGreater(slotted["fine"]["floatingPairOhm"][0], solid["fine"]["floatingPairOhm"][0])
        stack[23]["thickness"] *= 2
        _, thick = sheet.solve(net, stack, pours)
        np.testing.assert_allclose(np.array(thick["fine"]["admittanceS"]), 2*np.array(slotted["fine"]["admittanceS"]))
