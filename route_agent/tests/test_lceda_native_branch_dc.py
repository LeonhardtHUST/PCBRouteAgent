"""In-memory LCEDA records and an isolated sheet with known added resistance."""

import json
import unittest
from importlib.util import find_spec

from scripts import lceda_native_branch_dc as dc


def fixture(include_tracks=True):
    """Use an artificial straight path. The export omits the footprint document."""
    def row(kind, key, /, **body):
        return json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(body) + "|"

    component = dc.PIN[:16]
    pin_key = json.dumps(["PAD_NET", component, "5", dc.PIN[16:]], separators=(",", ":"))
    fp = [row("DOCHEAD", "", docType="FOOTPRINT", uuid="fp"),
          row("PAD", dc.PIN[16:], centerX=20, centerY=0, layerId=12, num="5", plated=True,
              hole=dict(holeType="ROUND", width=37, height=37), defaultPad=dict(padType="ELLIPSE", width=60, height=60),
              padOffsetX=0, padOffsetY=0, specialPad=[])]
    rows = [row("DOCHEAD", "", docType="PCB", uuid="efc25ad5bd24151c"),
            row("COMPONENT", component, layerId=1, angle=0, x=100, y=0),
            row("ATTR", "a", parentId=component, key="Footprint", value="fp"),
            row("ATTR", "b", parentId=component, key="Designator", value="J1"),
            row("PAD_NET", pin_key, padNet=dc.NET),
            row("VIA", dc.VIA, netName=dc.NET, centerX=0, centerY=0, holeDiameter=15, viaDiameter=28)]
    layers = [i for pair in zip([1, *range(15, 33)], range(361, 380), strict=True) for i in pair]
    for i, layer in enumerate([5, *layers, 2]):
        thickness = {1: 1.68, 2: 1.68, 361: 3.8, 5: .01/dc.MIL, 15: .68}.get(layer, 1)
        dielectric = dict(permittivity=3.75, lossTangent=.02) if layer == 361 else {}
        rows.append(row("LAYER_PHYS", json.dumps(["LAYER_PHYS", layer]), zIndex=i, thickness=thickness, **dielectric))
    pin = dict(PrimitiveId=dc.PIN, Layer=12, PadNumber="5", Net=dc.NET, Metallization=True, SpecialPad=[],
               Pad=["ELLIPSE", 60, 60], Hole=["ROUND", 37], HoleOffsetX=0, HoleOffsetY=0, X=120, Y=0)
    via = dict(PrimitiveId=dc.VIA, Net=dc.NET, X=0, Y=0, Diameter=28, HoleDiameter=15, ViaType=0)
    state = dict(Line=[], Pad=[pin], Via=[via], Arc=[], Fill=[], Region=[])
    plan = dict(unit="mil", lines=[], vias=[])
    for i in range(5):
        x, u = 24*i, 24*(i+1)
        plan["lines"].append(dict(net=dc.NET, layer=2, width=10, x1=x, y1=0, x2=u, y2=0))
        if include_tracks:
            if i % 2:
                x, u = u, x
            rows.append(row("LINE", str(i), netName=dc.NET, layerId=2, width=10, startX=x, startY=0, endX=u, endY=0))
            state["Line"].append(dict(PrimitiveId=str(i), Layer=2, Net=dc.NET, LineWidth=10, StartX=x, StartY=0, EndX=u, EndY=0))
    return "\n".join(fp + rows), dict(state=state, source="\n".join(rows)), plan


class NativeBranchDC(unittest.TestCase):
    def test_match_reversed_segments_and_annular_ports(self):
        geometry = dc.extract(*fixture())
        self.assertEqual(geometry["lineIds"], list("01234"))
        self.assertAlmostEqual(geometry["lengthMm"], 120*dc.MIL)
        self.assertAlmostEqual(geometry["thicknessMm"], .042672)
        self.assertEqual([p["hole"] for p in geometry["portsMil"]], [7.5, 18.5])
        self.assertEqual(len(dc.surface(geometry, 20).interiors), 2)

    def test_plan_cannot_supply_missing_copper(self):
        with self.assertRaisesRegex(ValueError, "planned segment absent"):
            dc.extract(*fixture(include_tracks=False))
        disk, snap, plan = fixture()
        snap["state"]["Line"][0]["LineWidth"] = 9
        with self.assertRaisesRegex(ValueError, "different trace geometry"):
            dc.extract(disk, snap, plan)
        disk, snap, plan = fixture()
        snap["source"] = snap["source"].replace('"endX": 24', '"endX": 25')
        with self.assertRaisesRegex(ValueError, "different trace geometry"):
            dc.extract(disk, snap, plan)

    def test_reject_changed_termination_and_unmodelled_copper(self):
        for field, change in [("Pad", dict(Hole=["ROUND", 34])), ("Via", dict(Diameter=30))]:
            disk, snap, plan = fixture()
            snap["state"][field][0].update(change)
            with self.subTest(field=field), self.assertRaises(ValueError):
                dc.extract(disk, snap, plan)
        disk, snap, plan = fixture()
        snap["state"]["Via"].append(dict(PrimitiveId="extra", X=60, Y=0, Diameter=18))
        with self.assertRaisesRegex(ValueError, "unexpected via"):
            dc.extract(disk, snap, plan)

    def test_boundary_integral_increment_for_four_more_squares(self):
        geometry = dc.extract(*fixture())
        short = dc.integral(dc.surface(geometry, 20), 1.6)
        geometry["pointsMil"][-1] = (160, 0)
        geometry["portsMil"][-1]["center"] = (160, 0)
        long = dc.integral(dc.surface(geometry, 20), 1.6)
        self.assertAlmostEqual(long["squares"]-short["squares"], 4, delta=.01)
        self.assertLess(long["fluxImbalance"], .002)

    @unittest.skipUnless(find_spec("skfem") and find_spec("triangle"), "benchmark FEM dependencies")
    def test_energy_and_boundary_flux_agree(self):
        report = dc.solve(dc.extract(*fixture()))
        self.assertTrue(report["numericalAgreement"])
        self.assertAlmostEqual(report["sheetOhm"], 1.724e-8 / .000042672)
        for method in ("fem", "bem"):
            measured = report["meshes"][-1][method]["ohm"]
            self.assertGreater(measured, report["sheetOhm"]*(120-14-30)/10)
            self.assertLess(measured, report["centerlineOnlyOhm"])
