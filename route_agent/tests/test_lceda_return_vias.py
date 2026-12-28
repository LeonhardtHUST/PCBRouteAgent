"""Review-only return via placement on frozen synthetic copper."""
import copy
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

from route_agent.integrations.lceda import planning
from route_agent.integrations.lceda.electrical import layout_score
from route_agent.integrations.lceda.return_vias import main, plan_return_vias, verify_return_vias
from route_agent.tests.test_lceda_electrical_constraints import box
from route_agent.tests.test_lceda_electrical_constraints import fixture as grounded_board


def fixture():
    plan, geom = grounded_board()
    # The only existing ground via still grounds both planes but is too far away.
    geom["vias"][0]["y"] = geom["pads"][0]["y"] = -1.2
    geom.update(units="mm", source_units="mil", lines=[], arcs=[],
                outlines=[dict(path=["R", -50, 100, 300, 200, 0, 0], width=5)])
    geom["rules"].update(copper_stack=[1, 15, 16, 2], routing_layers=[1, 2],
                         via_diameter_mm=.3, via_drill_mm=.15, min_via_annular_width_mm=.06,
                         min_via_diameter_mm=.25, max_via_diameter_mm=.6,
                         min_via_drill_mm=.12, max_via_drill_mm=.3,
                         copper_edge_clearance_mm=.2, hole_clearance_mm=.16, hole_to_hole_mm=.2895)
    return plan, geom


class ReturnViaTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geom = fixture()
        self.rules = self.geom["rules"]
        self.spec = self.geom["electricalIntent"]["nets"]["CLK"]

    def review(self):
        return plan_return_vias(self.plan, self.geom)

    def test_suggestion_never_earns_a_layout_score(self):
        before = copy.deepcopy((self.plan, self.geom))
        report = self.review()
        self.assertEqual((self.plan, self.geom), before)
        self.assertEqual(report["scope"], "offline-review")
        self.assertFalse(report["applied"])
        self.assertFalse(report["simulation"])
        self.assertEqual(report["unit"], "nm")
        via, = report["vias"]
        row, = report["perNet"]["CLK"]
        self.assertEqual(row["kind"], "suggestedVia")
        self.assertEqual(row["previousDistanceMm"], 1.2)
        self.assertEqual(row["distanceMm"], .428)
        self.assertEqual(row["returnNm"], [via["x"], via["y"]])
        self.assertEqual(via, dict(net="GND", layers=[1, 2], x=2540000, y=via["y"], diameter=300000, drill=150000))
        with self.assertRaisesRegex(ValueError, "exceeds distance"):
            layout_score(self.plan, self.geom)
        task = SimpleNamespace(identity=lambda: self.geom, electrical_intent=self.geom["electricalIntent"])
        with self.assertRaisesRegex(ValueError, "exceeds distance"):
            planning._check_score(task, self.geom, dict(layoutScore=report), dict(plan=self.plan))
        # Only frozen, independently observed copper can satisfy the hard check.
        self.geom["vias"].append(dict(net="GND", x=via["x"]/1e6, y=via["y"]/1e6, diameter=.3, drill=.15))
        reused = self.review()
        self.assertEqual(reused["vias"], [])
        self.assertEqual(reused["perNet"]["CLK"], layout_score(self.plan, self.geom)["perNet"]["CLK"]["returnTransitions"])

    def test_replay_rejects_type_geometry_and_report_drift(self):
        report = self.review()
        verify_return_vias(self.plan, self.geom, report)
        for bad in (dict(report, applied=0), dict(report, vias=[])):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                verify_return_vias(self.plan, self.geom, bad)
        self.rules["max_via_drill_mm"] += .01  # Same result, different inputs.
        with self.assertRaisesRegex(ValueError, "mismatch"):
            verify_return_vias(self.plan, self.geom, report)

    def test_existing_nearby_via_must_clear_copper_and_both_drills(self):
        via, = self.geom["vias"]
        for y, changes, accepted in ((-.35, {}, False), (-.426999, {"hole_to_hole_mm": .2}, False),
                                     (-.427999, {}, False), (-.428, {}, True)):
            via["y"] = y
            self.geom["lines"] = [dict(net="GND", layer=1, width=.1,
                                       start=dict(x=2.54, y=y), end=dict(x=2.54, y=-1.2))]
            geom = dict(self.geom, rules=self.rules | changes)
            for check in (plan_return_vias, layout_score):
                with self.subTest(check=check.__name__, y=y, changes=changes):
                    if accepted:
                        check(self.plan, geom)
                    else:
                        with self.assertRaisesRegex(ValueError, "clearance"):
                            check(self.plan, geom)

    def test_return_drill_to_signal_copper_can_dominate_both_other_rules(self):
        self.rules.update(hole_to_hole_mm=.2, hole_clearance_mm=.213)
        self.geom["vias"][0].update(y=-.488, diameter=.42, drill=.3)
        self.geom["pads"][0]["y"] = -.65
        # Copper needs .487 mm and the two drills need .4135 mm. Drill to copper needs .490 mm.
        for check in (plan_return_vias, layout_score):
            with self.assertRaisesRegex(ValueError, "signal and return conductors"):
                check(self.plan, self.geom)
        self.geom["vias"][0]["y"] = -.490
        self.assertEqual(self.review()["vias"], [])
        self.assertEqual(layout_score(self.plan, self.geom)["perNet"]["CLK"]["worstReturnDistanceMm"], .49)

    def test_unknown_obstacles_rejected_even_without_new_copper(self):
        self.geom["vias"][0]["y"] = self.geom["pads"][0]["y"] = -.6
        for expected in ("via", "sharedPlane"):
            self.assertEqual(self.review()["perNet"]["CLK"][0]["kind"], expected)
            for invalid in (dict(keepouts=[{}]), dict(arcs=[{}]), dict(coverage=dict(unverified=["fill"])),
                            dict(strip_copper=True), dict(regions=[{}])):
                with self.subTest(expected=expected, invalid=invalid), self.assertRaisesRegex(ValueError, "obstacle"):
                    plan_return_vias(self.plan, self.geom | invalid)
            if expected == "via":
                self.spec.pop("impedanceCalibration")
                self.spec.pop("impedanceToleranceOhm")
                self.spec["referenceLayers"] = [15]
                self.plan["lines"][1]["layer"] = 16

    def test_separately_grounded_islands_without_a_shared_barrel(self):
        via, = self.geom["vias"]
        via["layers"] = [1, 15]
        self.geom["vias"].append(dict(via, layers=[16, 2], y=1.2))
        self.geom["pads"].append(dict(self.geom["pads"][0], layer=2, y=1.2))
        row, = self.review()["perNet"]["CLK"]
        self.assertIsNone(row["previousDistanceMm"])
        self.assertEqual(row["kind"], "suggestedVia")
        self.geom["pads"].pop()
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            self.review()

    def test_shared_plane_needs_no_drilling(self):
        self.spec.pop("impedanceCalibration")
        self.spec.pop("impedanceToleranceOhm")
        self.spec["referenceLayers"] = [15]
        self.plan["lines"][1]["layer"] = 16
        report = self.review()
        self.assertEqual(report["vias"], [])
        self.assertEqual(report["perNet"]["CLK"][0]["kind"], "sharedPlane")

    def test_all_layer_fill_and_actual_hole_limit(self):
        from route_agent.tests.test_lceda_electrical_constraints import antipad

        ids = self.rules["copper_stack"] = [1, 15, 17, 18, 16, 2]
        self.geom["copper_layers"] = [dict(id=i) for i in ids]
        self.geom["nets"].append("VCC")
        foreign = dict(layer=18, net="VCC", fillId="other", points_nm=box(1, -.88, 4, -.3))
        self.geom["zones"].append(foreign)
        via, = self.review()["vias"]
        self.assertEqual(via["y"], 428000)
        foreign.update(points_nm=box(1, -.88, 4, .88), holes_nm=[antipad(radius=.35)])
        with self.assertRaisesRegex(ValueError, "no feasible"):
            self.review()
        foreign["holes_nm"] = [antipad(radius=.73)]
        self.assertEqual(self.review()["vias"][0]["y"], -428000)
        foreign["fillId"] = ""
        with self.assertRaisesRegex(ValueError, "frozen copper"):
            self.review()

    def test_protected_tracks_pads_holes_and_other_new_copper(self):
        self.geom["nets"].append("VCC")
        track = dict(layer=1, net="VCC", start=dict(x=1, y=-.55), end=dict(x=4, y=-.55), width=.1)
        pad = dict(layer=1, net="VCC", x=2.54, y=-.7, shape="RECT", width=.2, height=.2, rotation=45)
        via = dict(net="VCC", x=2.54, y=-.7, diameter=.3, drill=.15, layers=[1, 15])
        line = dict(net="VCC", layer=2, x1=40, y1=22, x2=160, y2=22, width=4)
        for source, kind, obstacle in ((self.geom, "lines", track), (self.geom, "pads", pad),
                                       (self.geom, "vias", via), (self.plan, "lines", line),
                                       (self.plan, "vias", dict(via, x=100, y=27, diameter=12, drill=6))):
            with self.subTest(obstacle=obstacle):
                source[kind].append(obstacle)
                self.assertEqual(self.review()["vias"][0]["y"], 428000)
                source[kind].pop()

    def test_outline_stroke_and_edge_distance(self):
        self.geom["outlines"][0]["path"] = [-50, 32, "L", 250, 32, 250, -100, -50, -100, -50, 32]
        # Negative-Y candidate would leave only 0.1713 mm to the outline stroke.
        self.assertEqual(self.review()["vias"][0]["y"], 428000)
        self.geom["outlines"][0]["path"] = ["R", -50, 16, 300, 32, 0]
        with self.assertRaisesRegex(ValueError, "no feasible"):
            self.review()
        self.geom["outlines"][0]["path"][-1] = 45
        with self.assertRaisesRegex(ValueError, "outline"):
            self.review()

    def test_unknown_or_conflicting_evidence(self):
        for invalid in (dict(arcs=[{}]), dict(keepouts=[{}]), dict(coverage=dict(dropped={"POURED": 1})),
                        dict(source_units="mm"), dict(strip_copper=True), dict(nets=["CLK"]),
                        dict(zones=[]), dict(stackup=[dict(type="copper", id=1)])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                plan_return_vias(self.plan, self.geom | invalid)
        for invalid in (dict(copper_stack=[1, 16, 15, 2]), dict(routing_layers=[1]),
                        dict(min_via_annular_width_mm=.075001), dict(via_diameter_mm=.249999),
                        dict(max_via_drill_mm=.149999), dict(hole_to_hole_mm=0),
                        dict(copper_edge_clearance_mm=True), dict(via_drill_mm=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                plan_return_vias(self.plan, dict(self.geom, rules=self.rules | invalid))
        self.rules.pop("hole_clearance_mm")
        with self.assertRaisesRegex(ValueError, "hole_clearance"):
            self.review()

    def test_missing_inner_rings_or_nonplated_via_reject_even_for_healthy_return_distance(self):
        plan, geom = grounded_board()
        for via in (geom["vias"][0], plan["vias"][0]):
            for key, value in (("unusedInnerLayers", [15]), ("plated", False)):
                with self.subTest(key=key):
                    via[key] = value
                    for check in (plan_return_vias, layout_score):
                        with self.assertRaisesRegex(ValueError, "via span"):
                            check(plan, geom)
                    via.pop(key)

    def test_distance_boundary_and_insufficient_space(self):
        self.spec["maxReturnViaDistanceMm"] = .428
        self.assertEqual(self.review()["vias"][0]["y"], -428000)
        self.spec["maxReturnViaDistanceMm"] = .427999
        with self.assertRaisesRegex(ValueError, "no feasible"):
            self.review()
        self.spec.pop("maxReturnViaDistanceMm")
        with self.assertRaisesRegex(ValueError, "maxReturnViaDistanceMm"):
            self.review()

    def test_previous_suggestion_reused_only_if_it_reaches_the_same_net_and_islands(self):
        from route_agent.tests.test_lceda_electrical_constraints import antipad

        self.geom["nets"].append("CLK2")
        self.geom["electricalIntent"]["nets"]["CLK2"] = self.spec
        self.geom["pads"][0]["y"] = self.geom["vias"][0]["y"] = 1.2
        for zone in self.geom["zones"]:
            zone["holes_nm"].append(antipad(-1))
        self.plan["lines"].extend([dict(line, net="CLK2", y1=1/.0254, y2=1/.0254) for line in self.plan["lines"]])
        self.plan["vias"].append(dict(self.plan["vias"][0], net="CLK2", y=1/.0254))
        report = self.review()
        self.assertEqual(len(report["vias"]), 1)
        self.assertEqual(report["perNet"]["CLK2"][0]["distanceMm"], .572)
        self.assertEqual(report["perNet"]["CLK2"][0]["returnNm"], report["perNet"]["CLK"][0]["returnNm"])

    def test_command_recomputes_and_rejects_modified_archive(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        geom, delta, archive = (root / name for name in ("geometry.json", "delta.json", "review.json"))
        geom.write_text(json.dumps(self.geom))
        delta.write_text(json.dumps(dict(plan=self.plan)))
        args = ["--geometry", str(geom), "--delta", str(delta)]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(args), 0)
        archive.write_text(output.getvalue())
        args += ["--verify", str(archive)]
        with redirect_stdout(StringIO()) as replay:
            self.assertEqual(main(args), 0)
        self.assertEqual(replay.getvalue(), output.getvalue())
        report = json.loads(output.getvalue())
        report["vias"][0]["x"] += 1
        archive.write_text(json.dumps(report))
        with redirect_stdout(StringIO()) as rejected:
            self.assertEqual(main(args), 1)
        self.assertEqual(json.loads(rejected.getvalue())["status"], "rejected")
