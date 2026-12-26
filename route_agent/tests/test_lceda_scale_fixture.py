"""Ensure intentional real-board fixture cuts preserve unrelated source records."""
import json
import runpy
import unittest
from pathlib import Path

fixture = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/prepare_lceda_scale_copy.py"))
select_cuts = fixture["select_cuts"]
insert_tombstones = fixture["insert_tombstones"]


def row(kind, ticket, body, identity=None):
    header = dict(type=kind, ticket=ticket)
    if identity is not None:
        header["id"] = identity
    return (json.dumps(header) + "||" + json.dumps(body) + "|\n").encode()


class ScaleFixtureTests(unittest.TestCase):
    def test_exact_target_selection(self):
        a, b, c = {"netName": "A", "width": 6}, {"netName": "B", "width": 5}, {"netName": "C"}
        active = {("LINE", "a"): a, ("LINE", "b"): b, ("LINE", "c"): c}
        routes = [dict(net="A", remove=[dict(type="LINE", id="a", body=a)]),
                  dict(net="B", remove=[dict(type="LINE", id="b", body=b)])]
        manifest = dict(version=1, cutRoutes=routes)
        self.assertEqual(select_cuts(manifest, 2, active),
                         (["A", "B"], {("LINE", "a"): a, ("LINE", "b"): b}))
        for wrong in (
            dict(routes[1], net="A"),
            dict(routes[1], net="C"),
            dict(routes[1], remove=[dict(type="LINE", id="b", body={"netName": "B", "width": 4})]),
            dict(routes[1], remove=[dict(type="LINE", id="c", body=c)]),
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                select_cuts(dict(manifest, cutRoutes=[routes[0], wrong]), 2, active)

    def test_delete_records_in_correct_document(self):
        first = row("DOCHEAD", 5, dict(docType="PCB", uuid="board")) + row("LINE", 6, {"netName": "A"}, "a")
        second = row("DOCHEAD", 9, dict(docType="FOOTPRINT", uuid="fp")) + row("PAD", 10, {"num": "1"}, "p")
        expected = b'{"type":"LINE","ticket":11,"id":"a"}|||\n'
        self.assertEqual(insert_tombstones(first + second, "board", {("LINE", "a"): {}}),
                         first + expected + second)
        self.assertEqual(insert_tombstones((second + first).rstrip(b"\n"), "board", {("LINE", "a"): {}}),
                         second + first + expected)
        with self.assertRaisesRegex(ValueError, "missing PCB"):
            insert_tombstones(first + second, "unknown", {("LINE", "a"): {}})
