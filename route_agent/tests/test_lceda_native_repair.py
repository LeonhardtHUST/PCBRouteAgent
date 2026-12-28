"""Constraints for a reviewed branch cut and a local board-edge move."""

import unittest

from scripts.lceda_native_repair import MIL, edge_move, rf_path


def fixture():
    state = {k: [] for k in ("Component", "Line", "Via", "Pad", "Arc", "Fill", "Region", "Pour", "Poured", "Polyline")}
    for k, x in [("a", 20), ("b", 70)]:
        state["Component"].append(dict(PrimitiveId=k, Pads=[dict(primitiveId="p")],
                                       Footprint=dict(uuid="lib"), PrimitiveLock=False))
        state["Pad"].append(dict(PrimitiveId=k+"p", Net="RF", Layer=1, Hole=None, SpecialPad=[],
                                 Pad=["ELLIPSE", 10, 10], X=x, Y=20, Rotation=0, PrimitiveLock=False))
    for k, layer in [("path", 1), ("branch", 18)]:
        state["Line"].append(dict(PrimitiveId=k, Layer=layer, Net="RF", LineWidth=3, StartX=20,
                                  StartY=20, EndX=70, EndY=20, PrimitiveLock=False))
    state["Via"] = [dict(PrimitiveId="via", X=20, Y=20, ViaType=0, Net="RF", PrimitiveLock=False)]
    library = {("lib", "p"): dict(hole=None, layerId=1, specialPad=[], defaultPad=dict(padType="ELLIPSE"))}
    return state, library


def edge():
    state, _ = fixture()
    for p in state["Pad"]:
        p.update(Y=50, Pad=["RECT", 10, 10])
    state["Via"] = []
    state["Line"] = [dict(state["Line"][0], StartY=50, EndY=50)]
    state["Polyline"] = [dict(PrimitiveId="edge", Layer=11,
                              Polygon={"polygon": [0, 0, "L", 100, 0, 100, 100, 0, 100, 0, 0]})]
    labels = ["Track", "SMD Pad", "Board Outline"]
    table = dict(status=1, content=[[3*MIL], [3*MIL, 3*MIL], [20*MIL, 20*MIL]])
    rule = dict(row=labels, column=labels, tables={"1": table}, unit="mm", isSetDefault=True, status=1)
    err = dict(obj1="edge", obj2="ap", clearance=2, minDistance=1.5, layerIds=[1])
    leaf = dict(errorObjType="Board Outline to SMD Pad", explanation=dict(errData=err))
    return dict(state=state, drc=[dict(list=[dict(list=[leaf])])],
                rules=dict(config={"Spacing": {"Safe Spacing": {"default": rule}}}))


class RFPathTests(unittest.TestCase):
    def test_cut_only_the_inner_chain_and_verify_the_reopened_path(self):
        state, library = fixture()
        top, branch = state["Line"]
        top["EndX"] = 40
        branch["EndX"] = 50
        end = dict(top, PrimitiveId="end", StartX=70)
        stub = dict(branch, PrimitiveId="stub", StartX=50, StartY=35)
        state["Line"].extend([stub, end])
        retained = dict(topMm=50*MIL, topLines=["end", "path"])
        self.assertEqual(rf_path(state, "RF", 18, library),
                         dict(**retained, removedMm=45*MIL, via="via", branch=["branch", "stub"]))
        for lines, vias in (([top, end], state["Via"]), (state["Line"], [])):
            with self.assertRaisesRegex(ValueError, "residual"):
                rf_path(dict(state, Line=lines, Via=vias), "RF", 18, library, repaired=True)
        state.update(Line=[top, end], Via=[])
        self.assertEqual(rf_path(state, "RF", 18, library, repaired=True), retained)

    def test_polygon_getter_round_hole_requires_a_hole_free_footprint(self):
        state, library = fixture()
        state["Component"][0]["Footprint"]["uuid"] = "polygon"
        raw = library["polygon", "p"] = dict(library["lib", "p"], defaultPad=dict(padType="POLYGON"))
        state["Pad"][0].update(Pad=["POLYGON", [15, 15, "L", 25, 15, 25, 25, 15, 25]], Hole=["ROUND", 4])
        self.assertEqual(rf_path(state, "RF", 18, library)["via"], "via")
        raw["hole"] = dict(holeType="ROUND", width=4, height=4)
        with self.assertRaisesRegex(ValueError, "non-surface"):
            rf_path(state, "RF", 18, library)

    def test_reject_forked_branch_or_missed_terminal(self):
        state, library = fixture()
        top, branch = state["Line"]
        top["EndX"] = 55
        with self.assertRaisesRegex(ValueError, "missed RF land"):
            rf_path(state, "RF", 18, library)
        top["EndX"] = 70
        state["Line"].extend([
            dict(branch, PrimitiveId="up", StartX=70, EndY=40),
            dict(branch, PrimitiveId="down", StartX=70, EndY=10),
        ])
        with self.assertRaisesRegex(ValueError, "unbranched"):
            rf_path(state, "RF", 18, library)

    def test_reject_detached_or_locked_branch_and_locked_via(self):
        for kind, change in (("Line", dict(StartX=35)), ("Line", dict(PrimitiveLock=True)), ("Via", dict(PrimitiveLock=True))):
            with self.subTest(kind=kind, change=change):
                state, library = fixture()
                state[kind][-1].update(change)
                with self.assertRaisesRegex(ValueError, "unverified RF branch"):
                    rf_path(state, "RF", 18, library)


class EdgeMoveTests(unittest.TestCase):
    def test_move_inward_within_budget(self):
        snap = edge()
        self.assertEqual(edge_move(snap, "a", 6), [6, 0])
        with self.assertRaisesRegex(ValueError, "no permitted move"):
            edge_move(snap, "a", 5)

    def test_reject_locked_part_or_land(self):
        for kind in ("Component", "Pad"):
            with self.subTest(kind=kind):
                snap = edge()
                snap["state"][kind][0]["PrimitiveLock"] = True
                with self.assertRaises(ValueError):
                    edge_move(snap, "a", 6)

    def test_reject_new_foreign_track_clearance_violation(self):
        snap = edge()
        lines = snap["state"]["Line"]
        lines.append(dict(lines[0], PrimitiveId="foreign", Net="GND", StartX=34, EndX=34, StartY=58, EndY=80))
        with self.assertRaisesRegex(ValueError, "new pad conflict"):
            edge_move(snap, "a", 6)

    def test_reject_loss_of_one_of_two_contacts(self):
        snap = edge()
        lines = snap["state"]["Line"]
        lines.append(dict(lines[0], PrimitiveId="second", StartX=18, EndX=18, EndY=80))
        with self.assertRaisesRegex(ValueError, "lost pad contact"):
            edge_move(snap, "a", 6)
