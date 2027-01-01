"""Native IPC regression for the exchange profile, using World's compact v1 fixture."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from route_agent.integrations.lceda import multi, planning


def crossing(root):
    """Make a short SCL crossing where protected bottom copper blocks its via escape."""
    source = Path(os.environ["PCBWORLD_ROOT"]) / "tests/lceda/fixtures/agent-v1"
    snapshot = json.loads((source / "snapshot.json").read_bytes())
    request = json.loads((source / "request.json").read_bytes())
    records = [[json.loads(s) for s in row[:-1].split("||")]
               for row in (source / "board.epcb2").read_text().splitlines()]
    snapshot["nets"].append("SCL")
    records.append([dict(type="NET", id=json.dumps(["NET", "SCL"])), {}])
    # SDA runs nearly edge to edge on top. Keep the fixture's GND line and via.
    components = {h["id"]: b for h, b in records if h["type"] == "COMPONENT"}
    for pad, x in zip(snapshot["pads"], (-468, 468), strict=True):
        components[pad["PrimitiveId"].removesuffix("p1")]["x"] = pad["X"] = x
    for i, y in enumerate((68, 132), 3):
        cid = f"c{i}"
        records.extend([
            (dict(type="COMPONENT", id=cid), dict(components["c1"], x=0, y=y)),
            (dict(type="PAD_NET", id=json.dumps(["PAD_NET", cid, "1", "p1"])), dict(padNet="SCL")),
            (dict(type="ATTR", id=cid+"a"), dict(parentId=cid, key="Footprint", value="fp")),
            (dict(type="ATTR", id=cid+"b"), dict(parentId=cid, key="Designator", value=f"U{i}")),
        ])
        snapshot["components"].append(dict(snapshot["components"][0], PrimitiveId=cid, Designator=f"U{i}"))
        snapshot["pads"].append(dict(snapshot["pads"][0], PrimitiveId=cid+"p1", X=0, Y=y, Net="SCL"))
    records.append((dict(type="LINE", id="l2"), dict(layerId=2, netName="GND", startX=-110, startY=132,
                                                    endX=110, endY=132, width=24)))
    snapshot["lines"].append(dict(PrimitiveId="l2", Layer=2, Net="GND", StartX=-110, StartY=132,
                                  EndX=110, EndY=132, LineWidth=24))
    raw = "".join(json.dumps(dict(h, ticket=i)) + "||" + json.dumps(b) + "|\n"
                  for i, (h, b) in enumerate(records, 1)).encode()
    (root / "board.epcb2").write_bytes(raw)
    snapshot["sourceDigest"] = hashlib.sha256(raw).hexdigest()
    request.update(nets=["SDA", "SCL"], netRoutes=[dict(net=n) for n in ("SDA", "SCL")],
                   sourceDigest=snapshot["sourceDigest"])
    (root / "snapshot.json").write_text(json.dumps(snapshot))
    path = root / "request.json"
    path.write_text(json.dumps(request))
    return path


class NativeCrossing(unittest.TestCase):
    def test_blocked_second_net(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = crossing(root)
        with patch.object(multi, "_MAX_BACKTRACKS", 0), self.assertRaisesRegex(multi.SearchExhausted, "SCL"):
            planning.plan(request, root / "greedy")
        self.assertFalse((root / "greedy/delta.json").exists())
        result = planning.plan(request, root / "retry")
        replay = planning.verify_plan(request, root / "retry")
        self.assertEqual(replay["report"], result["report"])
        self.assertEqual(replay["report"]["protected"], dict(lines=2, vias=1))
        self.assertEqual(replay["report"]["airwires"], [2, 0])
        self.assertEqual([(v["net"], v["layers"]) for v in result["plan"]["vias"]], [("SDA", [1, 2])] * 2)
        self.assertEqual({(r["net"], r["layer"]) for r in result["plan"]["lines"]},
                         {("SDA", 1), ("SDA", 2), ("SCL", 1)})
