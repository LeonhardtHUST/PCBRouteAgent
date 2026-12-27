import json
import unittest

from shapely import Point

from scripts import lceda_rfsoc_route_plan as route


class NativeRouteTests(unittest.TestCase):
    def test_reject_stale_snapshot_missing_disk_obstacle(self):
        header = '{"type":"DOCHEAD"}||' + json.dumps(dict(uuid=route.uid(route.BOARD))) + '|\n'
        row = dict(layerId=1, netName="GND", startX=-2202, startY=-1260, endX=-2184, endY=-1260, width=15)
        stale = dict(source=header, state=dict(Line=[], Pad=[], Via=[]))
        with self.assertRaisesRegex(ValueError, "missing line"):
            route.bind_obstacles(header + '{"type":"LINE","id":"g"}||' + json.dumps(row) + '|\n', stale)

    def test_paired_escape_and_obstacle(self):
        paths = next(route.candidates(12))
        skew, gap, lengths = route.score(paths, [])
        self.assertEqual(len(paths), 9)
        self.assertGreater(gap, 3.5)
        self.assertLess(skew, .001)
        self.assertAlmostEqual(lengths[route.P], lengths[route.N])
        segment = paths[1]
        obstacle = Point(segment["x1"], (segment["y1"] + segment["y2"]) / 2)
        self.assertLess(route.score(paths, [("GND", obstacle, 5)])[1], 0)

    def test_cut_binds_every_line_and_keeps_other_records(self):
        header = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"b"}|\n'
        protected = '{"type":"POURED"}||{"copper":true}|\n'
        nets = [route.P, route.N, route.XA]
        original = [dict(type="LINE", id=str(i), body=dict(netName=nets[i%3], layerId=1, locked=False, width=4.2))
                    for i in range(10)]
        rows = [json.dumps(dict(type="LINE", id=r["id"])) + "||" + json.dumps(r["body"]) + "|\n" for r in original]
        proof = dict(sourceSha256=route.BOARD, nets=nets, pcb="b", removed=10,
                     originalRoutes=[dict(net=name, original=original[i::3]) for i, name in enumerate(nets)])
        board = header + "".join(rows) + protected
        self.assertEqual(route.cut(board, proof), header + protected)
        for changed in (board.replace("4.2", "4.3"), board.replace(rows[0], "")):
            with self.assertRaises(ValueError):
                route.cut(changed, proof)
        for key, value in (("netName", "GND"), ("layerId", 2), ("locked", True)):
            original[0]["body"][key] = value
            with self.assertRaisesRegex(ValueError, "unauthorized"):
                route.cut(board, proof)
            original[0]["body"][key] = dict(netName=route.P, layerId=1, locked=False)[key]
