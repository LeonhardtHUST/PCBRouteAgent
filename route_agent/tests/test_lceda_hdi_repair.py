"""A solver may only use the proposed bridges if the trusted editor sample matches."""
import unittest
from copy import deepcopy

from scripts.lceda_hdi_repair import reconcile


class Readback(unittest.TestCase):
    def setUp(self):
        state = {kind: [] for kind in ("Arc", "Pad", "Pour", "Poured", "Fill", "Region", "Polyline")}
        state.update(Line=[dict(PrimitiveId="protected", Net="P")], Via=[dict(PrimitiveId="via", Net="P")],
                     Component=[dict(PrimitiveId="C", Component=dict(uuid="C1"), Footprint=dict(uuid="F1"))])
        self.before = dict(rats=dict(hasMore=False, total=0, items=[]), drc=[], layers=[16], rules={}, state=state)
        self.lines = [dict(net="GND", layer=16, width=26, x1=735, x2=809, y1=300, y2=300)]
        self.after = deepcopy(self.before)
        self.after["state"]["Line"].append(dict(PrimitiveId="new", PrimitiveLock=False, PrimitiveType="Line",
                                                 Net="GND", Layer=16, StartX=735, EndX=809.0000000001,
                                                 StartY=300, EndY=300, LineWidth=26))

    def test_reconcile_by_identity_and_geometry(self):
        self.after["state"]["Line"].reverse()
        self.after["state"]["Component"][0]["Footprint"]["libraryUuid"] = "copied"
        reconcile(self.before, self.after, self.lines)
        self.assertEqual(len(self.before["state"]["Line"]), 1)
        self.after["state"]["Component"][0]["Footprint"]["uuid"] = "changed"
        with self.assertRaisesRegex(ValueError, "Component"):
            reconcile(self.before, self.after, self.lines)

    def test_reject_mismatched_or_incomplete_copper(self):
        for change in [dict(Layer=31), dict(EndX=809.0001), dict(Net="P"), dict(PrimitiveLock=True),
                       dict(PrimitiveId="protected"), dict(LineWidth=float("nan"))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                sample = deepcopy(self.after)
                sample["state"]["Line"][-1].update(change)
                reconcile(self.before, sample, self.lines)
        for kind in ("Via", "Line"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                sample = deepcopy(self.after)
                sample["state"][kind][0]["Net"] = "other"
                reconcile(self.before, sample, self.lines)
        with self.assertRaises(ValueError):
            reconcile(self.before, self.after, self.lines*2)

    def test_reject_incomplete_or_unclean_check(self):
        for changes in [dict(rats=dict(hasMore=True, total=0, items=[])), dict(drc=[{}]),
                        dict(layers=[]), dict(rules=dict(clearance=0))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                reconcile(self.before, dict(self.after, **changes), self.lines)
