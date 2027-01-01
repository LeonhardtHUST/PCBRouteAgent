"""Native IPC regression for the exchange profile, using World's compact v1 fixture."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from route_agent.integrations.lceda import multi, planning


def crossing(root, *, double=False):
    """Make a short SCL crossing where protected bottom copper blocks its via escape."""
    source = Path(os.environ["PCBWORLD_ROOT"]) / "tests/lceda/fixtures/agent-v1"
    snapshot = json.loads((source / "snapshot.json").read_bytes())
    request = json.loads((source / "request.json").read_bytes())
    records = [[json.loads(s) for s in row[:-1].split("||")]
               for row in (source / "board.epcb2").read_text().splitlines()]
    nets = ["SDA", "AUX", "SCL"]
    for net in nets[1:]:
        snapshot["nets"].append(net)
        records.append([dict(type="NET", id=json.dumps(["NET", net])), {}])
    # SDA runs nearly edge to edge on top. Keep the fixture's GND line and via.
    components = {h["id"]: b for h, b in records if h["type"] == "COMPONENT"}
    for pad, x in zip(snapshot["pads"], (-468, 468), strict=True):
        components[pad["PrimitiveId"].removesuffix("p1")]["x"] = pad["X"] = x
    # Move AUX across SCL to force a second obstruction on the same corridor.
    aux = [(-468, 160), (468, 160)] if double else [(-380, -350), (-200, -350)]
    end = 192 if double else 132
    pads = [("AUX", x, y) for x, y in aux] + [("SCL", 0, 68), ("SCL", 0, end)]
    for i, (net, x, y) in enumerate(pads, 3):
        cid = f"c{i}"
        records.extend([
            (dict(type="COMPONENT", id=cid), dict(components["c1"], x=x, y=y)),
            (dict(type="PAD_NET", id=json.dumps(["PAD_NET", cid, "1", "p1"])), dict(padNet=net)),
            (dict(type="ATTR", id=cid+"a"), dict(parentId=cid, key="Footprint", value="fp")),
            (dict(type="ATTR", id=cid+"b"), dict(parentId=cid, key="Designator", value=f"U{i}")),
        ])
        snapshot["components"].append(dict(snapshot["components"][0], PrimitiveId=cid, Designator=f"U{i}"))
        snapshot["pads"].append(dict(snapshot["pads"][0], PrimitiveId=cid+"p1", X=x, Y=y, Net=net))
    records.append((dict(type="LINE", id="l2"), dict(layerId=2, netName="GND", startX=-110, startY=end,
                                                    endX=110, endY=end, width=24)))
    snapshot["lines"].append(dict(PrimitiveId="l2", Layer=2, Net="GND", StartX=-110, StartY=end,
                                  EndX=110, EndY=end, LineWidth=24))
    raw = "".join(json.dumps(dict(h, ticket=i)) + "||" + json.dumps(b) + "|\n"
                  for i, (h, b) in enumerate(records, 1)).encode()
    (root / "board.epcb2").write_bytes(raw)
    snapshot["sourceDigest"] = hashlib.sha256(raw).hexdigest()
    request.update(nets=nets, netRoutes=[dict(net=n) for n in nets],
                   sourceDigest=snapshot["sourceDigest"])
    (root / "snapshot.json").write_text(json.dumps(snapshot))
    path = root / "request.json"
    path.write_text(json.dumps(request))
    return path


class NativeCrossing(unittest.TestCase):
    def test_replayed_aux_remembers_scl_after_sda_changes(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = crossing(root, double=True)
        with patch.object(multi, "_MAX_BACKTRACKS", 2):
            with patch.object(multi, "_pressure", return_value=0), self.assertRaisesRegex(multi.SearchExhausted, "SCL"):
                planning.plan(request, root / "forget")
            self.assertFalse((root / "forget/delta.json").exists())
            with patch.object(multi, "_ordinary", wraps=multi._ordinary) as ordinary:
                result = planning.plan(request, root / "retry")
        nets = ["SDA", "AUX", "SCL"]
        self.assertEqual([call.args[3]["net"] for call in ordinary.call_args_list], nets + nets[1:] + nets)
        report = planning.verify_plan(request, root / "retry")["report"]
        self.assertEqual(report, result["report"])
        self.assertEqual(report["protected"], dict(lines=2, vias=1))
        self.assertEqual(report["airwires"], [3, 0])
        self.assertEqual(report["added"], dict(lines=7, vias=4))
        self.assertEqual({r["net"] for r in result["plan"]["lines"] if r["layer"] == 2}, {"SDA", "AUX"})

    def test_blocked_scl_retries_sda_before_unrelated_aux(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = crossing(root)
        with patch.object(multi, "_MAX_BACKTRACKS", 0), self.assertRaisesRegex(multi.SearchExhausted, "SCL"):
            planning.plan(request, root / "greedy")
        self.assertFalse((root / "greedy/delta.json").exists())
        with patch.object(multi, "_ordinary", wraps=multi._ordinary) as ordinary:
            result = planning.plan(request, root / "retry")
        nets = ["SDA", "AUX", "SCL"]
        self.assertEqual([call.args[3]["net"] for call in ordinary.call_args_list], nets * 2)
        replay = planning.verify_plan(request, root / "retry")
        self.assertEqual(replay["report"], result["report"])
        self.assertEqual(replay["report"]["netRoutes"], [dict(net=n) for n in nets])
        self.assertEqual(replay["report"]["protected"], dict(lines=2, vias=1))
        self.assertEqual(replay["report"]["airwires"], [3, 0])
        self.assertEqual(replay["report"]["perNet"]["AUX"], dict(airwires=[1, 0], padGroups=[2, 1]))
        self.assertEqual([(v["net"], v["layers"]) for v in result["plan"]["vias"]], [("SDA", [1, 2])] * 2)
        self.assertEqual({(r["net"], r["layer"]) for r in result["plan"]["lines"]},
                         {("SDA", 1), ("SDA", 2), ("AUX", 1), ("SCL", 1)})
