"""Port, path, field and independent circuit checks for the planar transition model."""

import copy
import json
import math
import shutil
import subprocess
import unittest
from importlib.util import find_spec
from unittest.mock import patch

import numpy as np
from shapely import LineString, box

from scripts import lceda_nova_si as nova
from scripts import lceda_transition_si as si


def fixture():
    def path(net, x):
        ports = [dict(id=net+str(k), layer=k, xyMil=(x, y), pin=net+"."+str(k))
                 for k, y in ((1, 50.), (2, -30.))]
        via = dict(PrimitiveId=net+"Via", X=x, Y=0., Diameter=12., Net=net)
        lines = [dict(id=net+"Top", layer=1, widthMil=6., xyMil=[(x, 50.), (x, 0.)]),
                 dict(id=net+"Bot", layer=2, widthMil=6., xyMil=[(x, 0.), (x, -30.)])]
        return dict(ports=ports, via=via, lines=lines)

    order = [1, 361, 15, 362, 16, 363, 2]
    stack = {k: dict(thickness=1.4) for k in order}
    for k in order[1::2]:
        stack[k] = dict(thickness=4., permittivity=3.8, lossTangent=.015)
    for k in (5, 6):
        stack[k] = dict(thickness=.4)
    return [path("p", -8.), path("n", 8.)], stack, order


def pads(paths):
    data = {}
    for path in paths:
        name = path["via"]["Net"]
        data[name] = dict(pads=[dict(PrimitiveId=p["id"], Layer=p["layer"], Net=name, SpecialPad=[], Hole=None,
                                     Pad=["RECT", 20., 10., 0], Rotation=90, X=p["xyMil"][0], Y=p["xyMil"][1])
                                for p in path["ports"]])
    return si.regions(data, ["p", "n"])


class Geometry(unittest.TestCase):
    def test_rounding_keeps_the_same_pad_and_untouched_port(self):
        old = fixture()[0][0]["ports"]
        new = copy.deepcopy(old)
        old[0]["xyMil"] = (-8.0000472, 50.)
        self.assertTrue(si.same_ports(old, new, 1))
        self.assertFalse(si.same_ports(old, new, 2))
        for edit in (dict(xyMil=(-8.0001, 50.)), dict(id="bad"), dict(pin="bad"), dict(layer=2)):
            self.assertFalse(si.same_ports(old, [new[0] | edit, new[1]], 1))

    def test_runs_use_projected_overlap_and_preserve_each_total(self):
        a = LineString([(0, 0), (0, 20), (-8, 28)])
        b = LineString([(14, 3), (14, 10), (14, 30)])
        runs = list(si._runs(1, 6, [a, b]))
        for i, trace in enumerate((a, b)):
            self.assertAlmostEqual(sum(length for _, legs, length in runs if i in legs), trace.length*si.MIL)
        self.assertAlmostEqual(sum(length for (_, _, pitch), _, length in runs if pitch == 14.), 17*si.MIL)
        folded = LineString([(14, 0), (14, 20), (20, 20), (20, 5), (24, 5), (24, 15)])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            list(si._runs(1, 6, [a, folded]))

    def test_trim_rotated_lands_and_annuli_without_moving_ports(self):
        paths, _, _ = fixture()
        layers = list(si._traces(paths, pads(paths)))
        self.assertEqual([r[2][0].length for r in layers], [34., 14.])
        self.assertEqual([r[2][0].length for r in si._traces(paths, None)], [50., 30.])
        changed = pads(paths)
        changed["p1"] = changed["n1"]
        with self.assertRaisesRegex(ValueError, "clipping"):
            list(si._traces(paths, changed))

    def test_reject_missing_ports_stack_copper_and_material_before_fields(self):
        for issue in ("port", "via", "open", "net", "width", "contact", "stack", "dk", "mask", "frequency"):
            paths, stack, order = fixture()
            frequencies = si.FREQUENCIES
            if issue == "port":
                paths[0]["ports"][1]["xyMil"] = (0, -30)
            elif issue == "via":
                paths[1]["via"]["PrimitiveId"] = paths[0]["via"]["PrimitiveId"]
            elif issue == "open":
                paths[0]["lines"][0]["xyMil"][1] = (-8., 1.)
            elif issue == "net":
                paths[0]["lines"][0]["net"] = "n"
            elif issue == "width":
                paths[1]["lines"][0]["widthMil"] = 5.
            elif issue == "contact":
                for p in paths:
                    p["lines"][1]["widthMil"] = 16.
            elif issue == "stack":
                order[1] = order[2]
            elif issue == "dk":
                stack[363]["permittivity"] = None
            elif issue == "mask":
                stack[5]["lossTangent"] = -1.
            else:
                frequencies = [1e8, 1e8]
            with self.subTest(issue=issue), patch.object(si, "_fields") as solver, self.assertRaises(ValueError):
                si.analyze(paths, stack, order, frequencies=frequencies)
            solver.assert_not_called()

    def test_finite_window_requires_same_terminals_and_mesh(self):
        paths, stack, order = fixture()
        other = copy.deepcopy(paths)
        domain = box(-30, -20, 30, 60)
        options = dict(layer=1, pad_regions=pads(paths), domain=domain, plane=domain)
        with self.assertRaisesRegex(ValueError, "window"):
            si.compare_fields(paths, other, stack, order, **(options | dict(domain=box(-25, -20, 25, 30))))
        with patch.object(si.lceda_pair_field, "solve", side_effect=[dict(meshSha256=k) for k in ("a", "b")]):
            with self.assertRaisesRegex(ValueError, "different field meshes"):
                si.compare_fields(paths, other, stack, order, **options)
        other[1]["ports"][0]["id"] = "changed"
        with self.assertRaisesRegex(ValueError, "changed terminals"):
            si.compare_fields(paths, other, stack, order, **options)


class FourPorts(unittest.TestCase):
    def test_field_disagreement_is_reported_even_if_mesh_is_stable(self):
        def fields(*args):
            method, fine = args[-2:]
            factor = 1. if method == "fem" else 1.2
            mode = dict(C_F_m=1e-10/factor, L_H_m=2.5e-7*factor, Z_ohm=50*factor, delay_ps_mm=5.,
                        filling=.7, mask_filling=.1)
            return [mode, mode]

        with patch.object(si, "_fields", side_effect=fields):
            result = si.analyze(*fixture())
        self.assertFalse(result["numericalAgreement"])
        self.assertAlmostEqual(result["checks"]["fieldRelative"], .2)
        self.assertEqual(result["checks"]["meshChange"], 0.)

    def test_uniform_independent_modal_lines_match_closed_form(self):
        z = np.array([[50., 75.]])
        phase = np.array([[.4j, .8j]])
        runs = [("a", (0, 1), .6), ("a", (0, 1), .4)]
        params = dict(a=np.array([phase*z, phase/z])*1000)
        mixed = si.MIXED @ si._cascade(runs, params, 1)[0] @ si.MIXED.T
        for i in (0, 1):
            r, t = nova.line_scattering(phase[0, i], z[0, i], 50.)
            np.testing.assert_allclose(mixed[2*i:2*i+2, 2*i:2*i+2], [[r, t], [t, r]], atol=1e-14)
        self.assertLess(abs(mixed[2:, :2]).max(), 1e-14)

    def test_unmatched_run_only_changes_one_leg(self):
        params = dict(a=1j*np.array([[[50.]], [[.02]]])*1000)
        runs = [("a", (0,), .1), ("a", (1,), .2)]
        exact = si._cascade(runs, params, 1)
        self.assertAlmostEqual(exact[0, 1, 0], np.exp(-.1j))
        self.assertAlmostEqual(exact[0, 3, 2], np.exp(-.2j))
        self.assertAlmostEqual((si.MIXED @ exact @ si.MIXED.T)[0, 3, 0], (np.exp(-.1j)-np.exp(-.2j))/2)
        errors = [abs(si._nodal(runs, params, 1, level)-exact).max() for level in (False, True)]
        self.assertLess(errors[1], errors[0]/3.9)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_ngspice_coupled_pi_cell(self):
        # 4 nH per leg, 1 nH mutual, 2 pF to ground, 0.5 pF coupling.
        # Distribute capacitances equally across the two ends of the cell.
        deck = """* coupled pi cell
Iin 0 p1 DC 0 AC 0.04
Lp p1 p2 4n
Ln n1 n2 4n
K1 Lp Ln 0.25
Cp1 p1 0 1p
Cn1 n1 0 1p
Cp2 p2 0 1p
Cn2 n2 0 1p
Cm1 p1 n1 .25p
Cm2 p2 n2 .25p
Rp1 p1 0 50
Rp2 p2 0 50
Rn1 n1 0 50
Rn2 n2 0 50
.control
set numdgt=16
ac lin 1 1e8 1e8
print v(p1) v(p2) v(n1) v(n2)
quit
.endc
.end
"""
        proc = subprocess.run(["ngspice", "-n", "-b"], input=deck, text=True, capture_output=True, check=True)
        volts = [complex(*map(float, s.split("=")[1].split(","))) for s in proc.stdout.splitlines() if s.startswith("v(")]
        params = dict(pair=2j*math.pi*1e8*np.array([[[3e-9, 5e-9]], [[3e-12, 2e-12]]])/.0005)
        result = si._nodal([("pair", (0, 1), .5)], params, 1, False)
        np.testing.assert_allclose(volts, result[0, :, 0]+np.eye(4)[0], atol=1e-10)

    @unittest.skipUnless(find_spec("triangle") and find_spec("skfem"), "quadratic FEM unavailable")
    def test_real_modal_fields_against_existing_odd_solver_and_pad_sensitivity(self):
        paths, stack, order = fixture()
        cut = si.analyze(paths, stack, order, pad_regions=pads(paths))
        full = si.analyze(paths, stack, order)
        self.assertTrue(cut["numericalAgreement"])
        self.assertIsNone(cut["productAcceptance"])
        self.assertEqual(cut["maskAssumptions"][5], ["permittivity", "lossTangent"])
        self.assertLess(max(cut["scd21Abs"]), 1e-12)
        self.assertLess(cut["delayPs"][0], full["delayPs"][0])
        self.assertNotAlmostEqual(cut["sdd11Abs"][-1], full["sdd11Abs"][-1])
        profile = nova.Profile(*(v*25.4 for v in (6., 16., 1.4, 4., 0., .4)))
        vacuum, loaded, *_ = nova.field(profile, 3.8, 0)
        predicted = 2/(nova.c*math.sqrt(vacuum*loaded))
        self.assertLess(abs(cut["sections"][0]["zDiffOhm"]/predicted-1.), .005)
        json.dumps(cut, allow_nan=False)
