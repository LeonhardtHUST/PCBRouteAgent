"""Local barrel models and frozen return paths on a synthetic HDI stack."""
import math
import unittest
from copy import deepcopy

from scipy.constants import c, mu_0

from route_agent.integrations.lceda.via_loop import extract, projection


def fixture():
    ids = [1, 15, 16, 31, 32, 2]
    stack = []
    for i, layer in enumerate(ids):
        if i:
            stack.append(dict(id=360+i, type="dielectric", thickness_mm=.1*i, permittivity=3+i))
        stack.append(dict(id=layer, type="copper", thickness_mm=.02))
    ref = dict(referenceNet="GND", referenceLayers=[16, 31])
    specs = dict(S=dict(role="signal", **ref),
                 P=dict(role="power", voltageV=3, rippleV=.1, stepA=1, bandHz=[10, 1000], resistivityOhmM=2e-8, **ref))
    rules = dict(copper_stack=ids, safe_clearance_mm=.15, hole_clearance_mm=.2, hole_to_hole_mm=.25)
    # Two overlapping rectangles form a single island around the via on each layer.
    lines = [dict(net="GND", layer=layer, width=.5, start=dict(x=x, y=y), end=dict(x=x+.8, y=y))
             for layer in ref["referenceLayers"] for x in [3.8, 4.5] for y in [-2.4, -2.7]]
    lines.append(dict(net="GND", layer=1, width=.2, start=dict(x=4.54, y=-2.54), end=dict(x=6., y=-2.54)))
    geometry = dict(units="mm", source_units="mil", nets=["GND", "S", "P"], electricalIntent=dict(nets=specs),
                    stackup=stack, copper_layers=[dict(id=i) for i in ids], rules=rules, lines=lines,
                    vias=[dict(net="GND", id="existing", x=4.54, y=-2.54, diameter=.4, drill=.254)],
                    pads=[dict(net="GND", layer=1, x=6., y=-2.54, shape="RECT", width=.5, height=.5)])
    plan = dict(unit="mil", vias=[], lines=[])
    for net, pair, x in [("S", [32, 2], 100), ("P", [1, 2], 25), ("S", [15, 32], 75), ("S", [1, 15], 50)]:
        plan["vias"].append(dict(net=net, layers=pair, x=x, y=100, diameter=20, drill=10 if pair[0] != 1 or net == "P" else 5))
        for layer in pair:
            plan["lines"].append(dict(net=net, layer=layer, x1=x, x2=x, y1=100, y2=115, width=5))
    return plan, geometry


class ViaLoopTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geometry = fixture()

    def rows(self, net="S", plating=.02, limit=4):
        return extract(self.plan, self.geometry, net, plating_mm=plating, max_distance_mm=limit)

    def test_order_physical_span_and_passive_elements(self):
        before = deepcopy((self.plan, self.geometry))
        rows = self.rows()
        self.assertEqual([r["layers"] for r in rows], [[32, 2], [15, 32], [1, 15]])
        for row, length in zip(rows, [.52, .96, .12], strict=True):
            self.assertAlmostEqual(row["lengthMm"], length)
            self.assertEqual(row["returnId"], "existing")
            self.assertEqual(row["returnLayers"], [1, 2])
            self.assertAlmostEqual(row["returnLengthMm"], 1.6)
            self.assertGreater(row["resistanceOhm"], 0)
            self.assertGreater(row["inductanceH"], 0)
            self.assertGreater(row["capacitanceF"], 0)
            velocity = length * .001 / math.sqrt(row["inductanceH"] * row["capacitanceF"])
            self.assertAlmostEqual(velocity / c, 1 / math.sqrt(row["effectivePermittivity"]))
        self.assertAlmostEqual(rows[1]["effectivePermittivity"], (2*5 + 3*6 + 4*7) / 9)
        self.assertAlmostEqual(rows[0]["returnDistanceMm"], 2.)
        expected = mu_0 / math.pi * .52e-3 * math.acosh(2 / .254)
        self.assertAlmostEqual(rows[0]["inductanceH"] / expected, 1.)
        self.assertGreater(rows[2]["resistanceOhm"], rows[2]["returnResistanceOhm"])
        power, = self.rows("P", limit=3.905)
        self.assertAlmostEqual(power["lengthMm"], 1.6)
        self.assertAlmostEqual(power["areaMm2"], math.pi * .02 * (.254 - .02))
        self.assertAlmostEqual(power["resistanceOhm"], 2e-8 * 1600 / power["areaMm2"])
        self.assertEqual((self.plan, self.geometry), before)

    def test_only_a_frozen_plated_through_return_counts(self):
        for changes in (dict(layers=[15, 32]), dict(unusedInnerLayers=[31]), dict(plated=False), dict(id="")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.geometry["vias"][0] = fixture()[1]["vias"][0] | changes
                self.rows()
        self.geometry["vias"].clear()
        self.plan["vias"].append(dict(net="GND", layers=[1, 2], x=4.54/.0254, y=100, diameter=20, drill=10))
        with self.assertRaisesRegex(ValueError, "existing"):
            self.rows()

    def test_floating_or_split_copper_and_misbound_layers(self):
        self.geometry["lines"].pop()
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            self.rows()
        self.plan, self.geometry = fixture()
        for line in self.geometry["lines"][:2]:
            line["end"]["x"] = 4.
        with self.assertRaisesRegex(ValueError, "continuous"):
            self.rows()
        self.plan, self.geometry = fixture()
        self.plan["vias"][0]["layers"] = [31, 2]
        with self.assertRaisesRegex(ValueError, "track endpoints"):
            self.rows()

    def test_distance_and_drill_rules_are_independent(self):
        with self.assertRaisesRegex(ValueError, "distance"):
            self.rows("P", limit=3.904999)
        self.geometry["electricalIntent"]["nets"]["P"]["maxReturnViaDistanceMm"] = 3.904999
        with self.assertRaisesRegex(ValueError, "distance"):
            self.rows("P", limit=4)
        self.geometry["rules"]["hole_to_hole_mm"] = 1.747
        with self.assertRaisesRegex(ValueError, "hole clearance"):
            self.rows()

    def test_nearest_covered_existing_barrel_sets_the_loop(self):
        original = self.rows()[0]
        via, = self.geometry["vias"]
        self.geometry["vias"].append(dict(via, id="near", x=4.01))
        near = self.rows()[0]
        self.assertEqual(near["returnId"], "near")
        self.assertLess(near["inductanceH"], original["inductanceH"])
        self.assertGreater(near["capacitanceF"], original["capacitanceF"])
        self.assertEqual(near["resistanceOhm"], original["resistanceOhm"])
        self.geometry["vias"][1]["x"] = 3.9
        self.assertEqual(self.rows()[0], original)

    def test_single_strip_connecting_two_banks_is_real_copper(self):
        lines = self.geometry["lines"]
        for row in lines[:2]:
            row["start"]["x"] -= .3
            row["end"]["x"] -= .3
        with self.assertRaisesRegex(ValueError, "continuous"):
            self.rows()
        lines.append(dict(lines[0], start=dict(x=4.1, y=-2.55), end=dict(x=4.9, y=-2.55)))
        self.assertEqual(self.rows()[0]["returnId"], "existing")

    def test_no_hole_still_requires_grounded_projection(self):
        plan = dict(unit="mil", vias=[], lines=[dict(net="P", layer=1, x1=161, x2=198, y1=100, y2=100, width=5)])
        self.assertEqual(projection(plan, self.geometry, "P", aperture_mm=.5)[0]["uncoveredAxisMm"], 0)
        plan["lines"][0]["x2"] = 270
        with self.assertRaisesRegex(ValueError, "missing reference"):
            projection(plan, self.geometry, "P", aperture_mm=.5)
        self.geometry["lines"].pop()
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            projection(plan, self.geometry, "P", aperture_mm=.5)

    def test_stack_and_intent_must_match_frozen_copper(self):
        self.geometry["stackup"][2]["id"] = 17
        with self.assertRaisesRegex(ValueError, "physical copper order"):
            self.rows()
        self.plan, self.geometry = fixture()
        self.geometry["electricalIntent"]["nets"]["S"]["referenceLayers"] = [15, 31]
        with self.assertRaisesRegex(ValueError, "continuous"):
            self.rows()
        self.geometry.pop("electricalIntent")
        with self.assertRaisesRegex(ValueError, "electricalIntent"):
            self.rows()

    def test_intermediate_reference_copper_and_round_cap_clearance(self):
        for x in (1.5, 2.5):
            self.plan, self.geometry = fixture()
            for line in self.geometry["lines"][:2]:
                line["start"]["x"] = x
            with self.subTest(x=x), self.assertRaisesRegex(ValueError, "clearance"):
                self.rows()

    def test_missing_material_or_wrong_units_cannot_produce_estimates(self):
        for invalid in (0, True, math.nan, .064):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "plating"):
                self.rows(plating=invalid)
        self.plan["unit"] = "mm"
        with self.assertRaisesRegex(ValueError, "units"):
            self.rows()
        self.plan["unit"] = "mil"
        self.geometry["stackup"][3].pop("permittivity")
        with self.assertRaisesRegex(ValueError, "permittivity"):
            self.rows()
