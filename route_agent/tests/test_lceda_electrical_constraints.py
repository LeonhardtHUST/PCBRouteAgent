"""Offline contracts for source-tagged widths and return conductors."""
import copy
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from route_agent.integrations.lceda import planning
from route_agent.integrations.lceda.constraints import calibration_source
from route_agent.integrations.lceda.electrical import layout_score, validate_intent
from route_agent.integrations.lceda.multi import _width_choices


def box(x1, y1, x2, y2):
    return [[round(x * 1e6), round(y * 1e6)] for x, y in [(x1, y1), (x1, y2), (x2, y2), (x2, y1)]]


def antipad(y=0., radius=.27701):
    # The inscribed 512-gon leaves >0.150 mm even at the chord midpoints.
    return [[round((2.54 + radius * math.cos(t)) * 1e6), round((y + radius * math.sin(t)) * 1e6)]
            for t in (math.tau * i / 512 for i in range(512))]


def fixture():
    spec = dict(role="clock", referenceNet="GND", referenceLayers=[15, 16], impedanceOhm=50,
                delayPsPerMm=6, maxDelayPs=100, impedanceToleranceOhm=3, maxReturnViaDistanceMm=.8,
                impedanceCalibration=[
                    dict(layer=1, referenceLayer=15, widthMm=.127, impedanceOhm=49.5, source="fixture-top"),
                    dict(layer=2, referenceLayer=16, widthMm=.127, impedanceOhm=51, source="fixture-bottom")])
    geom = dict(electricalIntent=dict(nets={"CLK": spec}), nets=["CLK", "GND"],
                copper_layers=[dict(id=i) for i in (1, 15, 16, 2)], rules=dict(safe_clearance_mm=.15),
                zones=[dict(fillId="fill-" + str(i), net="GND", layer=i, points_nm=box(-1, -1.5, 6, 1.5),
                            holes_nm=[antipad()]) for i in (15, 16)],
                pads=[dict(net="GND", x=2.54, y=-.65, width=.4, height=.4, layer=1, shape="RECT", rotation=0)],
                vias=[dict(net="GND", x=2.54, y=-.55, diameter=.3, drill=.15)])
    plan = dict(unit="mil", lines=[dict(net="CLK", layer=i, x1=x, y1=0, x2=x + 100, y2=0, width=5)
                                  for i, x in ((1, 0), (2, 100))],
                vias=[dict(net="CLK", layers=[1, 2], x=100, y=0, diameter=10, drill=5)])
    return plan, geom


class ConstraintTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geom = fixture()
        self.spec = self.geom["electricalIntent"]["nets"]["CLK"]
        self.table = self.spec["impedanceCalibration"]

    def score(self):
        return layout_score(self.plan, self.geom)["perNet"]["CLK"]

    def test_unknown_or_ambiguous_calibration_is_not_accepted(self):
        for changes in (dict(impedanceToleranceOhm=0), dict(impedanceToleranceOhm=50),
                        dict(impedanceToleranceOhm=True), dict(maxReturnViaDistanceMm=math.nan),
                        dict(maxReturnViaDistanceMm=0), dict(impedanceCalibration=[]),
                        dict(impedanceCalibration=self.table * 2), dict(impedanceCalibration=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_intent(dict(nets={"CLK": self.spec | changes}), ["CLK"])
        for field in ("impedanceCalibration", "impedanceToleranceOhm"):
            bad = self.spec.copy()
            bad.pop(field)
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_intent(dict(nets={"CLK": bad}), ["CLK"])
        for row in (dict(source=" "), dict(source=None), dict(impedanceOhm=False), dict(widthMm=0),
                    dict(widthMm=.1270001), dict(layer=True), dict(referenceLayer=17),
                    dict(referenceLayer=True), dict(unverified=True)):
            bad = dict(self.spec, impedanceCalibration=[self.table[0] | row])
            with self.subTest(row=row), self.assertRaises(ValueError):
                validate_intent(dict(nets={"CLK": bad}), ["CLK"])
        pair = dict(self.spec, role="differential", mate="B", maxSkewPs=10)
        with self.assertRaises(ValueError):
            validate_intent(dict(nets={"CLK": pair, "B": dict(pair, mate="CLK")}), ["CLK", "B"])

    def test_exact_layer_width_and_worst_deviation(self):
        row = self.score()
        self.assertEqual(row["worstImpedanceErrorOhm"], 1)
        self.assertEqual([item["source"] for item in row["sections"]], ["fixture-top", "fixture-bottom"])
        self.assertAlmostEqual(row["sections"][0]["viaClearanceMm"], .27701, delta=1e-6)
        self.assertAlmostEqual(row["uncoveredMm"], 2 * .27701, delta=2e-6)
        self.assertEqual(row["returnTransitions"][0]["returnNm"], [2540000, -550000])
        self.table[0]["impedanceOhm"] = 53
        self.assertGreater(self.score()["cost"], row["cost"])
        self.table[0]["impedanceOhm"] = 53.001
        with self.assertRaisesRegex(ValueError, "outside impedance"):
            self.score()
        self.plan["lines"][0]["width"] += 1 / 25400
        with self.assertRaisesRegex(ValueError, "unmatched impedance"):
            self.score()
        self.table[0]["referenceLayer"] = 16
        with self.assertRaisesRegex(ValueError, "physical adjacent"):
            self.score()

    def test_floating_island_and_unused_annulus_cannot_prove_return(self):
        self.geom["pads"].clear()
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            self.score()
        self.geom["vias"].clear()
        self.geom["pads"].append(dict(net="GND", x=2.54, y=-.55, layer=12, width=.3, height=.3,
                                      shape="CIRCLE", hole=dict(shape="ROUND", width=.15, height=.15),
                                      unusedInnerLayers=[16]))
        with self.assertRaisesRegex(ValueError, "no return conductor"):
            self.score()

    def test_field_table_bound_to_stack_and_values(self):
        from scripts.lceda_impedance import calibrate

        stack = self.geom["stackup"] = []
        for i, lid in enumerate((1, 15, 16, 2)):
            if i:
                stack.append(dict(id=360+i, type="dielectric", thickness_mm=.15, permittivity=4.1))
            stack.append(dict(id=lid, type="copper", thickness_mm=.035))
        for row in self.table:
            row["source"] = calibration_source(stack, row, 0, 1)
        self.score()
        self.table[0]["impedanceOhm"] = 50
        with self.assertRaisesRegex(ValueError, "physical stack"):
            self.score()
        self.table[0]["impedanceOhm"] = 49.5
        stack[1].pop("permittivity")
        with self.assertRaisesRegex(ValueError, "physical stack"):
            self.score()
        with self.assertRaisesRegex(ValueError, "dielectric constant"):
            calibrate(self.geom, 1, [.127], 0., 1.)

    def test_inclusive_decimal_tolerance(self):
        self.spec["impedanceToleranceOhm"] = .1
        for point in self.table:
            point["impedanceOhm"] = 50.1
        self.assertEqual(self.score()["worstImpedanceErrorOhm"], .1)

    def test_frozen_fill_and_full_projection_outside_transition(self):
        zone = self.geom["zones"][0]
        zone["holes_nm"].append(box(1, .06, 1.2, .1))
        with self.assertRaisesRegex(ValueError, "continuous reference"):
            self.score()
        zone["holes_nm"].pop()
        zone.pop("fillId")
        with self.assertRaisesRegex(ValueError, "fill identity"):
            self.score()
        zone["fillId"] = "back"
        self.geom["rules"].clear()
        with self.assertRaisesRegex(ValueError, "clearance rule"):
            self.score()
        self.geom["rules"]["safe_clearance_mm"] = .15
        zone["holes_nm"].clear()
        with self.assertRaisesRegex(ValueError, "copper clearance"):
            self.score()

    def test_clearance_minimum_and_projection_exclusion_are_separate(self):
        from shapely import Point, Polygon

        top = self.geom["zones"][0]
        centre = Point(2540000, 0)
        for hole in (box(2.38, -.16, 2.7, .16), box(2.413, -.127, 2.667, .127), antipad(radius=.277)):
            top["holes_nm"] = [hole]
            self.assertLess(Polygon(top["points_nm"], [hole]).distance(centre), 277000)
            with self.assertRaisesRegex(ValueError, "copper clearance"):
                self.score()
        top["holes_nm"] = [antipad(radius=.27701)]
        self.assertGreater(Polygon(top["points_nm"], top["holes_nm"]).distance(centre), 277000)
        self.assertAlmostEqual(self.score()["sections"][0]["viaClearanceMm"], .27701, delta=1e-6)
        top["holes_nm"] = [antipad(radius=.278)]
        with self.assertRaisesRegex(ValueError, "outside via clearance"):
            self.score()
        self.geom["rules"]["hole_clearance_mm"] = .22
        with self.assertRaisesRegex(ValueError, "copper clearance"):
            self.score()

    def test_signal_conductor_checks_intermediate_planes_only_inside_its_span(self):
        self.geom["copper_layers"] = [dict(id=i) for i in (1, 15, 18, 19, 16, 2)]
        self.spec["referenceLayers"].append(19)
        self.geom["zones"].append(dict(self.geom["zones"][0], layer=19, holes_nm=[], fillId="mid"))
        with self.assertRaisesRegex(ValueError, "copper clearance"):
            self.score()
        self.plan["vias"] = []
        self.geom["pads"].append(dict(net="CLK", x=2.54, y=0, layer=12, width=.254, height=.254, shape="CIRCLE",
                                      hole=dict(shape="ROUND", width=.127, height=.127)))
        with self.assertRaisesRegex(ValueError, "copper clearance"):
            self.score()
        # A blind span ending at 18 never reaches the uncut plane at 19.
        self.geom["pads"].pop()
        self.plan["vias"] = [dict(net="CLK", x=100, y=0, diameter=10, drill=5, layers=[1, 18])]
        self.plan["lines"][1]["layer"] = 18
        self.table[1].update(layer=18, referenceLayer=19)
        self.assertEqual(self.score()["sections"][1]["viaClearanceMm"], 0)

    def test_return_must_span_and_reach_the_projected_islands(self):
        via, = self.geom["vias"]
        for change in (dict(net="VCC"), dict(layers=[1, 15]), dict(layers=[2, 1]),
                       dict(unusedInnerLayers=[16]), dict(y=0), dict(y=-.800001)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                layout_score(self.plan, dict(self.geom, vias=[via | change]))
        initial = self.score()["cost"]
        via.update(y=-.8, layers=[1, 16])
        self.assertGreater(self.score()["cost"], initial)
        via.update(y=-.55)
        # GND fill entirely inside the clearance is a disconnected island,
        # even with identical fill IDs and a through conductor at its centre.
        top = self.geom["zones"][0]
        top["holes_nm"].append(box(2.34, -.75, 2.74, -.35))
        self.geom["zones"].append(dict(top, holes_nm=[], points_nm=box(2.35, -.74, 2.73, -.36)))
        with self.assertRaisesRegex(ValueError, "no return conductor"):
            self.score()

    def test_annulus_needs_positive_overlap_even_on_a_thermal(self):
        zone = self.geom["zones"][0]
        zone["holes_nm"].append(box(2.39, -.7, 2.69, -.4))
        with self.assertRaisesRegex(ValueError, "no return conductor"):
            self.score()  # gap = 0 only touches the edge
        zone["holes_nm"][-1] = box(2.39, -.7, 2.69, -.42)
        self.assertEqual(self.score()["worstReturnDistanceMm"], .55)
        self.geom["vias"] = []
        pad = dict(net="GND", x=2.54, y=-.55, layer=12, width=.3, height=.3, shape="CIRCLE",
                   hole=dict(shape="ROUND", width=.15, height=.15))
        self.geom["pads"] = [pad]
        self.assertEqual(self.score()["returnTransitions"][0]["kind"], "platedPad")
        pad["plated"] = False
        with self.assertRaisesRegex(ValueError, "no return conductor"):
            self.score()

    def test_shared_reference_must_be_a_single_island(self):
        from shapely import Polygon, get_parts
        from shapely import box as rectangle

        self.spec.pop("impedanceToleranceOhm")
        self.spec.pop("impedanceCalibration")
        self.spec["referenceLayers"] = [15]
        self.plan["lines"][1]["layer"] = 16
        self.assertEqual(self.score()["returnTransitions"][0]["kind"], "sharedPlane")
        zone = self.geom["zones"][0]
        split = Polygon(zone["points_nm"], zone["holes_nm"]).difference(rectangle(2539999, -2e6, 2540001, 2e6))
        self.geom["zones"] = [dict(zone, holes_nm=[], points_nm=[[round(x), round(y)] for x, y in part.exterior.coords])
                              for part in get_parts(split)]
        with self.assertRaisesRegex(ValueError, "disconnected reference"):
            self.score()

    def test_unknown_transition_and_existing_signal_via(self):
        self.plan["lines"].pop()
        with self.assertRaisesRegex(ValueError, "unproven signal"):
            self.score()
        self.plan["vias"].clear()
        self.geom["vias"].append(dict(net="CLK", x=2.54, y=0, diameter=.254, drill=.127))
        self.geom["lines"] = [dict(net="CLK", layer=2, width=.127, start=dict(x=2.54, y=0), end=dict(x=5, y=0))]
        self.assertEqual(self.score()["worstReturnDistanceMm"], .55)
        self.assertEqual(len(self.score()["sections"]), 1)
        self.geom["vias"].pop(0)
        with self.assertRaisesRegex(ValueError, "no return conductor"):
            self.score()

    def test_planner_tries_matching_physical_layer_widths_in_error_order(self):
        self.table.extend([dict(self.table[0], widthMm=.14, impedanceOhm=54),
                           dict(self.table[0], widthMm=.13, impedanceOhm=50)])
        choices = [(None, None, path, (), None) for path in ((1, 2), (1, 4, 1))]
        variants = list(_width_choices(choices, self.geom, self.spec))
        self.assertEqual([v[-1] for v in variants], [{1: .13, 4: .127}, {1: .127, 4: .127}])
        self.geom["rules"]["max_track_width_mm"] = .127
        self.assertEqual(len(list(_width_choices(choices, self.geom, self.spec))), 1)

    def test_failed_first_width_combination_does_not_hide_lower_worst_errors(self):
        self.table.extend([dict(self.table[0], widthMm=.128, impedanceOhm=51.2),
                           dict(self.table[1], widthMm=.129, impedanceOhm=52.8)])
        choice = (None, None, (1, 4, 1), (), None)
        variants = list(_width_choices([choice], self.geom, self.spec))
        self.assertEqual([v[-1] for v in variants], [
            {1: .127, 4: .127}, {1: .128, 4: .127}, {1: .127, 4: .129}, {1: .128, 4: .129}])

    def test_same_endpoints_and_planes_prefer_nearer_reachable_return(self):
        self.spec["maxReturnViaDistanceMm"] = 1.1
        self.geom["vias"][0]["y"] = -.75
        self.geom["pads"][0]["y"] = -.85
        for zone in self.geom["zones"]:
            zone["holes_nm"] = [antipad(y) for y in (-.3, .3)]
        costs = []
        for y in (-.3, .3):
            offset = -y / .0254
            top, bottom = self.plan["lines"][:2]
            top["y2"] = bottom["y1"] = self.plan["vias"][0]["y"] = offset
            costs.append(self.score()["cost"])
        self.assertLess(*costs)

    def test_independent_recompute_rejects_evidence_and_geometry_drift(self):
        task = SimpleNamespace(identity=lambda: self.geom, electrical_intent=self.geom["electricalIntent"])
        offline = dict(layoutScore=layout_score(self.plan, self.geom))
        planning._check_score(task, self.geom, offline, dict(plan=self.plan))
        forged = copy.deepcopy(offline)
        forged["layoutScore"]["perNet"]["CLK"]["sections"][0]["source"] = "other"
        with self.assertRaisesRegex(ValueError, "score mismatch"):
            planning._check_score(task, self.geom, forged, dict(plan=self.plan))
        self.geom["vias"][0]["y"] = -.6
        with self.assertRaisesRegex(ValueError, "score mismatch"):
            planning._check_score(task, self.geom, offline, dict(plan=self.plan))

    def test_replay_checks_archived_geometry_against_fresh_conversion(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = root / "request.json"
        (root / "board.epcb2").write_bytes(b"fixture")
        (root / "snapshot.json").write_bytes(b"{}")
        job = dict(schemaVersion=1, boardUuid="pcb", runId="fixture", nets=self.geom["nets"],
                   netRoutes=[dict(net=n) for n in self.geom["nets"]], electricalIntent=self.geom["electricalIntent"],
                   sourcePath="board.epcb2", snapshotPath="snapshot.json", sourceDigest=hashlib.sha256(b"fixture").hexdigest())
        request.write_text(json.dumps(job))
        baseline = root / "conversion/baseline"
        baseline.mkdir(parents=True)
        fresh = root / "fresh.json"
        fresh.write_text(json.dumps(self.geom))
        archive = baseline / "board.geometry.json"
        archive.write_text(json.dumps(dict(self.geom, vias=[])))
        digests = {"snapshot.json": hashlib.sha256(b"{}").hexdigest(), archive.name: planning._digest(archive)}
        (baseline / "mapping.json").write_text(json.dumps(dict(job, digests=digests)))
        (root / "delta.json").write_text("{}")
        with patch.object(planning, "_prepare", return_value={"geometry": fresh}), patch.object(planning, "_extract") as read:
            with self.assertRaisesRegex(ValueError, "archived electrical geometry"):
                planning.verify_plan(request, root)
            with patch.object(planning, "hard_reference", return_value=False):
                with self.assertRaisesRegex(ValueError, "study geometry"):
                    planning.verify_plan(request, root, geometry_sha256=planning._digest(archive))
            read.assert_not_called()
