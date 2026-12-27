"""Exercise multilayer fixture authorization independently of PCBWorld and the editor."""
import json
import runpy
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

fixture = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/prepare_lceda_stack_scale.py"))
layer_key = fixture["_layer_key"]
stack_changes = fixture["_stack_changes"]
append_records = fixture["_append_records"]
target_routes = fixture["_target_routes"]
BLIND = ("RULE", '["RULE","BLIND","blindVia"]')
RADIUS = ("RULE", '["RULE","RADIUS","viaSize"]')


def original_records():
    records = {
        layer_key("LAYER_PHYS", 1): dict(thickness=1.379, zIndex=1000, material="copper"),
        layer_key("LAYER_PHYS", 361): dict(thickness=59.449, zIndex=1001, material="FR4"),
        layer_key("LAYER_PHYS", 2): dict(thickness=1.378, zIndex=9000, material="copper"),
        layer_key("LAYER", 361): dict(layerId=361, layerName="Dielectric1", layerType="DIELECTRIC"),
        BLIND: dict(ruleState="DEFAULT", ruleContext={"blinds": {"content": []}}),
        RADIUS: dict(ruleState="DEFAULT", ruleContext={"defRadius": 12.0079, "defInner": 6.0039}),
        ("LINE", "outer"): dict(netName="GND", layerId=1),
        ("VIA", "existing"): dict(netName="GND", holeDiameter=12.0078, viaDiameter=24.0158),
        ("COMPONENT", "device"): dict(layerId=2),
    }
    for layer in range(15, 33):
        records[layer_key("LAYER", layer)] = dict(
            layerId=layer, layerType="SIGNAL", use=False, show=False, locked=False,
            inactiveColor="#a.492f" if layer == 24 else "#15492f")
    return records


def physical_thickness(records):
    return sum(Decimal(str(body["thickness"]))
               for (kind, _), body in records.items() if kind == "LAYER_PHYS")


def row(kind, ticket, body, identity=None):
    header = dict(type=kind, ticket=ticket)
    if identity is not None:
        header["id"] = identity
    return (json.dumps(header) + "||" + json.dumps(body) + "|\n").encode()


class StackFixtureTests(unittest.TestCase):
    def test_enable_inner_signal_layers_with_original_total_thickness(self):
        before = original_records()
        original = deepcopy(before)
        for layers in (4, 6, 8, 10, 12):
            with self.subTest(layers=layers):
                changes, order, chain = stack_changes(before, layers, [1, 2])
                final = {**before, **changes}
                inner = list(range(15, layers + 13))
                self.assertEqual(order, [1, *inner, 2])
                self.assertEqual(physical_thickness(final), physical_thickness(before))
                self.assertEqual(before, original)
                self.assertEqual(final[layer_key("LAYER_PHYS", 1)], original[layer_key("LAYER_PHYS", 1)])
                self.assertEqual(final[layer_key("LAYER_PHYS", 2)], original[layer_key("LAYER_PHYS", 2)])
                self.assertEqual(final[RADIUS], original[RADIUS])
                for kind, identifier in (("LINE", "outer"), ("VIA", "existing"), ("COMPONENT", "device")):
                    self.assertEqual(final[kind, identifier], original[kind, identifier])
                    self.assertNotIn((kind, identifier), changes)
                self.assertEqual([layer for layer in range(15, 33)
                                  if final[layer_key("LAYER", layer)]["use"]], inner)
                for index, layer in enumerate(inner):
                    self.assertTrue(final[layer_key("LAYER", layer)]["show"])
                    self.assertEqual(final[layer_key("LAYER_PHYS", layer)]["zIndex"], 1002 + index * 2)
                    dielectric = final[layer_key("LAYER_PHYS", 362 + index)]
                    self.assertEqual(dielectric["zIndex"], 1003 + index * 2)
                    self.assertGreater(dielectric["thickness"], 0)
                expected = ["TopInner1", f"Inner1Inner{layers - 2}", f"TopInner{layers - 2}"]
                self.assertEqual(chain, expected)
                self.assertEqual(final[BLIND]["ruleContext"]["blinds"]["content"], [
                    dict(name=name, staLayerId=start, endLayerId=end, viaSizeRule="viaSize")
                    for name, (start, end) in zip(expected, [(1, 15), (15, inner[-1]), (1, inner[-1])], strict=True)])
                self.assertEqual(final[layer_key("LAYER", 24)]["inactiveColor"],
                                 "#15492f" if layers == 12 else "#a.492f")

    def test_high_layer_derivatives_only_allow_through_vias(self):
        for count in range(14, 21, 2):
            source = original_records()
            updates, order, names = stack_changes(source, count, [1, 2])
            self.assertEqual(len(order), count)
            self.assertEqual(order[-2], count + 12)
            self.assertEqual(names, [])
            self.assertNotIn(BLIND, updates)
            self.assertNotIn(RADIUS, updates)
            self.assertEqual(physical_thickness(source | updates), physical_thickness(source))
            for (kind, key), body in updates.items():
                if kind == "LAYER_PHYS" and json.loads(key)[1] >= 361:
                    self.assertGreater(body["thickness"] * 25.4, 50)

    def test_reject_unsupported_source_or_stack(self):
        for layers, order in ((2, [1, 2]), (5, [1, 2]), (22, [1, 2]), (4, [1, 15, 16, 2])):
            with self.subTest(layers=layers, order=order), self.assertRaises(ValueError):
                stack_changes(original_records(), layers, order)
        for key, change in (
            (layer_key("LAYER", 15), {"use": True}),
            (layer_key("LAYER", 15), {"locked": True}),
            (layer_key("LAYER", 15), {"layerType": "PLANE"}),
            (layer_key("LAYER_PHYS", 361), {"thickness": 1.0}),
            (BLIND, {"ruleContext": {"blinds": {"content": [{"name": "existing"}]}}}),
        ):
            records = original_records()
            records[key].update(change)
            with self.subTest(key=key, change=change), self.assertRaises(ValueError):
                stack_changes(records, 4, [1, 2])

    def test_append_only_target_board_document(self):
        board = row("DOCHEAD", 4, dict(docType="PCB", uuid="board"))
        track = row("LINE", 5, {"netName": "GND"}, "track")
        via = row("VIA", 6, {"netName": "GND"}, "via")
        footprint = row("DOCHEAD", 12, dict(docType="FOOTPRINT", uuid="fp"))
        pad = row("PAD", 13, {"num": "1"}, "pad")
        source = board + track + via + footprint + pad
        replacements = {("LAYER", "new"): {"use": True}}
        appended = b'{"type":"LAYER","id":"new","ticket":14}||{"use":true}|\n'
        self.assertEqual(append_records(source, "board", replacements),
                         board + track + via + appended + footprint + pad)
        self.assertEqual(append_records(footprint + pad + board + track + via, "board", replacements),
                         footprint + pad + board + track + via + appended)
        with self.assertRaisesRegex(ValueError, "missing"):
            append_records(source, "unknown", replacements)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            append_records(source + board, "board", replacements)

    def test_exact_target_routes(self):
        active = {
            ("LINE", "chain_line"): {"netName": "chain"},
            ("VIA", "chain_via"): {"netName": "chain"},
            ("LINE", "manual_cut"): {"netName": "manual"},
            ("LINE", "manual_keep"): {"netName": "manual"},
            ("LINE", "other_cut"): {"netName": "other"},
            ("LINE", "untargeted"): {"netName": "untargeted"},
        }
        routes = [dict(net=active[key]["netName"],
                       remove=[dict(type=key[0], id=key[1], body=active[key])])
                  for key in [("LINE", "other_cut"), ("LINE", "manual_cut"), ("LINE", "chain_line")]]
        original = deepcopy(active)
        result = target_routes(routes, active, 3, "chain", "manual")
        self.assertEqual([route["net"] for route in result], ["chain", "manual", "other"])
        self.assertEqual({cut["id"] for cut in result[0]["remove"]}, {"chain_line", "chain_via"})
        self.assertEqual(result[1:], [routes[1], routes[0]])
        self.assertEqual(active, original)
        for count, chain, manual in ((2, "missing", "manual"), (2, "chain", "chain"),
                                     (1, "chain", "manual"), (4, "chain", "manual"),
                                     (33, "chain", "manual")):
            with self.subTest(count=count, chain=chain, manual=manual), self.assertRaises(ValueError):
                target_routes(routes, active, count, chain, manual)
        with self.assertRaisesRegex(ValueError, "distinct"):
            target_routes(routes + [routes[0]], active, 2, "chain", "manual")


if __name__ == "__main__":
    unittest.main()
