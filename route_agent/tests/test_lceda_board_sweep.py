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
              specialPad=[], hole=None, padOffsetX=0, padOffsetY=0, defaultPad=dict(padType="ELLIPSE", width=20, height=20))]
    rows = [row("DOCHEAD", "", docType="PCB", uuid="new"), keyed("NET", "Signal"), keyed("NET", "GND")]
    state = dict(Pad=[], Component=[], Via=[], Line=[], Poured=[], Pour=[], Region=[], Fill=[], Arc=[], Polyline=[])
    for i, layer in enumerate((5, 1, 361, 15, 362, 2, 6)):
        medium = dict(permittivity=4., lossTangent=.02) if layer >= 361 else {}
        rows.append(keyed("LAYER_PHYS", layer, zIndex=i, thickness=1, **medium))
    for cid, x in (("a", 0), ("b", 100)):
        rows.extend([row("COMPONENT", cid, layerId=1, angle=0, x=x, y=0, locked=False),
                     row("ATTR", cid+"1", parentId=cid, key="Footprint", value="fp"),
                     row("ATTR", cid+"2", parentId=cid, key="Designator", value=cid),
                     row("PAD_NET", json.dumps(["PAD_NET", cid, "1", "p"]), padNet="Signal")])
        state["Component"].append(dict(PrimitiveId=cid, Layer=1, Rotation=0, Footprint=dict(uuid="fp"),
                                       Designator=cid, PrimitiveLock=False, X=x, Y=0))
        state["Pad"].append(dict(PrimitiveId=cid+"p", Layer=1, Rotation=0, PadNumber="1", X=x, Y=0, Net="Signal",
                                 Pad=["ELLIPSE", 20, 20], Metallization=True, SpecialPad=[], Hole=None, HoleOffsetX=0, HoleOffsetY=0))
    rows.append(row("LINE", "line", layerId=1, netName="Signal", width=4, startX=0, endX=100, startY=0, endY=0, locked=False))
    state["Line"].append(dict(PrimitiveId="line", Layer=1, Net="Signal", LineWidth=4, StartX=0, EndX=100, StartY=0, EndY=0, PrimitiveLock=False))
    paths = [[-1, -1, "L", 11, -1, 11, 1, -1, 1, -1, -1], [4, -.5, "L", 6, -.5, 6, .5, 4, .5, 4, -.5]]
    rows.append(row("POUR", "pour", layerId=15, netName="GND", locked=False, order=1))
    rows.append(keyed("POURED", "pour", pourFill=[dict(id="f", fill=True, strokeWidth=0, path=paths)]))
    state["Pour"].append(dict(PrimitiveId="pour", Layer=15, Net="GND", PrimitiveLock=False))
    state["Poured"].append(dict(PrimitiveId="pour", Layer=15, PourPrimitiveId="pour",
                                PourFills=[dict(id="f", fill=True, lineWidth=0, path=dict(complexPolygon=paths))]))
    return "\n".join(fp + rows), dict(source="\n".join(rows).replace('NET\\", \\"Signal', 'NET\\", \\"SIGNAL'),
                                      state=state, rats=dict(total=0, items=[], hasMore=False), drc=[],
                                      layers=[dict(id=i, type="SIGNAL", layerStatus=1) for i in (1, 15, 2)])


class BoardGeometry(unittest.TestCase):
    def test_export_precision_joins_only_overlapping_caps(self):
        def contact(*, dx=.0000472, tip=20., width=3., layer=1, extra=False):
            old = dict(id="old", layer=1, xyMil=((0., 0.), (20.+dx, 0.)), widthMil=width, enclosed=False)
            new = dict(id="new", layer=layer, xyMil=((20., 0.), (40., 0.)), widthMil=width, enclosed=False)
            lines = [old, new]
            if extra:
                lines.append(dict(new, id="third", xyMil=((20., 0.), (20., 10.))))
            export = {("LINE", r["id"]): dict(startX=r["xyMil"][0][0], startY=0.,
                       endX=r["xyMil"][1][0], endY=r["xyMil"][1][1]) for r in lines}
            export["LINE", "old"]["endX"] = tip
            geometry.bind_nodes(lines, export)
            return old, geometry.graph(dict(lines=lines, vias=[], pads=[]))[0]

        old, graph = contact()
        self.assertEqual(old["xyMil"][1][0], 20.0000472)
        self.assertEqual(len(graph[1, 20., 0.]), 2)
        for change in (dict(dx=.00006), dict(width=.00007), dict(tip=20.0001), dict(layer=15), dict(extra=True)):
            with self.subTest(change=change):
                self.assertNotIn("nodesMil", contact(**change)[0])

    def test_via_node_requires_exact_grid_export_and_unique_copper_contact(self):
        def endpoint(*, via_x=20.0000472, observed=20., width=6., unused=(), copies=1):
            line = dict(id="p", layer=1, xyMil=((0., 0.), (20., 0.)), widthMil=width, enclosed=False)
            vias = [dict(PrimitiveId=str(i), Diameter=18., X=via_x, Y=0., unused=unused) for i in range(copies)]
            export = {("VIA", str(i)): dict(centerX=observed, centerY=0.) for i in range(copies)}
            export["LINE", "p"] = dict(startX=0., startY=0., endX=20., endY=0.)
            geometry.bind_nodes([line], export, vias)
            return line

        self.assertEqual(endpoint()["nodesMil"][1], (20.0000472, 0.))
        self.assertEqual(endpoint()["xyMil"][1], (20., 0.))
        for change in (dict(via_x=20.00006), dict(observed=20.0001), dict(width=.00007),
                       dict(unused=(1,)), dict(copies=2)):
            with self.subTest(change=change):
                self.assertNotIn("nodesMil", endpoint(**change))

    def test_only_identical_copper_is_counted_once_in_circuit(self):
        line = dict(id="p", layer=1, xyMil=((0., 0.), (4., 0.)), widthMil=3., enclosed=True)
        lines = [line, dict(line, id="q", xyMil=line["xyMil"][::-1]),
                 dict(line, id="r", widthMil=4.), dict(line, id="s", layer=15)]
        geometry.bind_nodes(lines, {})
        self.assertEqual([l.get("coincidentWith") for l in lines], [None, "p", None, None])
        links, _ = geometry.graph(dict(lines=lines, vias=[], pads=[]))
        self.assertEqual(len(links[1, 0., 0.]), 2)
        self.assertIsNone(geometry.route(links, (1, 0., 0.), (1, 4., 0.)))

    def test_revisions_resolve_before_inventory_and_single_pcb_is_required(self):
        saved, reopened = fixture()
        deleted = json.dumps(dict(type="LINE", id="line")) + "|||"
        self.assertNotIn(("LINE", "line"), geometry.documents(saved+"\n"+deleted)[1]["new"])
        with self.assertRaisesRegex(ValueError, "different trace IDs|unexpected live line"):
            geometry.extract(saved+"\n"+deleted, reopened)
        second = json.dumps(dict(type="DOCHEAD")) + "||" + json.dumps(dict(docType="PCB", uuid="other")) + "|"
        with self.assertRaisesRegex(ValueError, "multiple PCB"):
            geometry.documents(saved+"\n"+second)

    def test_polygon_smd_getter_hole_is_logged_separately(self):
        def path(x):
            return [x-10, -10, "L", x+10, -10, x+10, 10, x-10, 10, x-10, -10]

        saved, reopened = fixture()
        original = dict(padType="ELLIPSE", width=20, height=20)
        saved = saved.replace(json.dumps(original), json.dumps(dict(padType="POLYGON", path=path(0))))
        for pad in reopened["state"]["Pad"]:
            pad["Pad"] = ["POLYGON", path(pad["X"])]
            pad["Hole"] = ["ROUND", 8.5]
        data, _, _, _, proof = geometry.extract(saved, reopened)
        self.assertEqual(set(proof["undrilledSmdGetterHoles"]), {"ap", "bp"})
        self.assertTrue(all(p["diskHole"] is None for p in data["Signal"]["pads"]))
        self.assertTrue(sweep.paths(data["Signal"], False)[0])
        reopened["state"]["Pad"][0]["Pad"][1][3] += 1
        with self.assertRaisesRegex(ValueError, "polygon pad"):
            geometry.extract(saved, reopened)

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
        for kind, field, value in (("Line", "PrimitiveLock", True), ("Pad", "X", 10), ("Pad", "Net", "GND"),
                                   ("Poured", "Layer", 1), ("Pad", "Hole", ["ROUND", 20]), ("Component", "X", 3)):
            bad = copy.deepcopy(reopened)
            bad["state"][kind][0][field] = value
            with self.subTest(getter=field), self.assertRaises(ValueError):
                geometry.extract(saved, bad)
        with self.assertRaisesRegex(ValueError, "trace IDs|missing line"):
            geometry.extract(saved, dict(reopened, state=dict(reopened["state"], Line=[])))
        with self.assertRaisesRegex(ValueError, "active layers"):
            geometry.extract(saved, dict(reopened, layers=reopened["layers"][:2]))

    def test_open_network_is_inventoried_but_excluded_from_sweep(self):
        saved, reopened = fixture()
        reopened["rats"] = dict(total=1, items=[dict(net="SIGNAL")], hasMore=False)
        data, stack, order, pours, proof = geometry.extract(saved, reopened)
        geometry.references(data, order, pours)
        info, models = sweep.inspect_net("Signal", data["Signal"], {(1, 4): {}})
        self.assertEqual(info["ratlines"], 1)
        self.assertFalse(models)
        reopened["rats"]["hasMore"] = True
        with self.assertRaisesRegex(ValueError, "incomplete ratlines"):
            geometry.extract(saved, reopened)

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


class ModelComparison(unittest.TestCase):
    def test_shared_model_keys_and_tamper_rejection(self):
        from scripts import lceda_board_sweep_compare as compare
        from scripts.lceda_coupon_sim import digest

        def create(folder, length):
            folder.mkdir()
            params = parameters(False)
            args = [(0, 1, 1, length)], [], params, False
            values = np.array([circuits.distributed(*args), circuits.nodal(*args, False), circuits.nodal(*args, True)])
            np.savez(folder / "curves.npz", signalHz=circuits.FS, pdnHz=circuits.FP, example=values)
            data = dict(x=dict(pads=[dict(pin="U.1", PrimitiveId="a"), dict(pin="J.2", PrimitiveId="b")],
                               vias=[], lines=[dict(id="line", lengthMm=length*1000)]))
            (folder / "segments.json").write_text(json.dumps(data))
            model = dict(circuits.check(values, False), curve="example", main=["line"], open=[], mainMm=length*1000,
                         openMm=0., ports=["U.1", "J.2"])
            report = dict(nets=dict(x=dict(role="signal", models=[model], layers={1: dict(lengthMm=length*1000)})), board=dict(pcb="id"), profiles={}, layerOrder=[],
                          stack={}, supplyPattern="", curveRows=[], tolerances={}, assumptions=[], sections=[dict(passed=True)],
                          summary=dict(numericalAgreement=True), evidence=dict(saved="fixture", reopened="sample"),
                          outputs={p.name: digest(p) for p in folder.iterdir()},
                          programs={p.name: digest(p) for p in Path(compare.__file__).parent.glob("lceda_*.py")})
            (folder / "report.json").write_text(json.dumps(report))
            return report

        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            create(a, .01)
            report = create(b, .012)
            result = compare.compare(a, b)
            self.assertEqual(result["summary"]["matchedSignalNets"], 1)
            self.assertGreater(result["models"][0]["maxAbsComplexDelta"], 0)
            self.assertEqual(list(result["layerChanges"]), ["x"])
            for key, value in (("layerOrder", [1, 2]), ("assumptions", ["different"]), ("board", dict(pcb="other"))):
                (b / "report.json").write_text(json.dumps(dict(report, **{key: value})))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    compare.compare(a, b)
            other = copy.deepcopy(report)
            other["nets"]["x"]["models"][0]["ports"][0] = "U.99"
            (b / "report.json").write_text(json.dumps(other))
            with self.assertRaisesRegex(ValueError, "ports"):
                compare.compare(a, b)
            (b / "report.json").write_text(json.dumps(report))
            (b / "curves.npz").write_bytes((a / "curves.npz").read_bytes())
            with self.assertRaisesRegex(ValueError, "changed curves"):
                compare.compare(a, b)
