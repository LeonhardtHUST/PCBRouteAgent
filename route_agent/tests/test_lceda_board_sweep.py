"""Synthetic saved records, return gaps, branch topology and independent circuits."""

import copy
import json
import math
import shutil
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from scipy.constants import c

from scripts import lceda_board_sweep as sweep
from scripts import lceda_board_sweep_circuits as circuits
from scripts import lceda_board_sweep_fields as fields
from scripts import lceda_board_sweep_geometry as geometry
from scripts.lceda_coupon_sim import channel


def fixture():
    def row(kind, key, /, **body):
        return json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(body) + "|"

    def keyed(kind, key, **body):
        return row(kind, json.dumps([kind, key]), **body)

    fp = [row("DOCHEAD", "", docType="FOOTPRINT", uuid="fp"),
          row("PAD", "p", centerX=0, centerY=0, num="1", layerId=1, padAngle=0, plated=True,
              specialPad=[], defaultPad=dict(padType="ELLIPSE", width=20, height=20))]
    rows = [row("DOCHEAD", "", docType="PCB", uuid="new"), keyed("NET", "Signal"), keyed("NET", "GND")]
    state = dict(Pad=[], Component=[], Via=[], Line=[], Poured=[], Pour=[], Region=[], Fill=[], Arc=[])
    for i, layer in enumerate((5, 1, 361, 15, 362, 2, 6)):
        medium = dict(permittivity=4., lossTangent=.02) if layer >= 361 else {}
        rows.append(keyed("LAYER_PHYS", layer, zIndex=i, thickness=1, **medium))
    for cid, x in (("a", 0), ("b", 100)):
        rows.extend([row("COMPONENT", cid, layerId=1, angle=0, x=x, y=0, locked=False),
                     row("ATTR", cid+"1", parentId=cid, key="Footprint", value="fp"),
                     row("ATTR", cid+"2", parentId=cid, key="Designator", value=cid),
                     row("PAD_NET", json.dumps(["PAD_NET", cid, "1", "p"]), padNet="Signal")])
        state["Component"].append(dict(PrimitiveId=cid, Layer=1, Rotation=0, Footprint=dict(uuid="fp")))
        state["Pad"].append(dict(PrimitiveId=cid+"p", Layer=1, Rotation=0, PadNumber="1", X=x, Y=0, Net="Signal",
                                 Pad=["ELLIPSE", 20, 20], Metallization=True, SpecialPad=[]))
    rows.append(row("LINE", "line", layerId=1, netName="Signal", width=4, startX=0, endX=100, startY=0, endY=0, locked=False))
    state["Line"].append(dict(PrimitiveId="line", Layer=1, Net="Signal", LineWidth=4, StartX=0, EndX=100, StartY=0, EndY=0, PrimitiveLock=False))
    paths = [[-1, -1, "L", 11, -1, 11, 1, -1, 1, -1, -1], [4, -.5, "L", 6, -.5, 6, .5, 4, .5, 4, -.5]]
    rows.append(row("POUR", "pour", layerId=15, netName="GND", locked=False, order=1))
    rows.append(keyed("POURED", "pour", pourFill=[dict(id="f", fill=True, strokeWidth=0, path=paths)]))
    state["Pour"].append(dict(PrimitiveId="pour", Layer=15, Net="GND"))
    state["Poured"].append(dict(PrimitiveId="pour", Layer=15, PourPrimitiveId="pour",
                                PourFills=[dict(id="f", fill=True, lineWidth=0, path=dict(complexPolygon=paths))]))
    return "\n".join(fp + rows), dict(source="\n".join(rows).replace('NET\\", \\"Signal', 'NET\\", \\"SIGNAL'),
                                      state=state, rats=dict(total=0, items=[], hasMore=False), drc=[])


class BoardGeometry(unittest.TestCase):
    def test_all_named_nets_and_actual_reference_gap(self):
        data, stack, order, pours, proof = geometry.extract(*fixture())
        self.assertEqual(set(data), {"Signal", "GND"})
        self.assertEqual(proof["pcb"], "new")
        self.assertEqual(order, [1, 361, 15, 362, 2])
        geometry.references(data, order, pours)
        net = data["Signal"]
        result, models = sweep.inspect_net("Signal", net, {(1, 4): {}})
        self.assertEqual(models[0][0], ("a.1", "b.1"))
        self.assertAlmostEqual(result["layers"][1]["references"][15]["gapMm"], 24*geometry.MIL)
        net["lines"][0]["layer"] = 2
        geometry.references(data, order, pours)
        self.assertAlmostEqual(net["lines"][0]["adjacent"][15]["gapMm"], 24*geometry.MIL)
        net["lines"][0]["layer"] = 15
        geometry.references(data, order, pours)
        self.assertEqual(net["lines"][0]["adjacent"], {1: None, 2: None})
        stack[361]["permittivity"] = None
        self.assertIsNone(fields.section(stack, order, 1))
        self.assertIn("unavailable", sweep.inspect_net("Signal", net, {})[0]["excluded"])

    def test_missing_or_changed_evidence_fails_before_solving(self):
        saved, reopened = fixture()
        for start, end in (('"new"', '"other"'), ('"thickness": 1', '"thickness": 2'),
                           ('"width": 4', '"width": 6'), ('"padNet": "Signal"', '"padNet": "Other"'),
                           ('"fill": true', '"fill": false'), ('"netName": "GND"', '"netName": "Signal"')):
            with self.subTest(change=end), self.assertRaises(ValueError):
                geometry.extract(saved, dict(reopened, source=reopened["source"].replace(start, end)))
        for kind, field, value in (("Line", "PrimitiveLock", True), ("Pad", "X", 10), ("Pad", "Net", "GND"), ("Poured", "Layer", 1)):
            bad = copy.deepcopy(reopened)
            bad["state"][kind][0][field] = value
            with self.subTest(getter=field), self.assertRaises(ValueError):
                geometry.extract(saved, bad)
        with self.assertRaisesRegex(ValueError, "trace IDs|missing line"):
            geometry.extract(saved, dict(reopened, state=dict(reopened["state"], Line=[])))

    def test_tree_preserves_open_branch_and_uses_plated_contact(self):
        data = geometry.extract(*fixture())[0]["Signal"]
        line = data["lines"][0]
        data["vias"] = [dict(PrimitiveId="v", Diameter=18, X=0, Y=0, unused=[])]
        data["lines"].append(dict(line, id="stub", layer=15, xyMil=((0, 0), (100, 0))))
        (ports, main, off), = sweep.paths(data, False)[0]
        self.assertEqual(ports, ("a.1", "b.1"))
        self.assertEqual([l["id"] for a, b, l in off], ["stub"])
        self.assertEqual(main[0][0], "v")
        data["vias"][0]["unused"] = [15]
        self.assertFalse(sweep.paths(data, False)[0])
        data["lines"].pop()
        data["pours"] = [("extra", 1)]
        self.assertFalse(sweep.paths(data, True)[0])
        self.assertFalse(sweep.paths(data, False)[0])
        data["pours"] = []
        self.assertEqual(sweep.paths(data, True)[0][0][0], ("b.1", "a.1"))


def parameters(power):
    freq = circuits.FP if power else circuits.FS
    return {(1, method): np.array([2 + 2j*np.pi*freq*250e-9, 2j*np.pi*freq*100e-12]) for method in ("fem", "fd")}


class BoardCircuits(unittest.TestCase):
    def test_uniform_line_and_stub(self):
        params = parameters(False)
        path = [(0, 1, 1, .02)]
        base = circuits.distributed(path, [], params, False)
        expected = [channel(z, y, .02, 50) for z, y in params[1, "fd"].T]
        np.testing.assert_allclose(base, expected, atol=1e-12)
        args = path, [(1, 2, 1, .035)], params, False
        exact = circuits.distributed(*args)
        self.assertGreater(np.max(abs(exact[:, 0])), .9)
        response = np.array([exact, circuits.nodal(*args, False), circuits.nodal(*args, True)])
        self.assertTrue(circuits.check(response, False)["numericalAgreement"])
        response[-1, :, 2] += .03
        self.assertFalse(circuits.check(response, False)["numericalAgreement"])

    def test_power_dc_and_ac_with_ideal_far_short(self):
        args = [(0, 1, 1, .02), (1, 2, 1, .03)], [], parameters(True), True
        values = np.array([circuits.distributed(*args), circuits.nodal(*args, False), circuits.nodal(*args, True)])
        np.testing.assert_allclose(values[:, 0], .1)
        self.assertTrue(circuits.check(values, True)["numericalAgreement"])
        values[-1, 0] *= 2
        self.assertFalse(circuits.check(values, True)["numericalAgreement"])
        values[-1, 0] = np.nan
        with self.assertRaisesRegex(ValueError, "nonfinite"):
            circuits.check(values, True)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_spice_independently_stamps_discrete_cells(self):
        with tempfile.TemporaryDirectory() as tmp:
            for power, index in ((True, 0), (True, 121), (False, 99)):
                args = [(0, 1, 1, .02)], ([] if power else [(1, 2, 1, .035)]), parameters(power), power
                measured = circuits.spice(*args, index, Path(tmp) / str(index))
                np.testing.assert_allclose(measured, circuits.nodal(*args, True)[index], atol=1e-8)

    @unittest.skipUnless(find_spec("skfem") and find_spec("triangle"), "benchmark field solvers")
    def test_homogeneous_and_asymmetric_stripline(self):
        profile = dict(height_mm=.1, upper_mm=.12, thickness_mm=.017, dk=4., upper_dk=4.)
        uniform = fields.fields((profile, .12))
        self.assertTrue(uniform["passed"])
        for method in ("fd", "fem"):
            self.assertAlmostEqual(uniform[method][-1]["delay_ps_mm"], 1e9*math.sqrt(4.)/c)
        asymmetric = fields.fields((dict(profile, upper_dk=3.), .12))
        self.assertTrue(asymmetric["passed"])
        self.assertGreater(asymmetric["fem"][-1]["Z_ohm"], uniform["fem"][-1]["Z_ohm"])
