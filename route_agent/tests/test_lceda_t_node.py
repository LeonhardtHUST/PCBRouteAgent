"""Proof boundaries for native T-node source-copy normalization."""
import copy
import runpy
import unittest
from pathlib import Path

_SCRIPT = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/normalize_lceda_t_node.py"))
prove_t_node = _SCRIPT["prove_t_node"]
prove_observations = _SCRIPT["prove_observations"]


def line(a, b, **changes):
    data = dict(partitionId="", groupId=0, netName="P04", layerId=1, width=10, locked=False, zIndex=-1,
                startX=a[0], startY=a[1], endX=b[0], endY=b[1])
    return dict(data, **changes)


def getter(identity, body):
    return dict(PrimitiveId=identity, PrimitiveType="Line", Net=body["netName"], Layer=body["layerId"],
                LineWidth=body["width"], PrimitiveLock=body["locked"], StartX=body["startX"],
                StartY=body["startY"], EndX=body["endX"], EndY=body["endY"])


def observation(records):
    state = {kind: [] for kind in ("Line", "Via", "Arc", "Pad", "Pour", "Poured", "Fill", "Region", "Polyline")}
    state["Line"] = [getter(identity, body) for (kind, identity), body in records.items() if kind == "LINE"]
    state["Via"] = [dict(PrimitiveId="unrelated-via", Net="OUT", X=11, Y=11)]
    return dict(state=state, layers=[1, 2], rules={"config": {}}, rats={"total": 0}, drc=[])


class TNodeTests(unittest.TestCase):
    def setUp(self):
        self.original = line((0, 0), (10, 10))
        self.branch = line((3, 3), (3, 0))
        self.split = [line((0, 0), (3, 3)), line((3, 3), (10, 10))]

    def test_exact_collinear_cover_and_real_branch(self):
        self.assertEqual(prove_t_node(self.original, self.branch, self.split), ["3", "3"])
        reversed_segments = [line((10, 10), (3, 3)), line((3, 3), (0, 0))]
        self.assertEqual(prove_t_node(self.original, self.branch, reversed_segments), ["3", "3"])

    def test_reject_gap_overlap_noncollinearity_or_changed_properties(self):
        for wrong in (
                [line((0, 0), (2, 2)), self.split[1]],
                [self.split[0], line((2, 2), (10, 10))],
                [self.split[0], line((3, 3), (11, 11))],
                [self.split[0], line((3, 3), (10, 10.000000000001))],
                [self.split[0], dict(self.split[1], width=9)],
                [self.split[0], dict(self.split[1], locked=True)],
                [self.split[0], dict(self.split[1], netName="OUT")],
                [self.split[0], dict(self.split[1], layerId=2)],
                [self.split[0], self.split[0]],
                [line((0, 0), (0, 0)), self.split[1]],
        ):
            with self.subTest(split=wrong), self.assertRaises(ValueError):
                prove_t_node(self.original, self.branch, wrong)
        for branch in (line((3, 3), (4, 4)), line((3, 3.000000000001), (3, 0)),
                       line((0, 0), (0, 2)), line((3, 3), (3, 0), layerId=2),
                       line((3, 3), (3, 0), netName="OUT")):
            with self.subTest(branch=branch), self.assertRaises(ValueError):
                prove_t_node(self.original, branch, self.split)

    def fixture(self):
        before = {("LINE", "merged"): self.original, ("LINE", "branch"): self.branch,
                  ("LINE", "other"): line((30, 30), (40, 40), netName="OUT"),
                  ("VIA", "unrelated-via"): {"netName": "OUT"}, ("RULE", "rule"): {"enabled": True}}
        after = {key: body for key, body in before.items() if key != ("LINE", "merged")}
        after.update({("LINE", identity): body for identity, body in zip(("first", "second"), self.split, strict=True)})
        return copy.deepcopy(before), copy.deepcopy(before), copy.deepcopy(after), observation(before), observation(after)

    def prove(self, *args):
        return prove_observations(*args, "merged", "branch", ("first", "second"))

    def test_exact_native_inventory_proof_and_unrelated_properties(self):
        args = self.fixture()
        proof = self.prove(*args)
        self.assertEqual(proof["junctionMil"], ["3", "3"])
        self.assertEqual(proof["removed"], {"id": "merged", "body": self.original})
        self.assertEqual([row["id"] for row in proof["added"]], ["first", "second"])
        active, before, after, first, second = self.fixture()
        second["state"]["Line"][-1]["StartX"] = 3.0000000000000004
        self.prove(active, before, after, first, second)

    def test_reject_unrelated_disk_source_or_getter_changes(self):
        for mutation in (
                lambda a, b, c, d, e: a["LINE", "other"].update(width=11),
                lambda a, b, c, d, e: c["RULE", "rule"].update(enabled=False),
                lambda a, b, c, d, e: c.pop(("LINE", "other")),
                lambda a, b, c, d, e: e["state"]["Line"][0].update(StartX=99),
                lambda a, b, c, d, e: e["state"]["Line"][-1].update(EndX=10.00001),
                lambda a, b, c, d, e: e["state"]["Via"][0].update(X=12),
                lambda a, b, c, d, e: e.update(rats={"total": 1}),
                lambda a, b, c, d, e: d["state"]["Line"].append(d["state"]["Line"][0]),
                lambda a, b, c, d, e: e["state"]["Line"].append(e["state"]["Line"][-1]),
        ):
            args = self.fixture()
            mutation(*args)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.prove(*args)

    def test_reject_reused_native_split_identity(self):
        active, before, after, first, second = self.fixture()
        with self.assertRaises(ValueError):
            prove_observations(active, before, after, first, second, "merged", "branch", ("first", "first"))
        before["LINE", "first"] = self.split[0]
        active["LINE", "first"] = self.split[0]
        with self.assertRaises(ValueError):
            self.prove(active, before, after, first, second)
