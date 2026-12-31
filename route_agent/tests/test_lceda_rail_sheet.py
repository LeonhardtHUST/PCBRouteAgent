"""Active L9 land binding, primal/dual energy and spreading network checks."""

import json
import unittest
from importlib.util import find_spec
from unittest.mock import patch

import numpy as np
from scipy.sparse import csr_matrix

from scripts import lceda_rail_sheet as sheet
from scripts import lceda_transition_supply as supply


def fixture(slot=False):
    order = [1, *(v for i in range(18) for v in (361+i, 15+i)), 379, 2]
    stack = {layer: dict(zIndex=i, thickness=.68) for i, layer in enumerate(order)}
    vias = [dict(PrimitiveId=k, Net=sheet.RAIL, X=x, Y=y, ViaType=0, unused=[15],
                 diskDrillMil=8.1, HoleDiameter=8.2, Diameter=18)
            for k, x, y in (("b", 40, 20), ("c", 0, -20), ("a", -40, 20))]
    net = dict(vias=vias, pours=[("rail", 22)], ratlines=0, lines=[], pads=[])
    paths = [[-6, -4, "L", 6, -4, 6, 4, -6, 4, -6, -4]]
    if slot:
        paths.append([-.4, 0, "L", .4, 0, .4, 3.5, -.4, 3.5, -.4, 0])
    fills = dict(rail=dict(pourFill=[dict(path=paths, fill=True, strokeWidth=0)]))
    return net, stack, fills


def bind(net, stack, fills):
    network = sheet.pdn.Plane(net, stack, sheet.native.stackup(stack, stack), fills, False)
    return network, net, stack, fills


class Binding(unittest.TestCase):
    def test_partial_annulus_and_no_centre_contact(self):
        net, stack, fills = fixture()
        net["vias"][0]["X"] = 64
        _, contacts, info = sheet._island(*bind(net, stack, fills))
        self.assertEqual(info["partialLands"], ["b"])
        self.assertEqual(info["viaOrder"], list("abc"))
        self.assertEqual(contacts["b"]["diskDrillMil"], 8.1)
        self.assertAlmostEqual(info["thicknessUm"], 17.272)

    def test_reject_wrong_stack_inactive_and_unbound_drills(self):
        network, net, stack, fills = bind(*fixture())
        via = net["vias"][0]
        for target, change in (
            (net, dict(pours=[("rail", 23)])), (net, dict(pours=[("missing", 22)])),
            (net, dict(ratlines=1)), (net, dict(lines=[dict(layer=22)])),
            (net, dict(pads=[dict(Layer=12)])), (stack[22], dict(zIndex=stack[23]["zIndex"])),
            (stack[22], dict(thickness=np.nan)), (stack[22], dict(thickness=0)),
            (via, dict(Net="GND")), (via, dict(unused=[22])), (via, dict(PrimitiveId="a")),
            (via, dict(diskDrillMil=18)), (via, dict(X=-37)), (via, dict(X=70)), (via, dict(X=np.nan)),
            (network.info, dict(areaMm2=42.)),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(ValueError):
                sheet.solve(network, net, stack, fills)
        network.edges.pop()
        with self.assertRaisesRegex(ValueError, "graph"):
            sheet.solve(network, net, stack, fills)

    def test_nonpassive_disconnected_or_leaky_branches_are_rejected(self):
        tags = np.array([1, 2, 3])
        k = np.array([[2., -1., -1.], [-1., 1., 0.], [-1., 0., 1.]])
        y, errors = sheet._voltage(csr_matrix(k), tags, 1)
        np.testing.assert_allclose(y, [[.5, -.5], [-.5, .5]])
        self.assertLess(max(errors.values()), 1e-12)
        branch = np.array([[0., 0., 0.], [0., -1., 1.], [0., 1., -1.]])
        for change in (np.eye(3), .5*branch, .6*branch, np.triu(np.ones((3, 3)))):
            with self.assertRaises(ValueError):
                sheet._voltage(csr_matrix(k+change), tags, 1)


@unittest.skipUnless(find_spec("triangle"), "benchmark constrained mesher")
class Field(unittest.TestCase):
    def test_lost_boundary_or_disconnected_faces(self):
        import triangle

        region, contacts, _ = sheet._island(*bind(*fixture(slot=True)))
        triangulate = triangle.triangulate

        def missing_segment(*args):
            mesh = triangulate(*args)
            mesh["segments"] = mesh["segments"][:-1]
            return mesh

        with patch.object(triangle, "triangulate", missing_segment), self.assertRaisesRegex(ValueError, "boundary"):
            sheet._mesh(region, contacts, 6400, 96, 18)
        _, cells, neighbors, tags, insulators, _ = sheet._mesh(region, contacts, 6400, 96, 18)
        with self.assertRaisesRegex(ValueError, "disconnected"):
            sheet._cuts(cells, np.full_like(neighbors, -1), tags, insulators)

    def test_passive_branches_and_every_floating_pair(self):
        network, net, stack, fills = bind(*fixture())
        branches, result = sheet.solve(network, net, stack, fills)
        info = json.loads(json.dumps(result, allow_nan=False))
        self.assertTrue(info["numericalAgreement"])
        self.assertEqual([(a, b) for a, b, _ in branches], [("a", "b"), ("a", "c"), ("b", "c")])
        stamped, count = supply.spread(network, 0, [], {}, 1, branches)
        self.assertEqual(count, 3)
        y = np.zeros((3, 3))
        for a, b, r, kind, _ in stamped:
            self.assertEqual(kind, "sheet")
            self.assertGreater(r, 0.)
            v = np.eye(3)[a]-np.eye(3)[b]
            y += np.outer(v, v)/r
        fine = info["fine"]
        np.testing.assert_allclose(y, fine["admittanceS"])
        np.testing.assert_allclose(np.linalg.inv(y[1:, 1:]), fine["lowerImpedanceOhm"])
        for row in (info["coarse"], fine):
            self.assertLess(max(row["relativeErrors"].values()), 1e-8)
            self.assertLess(max(row["dualRelativeErrors"].values()), 1e-8)
            low, high = (np.array(row[k+"ImpedanceOhm"]) for k in ("lower", "upper"))
            self.assertGreater(np.linalg.eigvalsh(high-low).min(), 0)
            for z, key in ((low, "floatingPairOhm"), (high, "upperFloatingPairOhm")):
                np.testing.assert_allclose([z[0, 0], z[1, 1], z.trace()-2*z[0, 1]], row[key])

    def test_preserve_partial_lands_voids_and_thickness(self):
        net, stack, fills = fixture()
        net["vias"][0]["X"] = 64
        _, partial = sheet.solve(*bind(net, stack, fills))
        self.assertEqual(partial["partialLands"], ["b"])
        _, solid = sheet.solve(*bind(*fixture()))
        net, stack, fills = fixture(slot=True)
        _, slotted = sheet.solve(*bind(net, stack, fills))
        self.assertEqual(slotted["fillHoles"], 1)
        self.assertGreater(slotted["fine"]["floatingPairOhm"][0], solid["fine"]["upperFloatingPairOhm"][0])
        stack[22]["thickness"] *= 2
        _, thick = sheet.solve(*bind(net, stack, fills))
        for field in ("floatingPairOhm", "upperFloatingPairOhm"):
            np.testing.assert_allclose(2*np.array(thick["fine"][field]), slotted["fine"][field])

    def test_inconsistent_mesh_or_dual_energy_is_rejected(self):
        args = bind(*fixture())
        bad = np.zeros((2, 2))
        with patch.object(sheet, "_current", return_value=(bad, {})), self.assertRaisesRegex(ValueError, "energies"):
            sheet.solve(*args)
        _, info = sheet.solve(*args)
        cases = [dict(info["coarse"], upperImpedanceOhm=bad), info["fine"]]
        with patch.object(sheet, "_sample", side_effect=cases), self.assertRaisesRegex(ValueError, "discretizations"):
            sheet.solve(*args)

    @unittest.skipUnless(find_spec("skfem"), "independent quadratic solver")
    def test_quadratic_voltage_solution_inside_p1_energy_interval(self):
        from scripts import lceda_gtr_sheet as quadratic

        args = bind(*fixture(slot=True))
        region, contacts, info = sheet._island(*args)
        run = sheet.solve(*args)[1]["fine"]
        k, tags, _ = quadratic._system(region, contacts, 4, run["boreSides"], True)
        y, _ = quadratic._reduce(k, tags)
        z = np.linalg.inv(y[1:, 1:])*info["sheetOhm"]
        self.assertGreater(np.linalg.eigvalsh(z-run["lowerImpedanceOhm"]).min(), 0)
        self.assertGreater(np.linalg.eigvalsh(run["upperImpedanceOhm"]-z).min(), 0)
