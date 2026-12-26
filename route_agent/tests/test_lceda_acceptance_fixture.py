"""Acceptance source generation preserves the verified non-target copper."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import prepare_lceda_acceptance as fixture


def compact(value):
    return json.dumps(value, separators=(",", ":"))


def row(kind, identity, body, ticket=1):
    return {"type": kind, "id": identity, "ticket": ticket}, body


def source(records):
    return "|\n".join(compact(header) + "||" + compact(body) for header, body in records).encode()


class AcceptanceFixtureTests(unittest.TestCase):
    def setUp(self):
        self.base = [
            row("DOCHEAD", "board", {"docType": "PCB", "uuid": "four"}),
            row("LAYER", "[15]", {"use": True, "layerId": 15}),
            row("LAYER_PHYS", "[15]", {"zIndex": 1002, "thickness": 1.378}),
            row("RULE", '["RULE","RADIUS","viaSize"]', {"ruleContext": {"defRadius": 12.01, "defInner": 6.005}}),
            row("RULE", '["RULE","BLIND","blindVia"]', {"ruleContext": {"blinds": {"content": []}}}),
            row("RULE", '["RULE","AUTO_ROUTER","Common"]', {"ruleContext": {"layers": [1, 2, 12]}}),
            row("PAD", "pad", {"x": 1, "y": 2}),
            row("LINE", "guard", {"netName": "GND", "layerId": 1}),
        ]
        self.raw = source(self.base)
        self.route = [row("LINE", f"track{i}", {"netName": "V_LED", "layerId": 16}) for i in range(17)]
        self.route += [
            row("VIA", f"via{i}", {"netName": "GND", "viaType": "NORMAL", "ruleName": ""}) for i in range(4)
        ]
        self.rules = [{"name": "TopInner1", "staLayerId": 1, "endLayerId": 15}]

    def prepare(self, records, route=None):
        return fixture._modify(source(records), 12, self.route if route is None else route,
                               fixture._layout(self.raw), lambda layers, staggered: self.rules, compact)

    def test_preserves_router_default_and_imports_only_verified_copper(self):
        copied = list(self.base)
        copied[0] = row("DOCHEAD", "board", {"docType": "PCB", "uuid": "twelve"})
        copied[1] = row("LAYER", "[16]", {"use": True, "layerId": 16}, ticket=7)
        modified = self.prepare(copied)
        records = dict((fixture._key(header), body) for header, body in fixture._records(modified.decode()))
        get_rule = lambda group, name: records[("RULE", compact(["RULE", group, name]))]["ruleContext"]
        self.assertEqual(get_rule("AUTO_ROUTER", "Common")["layers"], [1, 2, 12])
        self.assertEqual(get_rule("RADIUS", "viaSize"), {"defRadius": 12, "defInner": 6})
        self.assertEqual(get_rule("BLIND", "blindVia")["blinds"]["content"], self.rules)
        old = fixture._copper(source(copied).decode())
        new = fixture._copper(modified.decode())
        self.assertEqual(len(new), len(old) + 21)
        self.assertEqual(old[("LINE", "guard")][1], new[("LINE", "guard")][1])
        additions = [(header, body) for key, (header, body) in new.items() if key not in old]
        self.assertEqual([header["ticket"] for header, _ in additions], list(range(8, 29)))
        self.assertNotIn("LED_X", {body["netName"] for _, body in additions})

    def test_rejects_changed_geometry_and_duplicate_copper(self):
        malformed = list(self.base)
        malformed[6] = row("PAD", "pad", {"x": 0, "y": 2})
        with self.assertRaisesRegex(ValueError, "layout"):
            self.prepare(malformed)
        with self.assertRaisesRegex(ValueError, "collides"):
            self.prepare(self.base, [*self.route, self.route[0]])

    def test_all_targets_preserves_only_original_copper(self):
        modified = fixture._modify(self.raw, 2, [], fixture._layout(self.raw),
                                   lambda *_: self.fail("two-layer route cannot have blind rules"), compact)
        self.assertEqual(fixture._copper(self.raw.decode()), fixture._copper(modified.decode()))
        records = dict((fixture._key(header), body) for header, body in fixture._records(modified.decode()))
        blind = records[("RULE", compact(["RULE", "BLIND", "blindVia"]))]
        self.assertEqual(blind["ruleContext"]["blinds"]["content"], [])

    def test_donor_source_and_persisted_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = Path(tmp)
            request = {"board": fixture.PCB, "files": {fixture.PCB: hashlib.sha256(self.raw).hexdigest()},
                       "nets": ["GND", "LED_X", "V_LED"]}
            (receipt / "request.json").write_text(json.dumps(request))
            (receipt / "original.epcb2").write_bytes(self.raw)
            (receipt / "base.json").write_text(json.dumps({"source": self.raw.decode()}))
            all_routed = self.base + self.route + [row("LINE", "target", {"netName": "LED_X", "layerId": 15})]
            (receipt / "reopened.json").write_text(json.dumps({"source": source(all_routed).decode()}))
            self.assertEqual(fixture._prewired(receipt, self.raw), self.route)
            with self.assertRaisesRegex(ValueError, "source differs"):
                fixture._prewired(receipt, b"other")
            all_routed[7] = row("LINE", "guard", {"netName": "V_LED", "layerId": 1})
            (receipt / "reopened.json").write_text(json.dumps({"source": source(all_routed).decode()}))
            with self.assertRaisesRegex(ValueError, "preserve"):
                fixture._prewired(receipt, self.raw)

    def test_requires_clean_controller_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            controller = root / "integrations/pcbworld-m1/project_route.py"
            controller.parent.mkdir(parents=True)
            controller.touch()
            response = {"ok": True, "reason": "verified", "retry": False, "run": root.name,
                        "summary": {"reopened": True, "drcAfter": 0, "ratlinesAfter": 0}}
            with patch.object(fixture.subprocess, "run") as call:
                call.return_value.stdout = json.dumps(response)
                fixture._recover(root, root, root / "python", root / "collector")
                self.assertIn("--recover", call.call_args.args[0])
                response["summary"]["drcAfter"] = 1
                call.return_value.stdout = json.dumps(response)
                with self.assertRaisesRegex(ValueError, "clean host recovery"):
                    fixture._recover(root, root, root / "python", root / "collector")
