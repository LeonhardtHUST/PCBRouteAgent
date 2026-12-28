"""Synthetic reopened LCEDA records. All geometry uses mil, rule getters use mm."""
import json
import math
import unittest
from copy import deepcopy

from shapely import LineString, Point

from route_agent.integrations.lceda import repair


def encoded(rows):
    return "".join(json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(row) + "|\n"
                   for (kind, key), row in rows.items())


def fixture():
    mil = repair.MIL
    rows = {("DOCHEAD", ""): dict(docType="PCB", uuid="board")}
    for name in ("s", "p"):
        rows["NET", json.dumps(["NET", name])] = {}
    state = dict(Line=[], Pad=[], Via=[], Arc=[], Region=[], Fill=[])
    config = dict(Spacing={}, Physics={})
    layers, safe, tables = [], [], {}
    labels = ["Track", "SMD Pad", "TH Pad", "Via", "Copper/Plane Zone", "Board Outline", "Hole"]
    for i in (1, 15, 16, 2):
        layers.append(dict(id=i, type="SIGNAL", layerStatus=1, locked=False))
        rows["LAYER", str(i)] = dict(layerId=i, layerType="SIGNAL", use=True, locked=False)
        rows["LAYER_PHYS", json.dumps(["LAYER_PHYS", i])] = dict(thickness=1, zIndex=len(layers))
        gaps = [3.5, 3.5, 3.5, 3.5, 8, 10, 5]
        matrix = [[g] * min(j + 1, len(labels) - 1) for j, g in enumerate(gaps)]
        safe.append(dict(layerId=i, isOpen=True, content=matrix))
        tables[str(i)] = dict(status=1, content=[[g * mil for g in row] for row in matrix])

    def rule(section, label, kind, saved, **live):
        rows["RULE", json.dumps(["RULE", kind, kind])] = dict(ruleState="DEFAULT", ruleContext=dict(unit="mm", **saved))
        config[section][label] = {kind: dict(isSetDefault=True, unit="mm", **live)}

    rule("Spacing", "Safe Spacing", "SAFE", dict(isForAll="LAYERED", safeSpacing=safe),
         column=labels[:-1], row=labels, status=1, tables=tables)
    rule("Spacing", "Other Spacing", "OTHER", dict(holeClearance=8), form=dict(hole2Hole=8 * mil))
    rule("Physics", "Track", "TRACK", dict(track=dict(isOpen=True, content=[dict(layerId=1, stroMin=3, stroMax=12)])),
         form=dict(status=1, data={"1": dict(minValue=3 * mil, maxValue=12 * mil)}))
    rule("Physics", "Via Size", "RADIUS", dict(minRadius=9, maxRadius=20, minInner=3.95, maxInner=8),
         form=dict(viaInnerdiameterMin=7.9 * mil, viaInnerdiameterMax=16 * mil,
                   viaOuterdiameterMin=18 * mil, viaOuterdiameterMax=40 * mil))
    rows["POLY", "outline"] = dict(layerId=11, width=1, path=[-100, -100, "L", 200, -100, 200, 200, -100, 200, -100, -100])
    rows["VIA", "v"] = dict(netName="p", centerX=20, centerY=70, viaType="NORMAL", locked=False, ruleName="",
                            holeDiameter=4.5, viaDiameter=18, unusedInnerLayers=[15])
    state["Via"].append(dict(PrimitiveId="v", Net="p", X=20, Y=70, ViaType=0, PrimitiveLock=False,
                             HoleDiameter=4.6, Diameter=18))
    rows["LINE", "t"] = dict(startX=100, startY=0, endX=0, endY=0, layerId=15, netName="s", locked=False, width=4)
    state["Line"].append(dict(PrimitiveId="t", StartX=100, StartY=0, EndX=0, EndY=0, Layer=15, Net="s", PrimitiveLock=False, LineWidth=4))
    via = dict(globalIndex="0", obj1="v", name="RADIUS", layerIds=[12], isBlind=False, violationType=2,
               position=dict(x=2, y=7), radius=.225, minRadius=.395, maxRadius=.8)
    leaves = [dict(globalIndex="0", errorObjType="Via Size", objs=["v"], ruleName="RADIUS",
                   explanation=dict(errData=via, param=dict(outerOrInner="inner")))]
    for key, x in (("a", 30), ("b", 70)):
        rows["PAD", key] = dict(centerX=x, centerY=14.23, layerId=12, netName="p", plated=True, padOffsetX=0, padOffsetY=0,
                                defaultPad=dict(padType="ELLIPSE", width=20, height=20), specialPad=[],
                                hole=dict(holeType="ROUND", width=10, height=10))
        state["Pad"].append(dict(PrimitiveId=key, Net="p", X=x, Y=14.2, Layer=12, Pad=["ELLIPSE", 20, 20], Metallization=True))
        data = dict(globalIndex=key, obj1="t", obj2=key, obj1Type="Track", obj2Type="TH Pad", layerIds=[15],
                    name="SAFE", clearance=.35, minDistance=.223)
        leaves.append(dict(globalIndex=key, errorObjType="TH Pad to Track", objs=["t", key], ruleName="SAFE", explanation=dict(errData=data)))
    snapshot = dict(source=encoded(rows), state=state, rules=dict(config=config), layers=layers, drc=[dict(list=[dict(list=leaves)])])
    return rows, snapshot, leaves


class RepairTests(unittest.TestCase):
    def test_drc_selects_drill_and_two_local_45_degree_bypasses(self):
        rows, snapshot, leaves = fixture()
        baseline = deepcopy(snapshot)
        result = repair.plan(snapshot, encoded(rows))
        self.assertEqual(snapshot, baseline)
        self.assertEqual(result["drills"], {"v": 8})
        lines = result["replacements"]["t"]
        self.assertEqual(len(lines), 9)
        cursor = (100, 0)
        for item in lines:
            self.assertEqual((item["x1"], item["y1"]), cursor)
            self.assertEqual((item["net"], item["width"], item["layer"]), ("s", 4, 15))
            cursor = item["x2"], item["y2"]
            self.assertTrue(all(round(v, 4) == v for v in cursor))
            if item["y1"] != item["y2"]:
                self.assertAlmostEqual(abs(item["x1"] - item["x2"]), abs(item["y1"] - item["y2"]))
        self.assertEqual(cursor, (0, 0))
        path = LineString([(100, 0)] + [(r["x2"], r["y2"]) for r in lines])
        for x in (30, 70):
            self.assertGreaterEqual(path.distance(Point(x, 14.23)) - 12, 3.5)
        self.assertEqual(path.distance(Point(50, 0)), 0)
        leaves.clear()
        self.assertEqual(repair.plan(snapshot, encoded(rows)), dict(drills={}, replacements={}))

    def test_rotated_footprint_uses_disk_precision(self):
        rows, snapshot, leaves = fixture()
        expected = repair.plan(snapshot, encoded(rows))
        body = rows.pop(("PAD", "a"))
        body.update(centerX=10, centerY=0)
        footprint = encoded({("DOCHEAD", ""): dict(docType="FOOTPRINT", uuid="fp"), ("PAD", "1"): body})
        rows["ATTR", "attr"] = dict(parentId="c", key="Footprint", value="fp")
        rows["COMPONENT", "c"] = dict(layerId=1, angle=270, x=30, y=24.23)
        rows["PAD_NET", json.dumps(["PAD_NET", "c", "1", "1"])] = dict(padNet="p")
        snapshot["state"]["Pad"][0]["PrimitiveId"] = "c1"
        leaves[1]["objs"][1] = leaves[1]["explanation"]["errData"]["obj2"] = "c1"
        snapshot["source"] = encoded(rows)
        self.assertEqual(repair.plan(snapshot, footprint + encoded(rows)), expected)

    def test_reject_stale_evidence_and_rule_changes(self):
        for which in ("stack", "net", "line", "pad", "drill", "rule", "spacing", "duplicate", "gap", "blind"):
            with self.subTest(which=which), self.assertRaises(ValueError):
                rows, snapshot, leaves = fixture()
                if which == "stack":
                    rows["LAYER_PHYS", json.dumps(["LAYER_PHYS", 15])]["thickness"] = 2
                elif which == "net":
                    snapshot["state"]["Line"][0]["Net"] = "S"
                elif which == "line":
                    rows["LINE", "t"]["endX"] = .01
                elif which == "pad":
                    snapshot["state"]["Pad"][0]["X"] += .2
                elif which == "drill":
                    leaves[0]["explanation"]["errData"]["radius"] = .23
                elif which == "rule":
                    snapshot["rules"]["config"]["Physics"]["Via Size"]["RADIUS"]["form"]["viaInnerdiameterMin"] = .1
                elif which == "spacing":
                    snapshot["rules"]["config"]["Spacing"]["Safe Spacing"]["SAFE"]["tables"]["15"]["content"][2][0] = .01
                elif which == "duplicate":
                    leaves.append(leaves[-1])
                elif which == "gap":
                    leaves[1]["explanation"]["errData"]["minDistance"] = .1
                else:
                    leaves[0]["explanation"]["errData"]["isBlind"] = True
                repair.plan(snapshot, encoded(rows))

    def test_reject_locked_copper_and_conflicts(self):
        for which, message in (("line", "PTH"), ("via", "drill"), ("track", "blocked by Track"),
                               ("adjacent", "blocked by Via"), ("hole", "drill clearance")):
            with self.subTest(which=which), self.assertRaisesRegex(ValueError, message):
                rows, snapshot, leaves = fixture()
                state = snapshot["state"]
                if which in ("line", "via"):
                    kind, key = ("LINE", "t") if which == "line" else ("VIA", "v")
                    rows[kind, key]["locked"] = state[kind.title()][0]["PrimitiveLock"] = True
                elif which == "track":
                    rows["LINE", "n"] = dict(rows["LINE", "t"], netName="p", startY=-8, endY=-8)
                    state["Line"].append(dict(state["Line"][0], PrimitiveId="n", Net="p", StartY=-8, EndY=-8))
                else:
                    y = -15 if which == "adjacent" else -10
                    rows["VIA", "v"].update(centerX=30, centerY=y)
                    state["Via"][0].update(X=30, Y=y)
                    leaves[0]["explanation"]["errData"]["position"].update(x=3, y=y / 10)
                snapshot["source"] = encoded(rows)
                repair.plan(snapshot, encoded(rows))

    def test_vertical_merged_projections_and_short_ramp(self):
        row = dict(startX=0, endX=0, startY=0, endY=100, width=4, layerId=16, netName="n")
        points = [(Point(-14, y), 10) for y in (38, 45)]
        route, segments = repair._detour(row, points, 3.5)
        self.assertEqual(len(segments), 5)
        self.assertAlmostEqual(route.length, 100 + 3 * (math.sqrt(2) - 1))
        with self.assertRaisesRegex(ValueError, "ramp length"):
            repair._detour(dict(row, startY=37), points, 3.5)
