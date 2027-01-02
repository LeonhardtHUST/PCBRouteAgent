"""Horizontal GND repairs on a six-layer blind / buried / blind coupon."""
import math
import unittest
from copy import deepcopy

from route_agent.integrations.lceda.joint import input_digest
from route_agent.integrations.lceda.patch_search import extents, rank
from route_agent.integrations.lceda.reference_patch import apply_lines, propose
from route_agent.integrations.lceda.via_loop import projection
from route_agent.tests.test_lceda_via_loop import fixture


def coupon():
    plan, geometry = fixture()
    spans = dict(top=[1, 15], buried=[15, 32], bottom=[32, 2])
    geometry["rules"].update(min_track_width_mm=.127, max_track_width_mm=1., copper_edge_clearance_mm=.2,
                             blind_vias=spans)
    geometry.update(arcs=[], zones=[], outlines=[dict(path=["R", 0, 340, 400, 340, 0, 0], width=5)])
    geometry["lines"] = [geometry["lines"][-1]]  # Keep the track from the through via to the GND land.
    for layer in (16, 31):
        for y in range(20, 321, 20):
            intervals = [(20, 60), (140, 380)] if min(abs(y-i) for i in (80, 160, 240)) <= 20 else [(20, 380)]
            for left, right in intervals:
                geometry["lines"].append(dict(net="GND", layer=layer, width=24*.0254,
                                              start=dict(x=left*.0254, y=-y*.0254), end=dict(x=right*.0254, y=-y*.0254)))
    plan["vias"] = [dict(net="S", layers=pair.copy(), blindRule=name, x=100, y=y, diameter=20, drill=8)
                    for (name, pair), y in zip(spans.items(), (80, 160, 240), strict=True)]
    plan["lines"] = [dict(net="S", layer=layer, x1=100, x2=100, y1=a, y2=b, width=5)
                     for layer, a, b in ((1, 20, 80), (15, 80, 160), (32, 160, 240), (2, 240, 320))]
    return plan, geometry


class ReferencePatchTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geometry = coupon()

    def proposal(self):
        return propose(self.plan, self.geometry, "S", aperture_mm=1.4)

    def test_only_blind_windows_on_the_relevant_layers(self):
        frozen = deepcopy((self.plan, self.geometry))
        result = self.proposal()
        self.assertEqual(result["lines"], [
            dict(net="GND", layer=layer, width=24, x1=60, x2=140, y1=y, y2=y)
            for layer, mid in ((16, 80), (31, 240)) for y in (mid-20, mid, mid+20)])
        self.assertFalse(result["applied"] or result["simulation"])
        patched = apply_lines(self.geometry, result["lines"])
        self.assertEqual(patched["lines"][:-6], self.geometry["lines"])
        self.assertEqual((self.plan, self.geometry), frozen)
        self.assertEqual(result["before"], projection(self.plan, self.geometry, "S", aperture_mm=1.4))
        self.assertEqual(result["after"], projection(self.plan, patched, "S", aperture_mm=1.4))
        for row in result["after"]:
            # The real buried via still needs clearance on both reference layers.
            self.assertAlmostEqual(row["uncoveredAxisMm"], 28*.0254 if row["layer"] in (15, 32) else 0.)
        self.assertEqual(propose(self.plan, patched, "S", aperture_mm=1.4)["lines"], [])

    def test_other_net_drill_span_and_track_clearance(self):
        self.plan["vias"].append(dict(net="P", layers=[32, 2], x=110, y=80, diameter=20, drill=8))
        self.assertEqual(len(self.proposal()["lines"]), 6)
        self.plan["vias"][-1]["layers"] = [15, 32]
        with self.assertRaisesRegex(ValueError, "clearance"):
            self.proposal()
        self.plan["vias"].pop()
        self.plan["lines"].append(dict(net="P", layer=16, x1=90, x2=110, y1=80, y2=80, width=5))
        with self.assertRaisesRegex(ValueError, "clearance"):
            self.proposal()

    def test_unverified_spans_and_unproven_return(self):
        self.plan["vias"][0]["layers"] = [1, 31]
        with self.assertRaisesRegex(ValueError, "blind rule"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.plan["lines"][0]["x2"] += 1
        with self.assertRaisesRegex(ValueError, "track endpoints"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.geometry["lines"].pop(0)
        with self.assertRaisesRegex(ValueError, "reference net pad"):
            self.proposal()
        self.plan, self.geometry = coupon()
        self.geometry["lines"].append(dict(net="GND", layer=16, width=24*.0254, start=dict(x=12, y=-3), end=dict(x=13, y=-3)))
        with self.assertRaisesRegex(ValueError, "continuous"):
            self.proposal()

    def test_foreign_fill_pad_and_size_limits(self):
        zone = dict(net="P", layer=16, fillId="fill", points_nm=[
            [2400000, -2000000], [2500000, -2000000], [2500000, -2100000], [2400000, -2100000]])
        pad = dict(net="P", layer=12, x=2.54, y=-2.032, width=.3, height=.3, shape="ROUND")
        for change in (dict(zones=[zone]), dict(pads=self.geometry["pads"]+[pad]),
                       dict(rules=dict(self.geometry["rules"], max_track_width_mm=.6))):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "unsafe"):
                propose(self.plan, self.geometry | change, "S", aperture_mm=1.4)

    def test_incomplete_geometry_unsafe_edge_and_irregular_raster(self):
        for change in (dict(keepouts=[{}]), dict(coverage=dict(dropped={"VIA": 1})), dict(strip_copper=True),
                       dict(arcs=[{}]), dict(units="mil"), dict(layers=[dict(layerId=16, locked=True, use=True)]),
                       dict(outlines=[dict(path=["R", 50, 340, 350, 340, 0, 0], width=5)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                propose(self.plan, self.geometry | change, "S", aperture_mm=1.4)
        self.geometry["lines"][1]["start"]["y"] += .01
        with self.assertRaisesRegex(ValueError, "raster"):
            self.proposal()


def sweep(candidate, *delays):
    """Synthetic phase delay peaks at the middle frequency."""
    raw = {}
    data = dict(inputDigest=candidate["inputDigest"], reportSha256="b"*64, status="HOLD",
                productAcceptance=None, ports=["in", "out"], pulseHz=dict(center=2e8, cutoff=4e8),
                assumptions=["synthetic"], maxSteps=100, refinements=len(delays)-1, rawSha256=raw,
                diagnostics=dict(energyDecayed=False, sampledPassive=False))
    for n, delay in enumerate(delays):
        mesh = ("coarse", "fine", "laser")[n]
        if mesh == "laser":
            data["laserMaxSteps"] = 200
        samples = []
        for freq, ps in ((1e8, 100), (2e8, delay), (3e8, 110)):
            phi = math.tau * freq * ps * 1e-12
            samples.append(dict(frequencyHz=freq, s21=[math.cos(phi), -math.sin(phi)]))
        drives = [dict(size=[10+n, 10, 10], cells=(10+n)*100, timestepS=1e-12/(n+1), sampleStride=n+1)
                  for _ in range(2)]
        data[mesh] = dict(samples=samples, drives=drives)
        for i in (1, 2):
            for key in ("geometry.xml", "port_ut_1", "port_ut_2", "port_it_1", "port_it_2"):
                raw[f"{mesh}-{i}/{key}"] = "d"*64
    return data


def bipolar(candidate, *delays):
    data = sweep(candidate, *delays)
    data.update(excitation="bipolar", pulseHz=dict(center=1.9e9, max=1.9e9))
    data["rawSha256"] = dict.fromkeys(data["rawSha256"], "e"*64)
    for mesh in ("coarse", "fine", "laser"):
        if mesh in data:
            for sample in data[mesh]["samples"]:
                sample["s12"] = sample["s21"].copy()
    return data


class PatchSearchTests(unittest.TestCase):
    def setUp(self):
        self.plan, self.geometry = coupon()
        spec = self.geometry["electricalIntent"]["nets"]["S"]
        spec.update(role="highSpeed", impedanceOhm=50, delayPsPerMm=6, maxDelayPs=150)
        self.rows = extents(self.plan, self.geometry, "S", aperture_mm=1.4)
        self.waves = {k: sweep(row, 140, 141) for k, row in self.rows.items()}

    def test_edge_in_preserves_ties_and_requires_each_partial_model(self):
        with self.assertRaisesRegex(ValueError, "candidate budget"):
            extents(self.plan, self.geometry, "S", aperture_mm=1.4, edge_in=True, max_candidates=8)
        rows = extents(self.plan, self.geometry, "S", aperture_mm=1.4, edge_in=True, max_candidates=9)
        self.assertEqual(len({r["inputDigest"] for r in rows.values()}), 9)
        self.assertEqual({k: rows[k] for k in self.rows}, self.rows)
        self.assertEqual([r["y1"] for r in rows["top:2"]["lines"]], [60, 100])
        self.assertLess(rows["top:2"]["uncoveredAreaMm2"], rows["none"]["uncoveredAreaMm2"])
        self.assertLess(rows["top"]["uncoveredAreaMm2"], rows["top:2"]["uncoveredAreaMm2"])
        partial = rank(rows, self.waves, max_delay_ps=150)
        self.assertFalse(partial["comparisonComplete"])
        self.assertIsNone(partial["diagnosticRecommendation"])
        waves = {k: sweep(v, 141, 151) for k, v in rows.items()}
        waves["top+bottom:2"] = sweep(rows["top+bottom:2"], 141, 149)
        result = rank(rows, waves, max_delay_ps=150)
        self.assertEqual(result["diagnosticRecommendation"], "top+bottom:2")
        self.assertIsNone(result["productAcceptance"])

    def test_partial_fill_leaving_a_detached_gap_is_not_offered(self):
        self.plan["vias"][0]["y"] = self.plan["lines"][0]["y2"] = self.plan["lines"][1]["y1"] = 71
        rows = extents(self.plan, self.geometry, "S", aperture_mm=1.4, edge_in=True)
        self.assertEqual([r["y1"] for r in rows["top:1"]["lines"]], [100])
        self.assertIn("top", rows)
        self.assertFalse(any(k.startswith("top:2") for k in rows))

    def test_subsets_projection_and_incremental_union(self):
        self.assertEqual(list(self.rows), ["none", "top", "bottom", "all"])
        full = propose(self.plan, self.geometry, "S", aperture_mm=1.4)
        self.assertEqual(self.rows["all"]["lines"], full["lines"])
        for name, row in self.rows.items():
            layers = {"none": [], "top": [16], "bottom": [31], "all": [16, 31]}[name]
            self.assertEqual([w["layer"] for w in row["windows"]], layers)
            self.assertEqual(row["lines"], [r for r in full["lines"] if r["layer"] in layers])
            patched = apply_lines(self.geometry, row["lines"])
            self.assertEqual(row["inputDigest"], input_digest(self.plan, patched))
            after = projection(self.plan, patched, "S", aperture_mm=1.4)
            self.assertEqual(row["after"], after)
            self.assertAlmostEqual(row["uncoveredAxisMm"], sum(r["uncoveredAxisMm"] for r in after))
            self.assertAlmostEqual(row["uncoveredAreaMm2"], sum(r["uncoveredAreaMm2"] for r in after))
            self.assertAlmostEqual(row["addedLengthMm"], len(layers)*3*80*.0254)
        self.assertEqual(self.rows["none"]["addedAreaMm2"], 0)
        top = self.rows["top"]
        self.assertTrue(0 < top["addedAreaMm2"] < top["addedLengthMm"]*24*.0254)
        self.assertAlmostEqual(self.rows["all"]["addedAreaMm2"], 2*top["addedAreaMm2"])
        top["lines"].clear()
        self.assertEqual(self.rows["all"]["lines"], full["lines"])

    def test_two_blind_sites_on_one_layer_and_budget_exhaustion(self):
        for line in self.geometry["lines"].copy():
            if line["layer"] == 16 and line["start"]["x"] == 140*.0254 and -100*.0254 <= line["start"]["y"] <= -60*.0254:
                self.geometry["lines"].append(dict(line, start=dict(line["start"], x=320*.0254)))
                line["end"] = dict(line["end"], x=240*.0254)
        self.plan["vias"].append(dict(self.plan["vias"][0], x=280))
        for layer in (1, 15):
            self.plan["lines"].append(dict(self.plan["lines"][0], layer=layer, x1=280, x2=280, y1=80, y2=94))
        for limit in (True, 0, 7, 65):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "budget"):
                extents(self.plan, self.geometry, "S", aperture_mm=1.4, max_candidates=limit)
        rows = extents(self.plan, self.geometry, "S", aperture_mm=1.4, max_candidates=8)
        self.assertEqual(len({r["inputDigest"] for r in rows.values()}), 8)
        self.assertEqual([w["layer"] for w in rows["all"]["windows"]], [16, 16, 31])

    def test_diagnostic_ranking_checks_every_mesh_and_frequency(self):
        self.waves["all"] = sweep(self.rows["all"], 152, 147)
        tied = rank(self.rows, self.waves, max_delay_ps=150)
        self.assertEqual(tied["diagnosticChoices"], ["top", "bottom"])
        self.assertIsNone(tied["diagnosticRecommendation"])
        self.waves["top"] = sweep(self.rows["top"], 143, 151)
        result = rank(self.rows, self.waves, max_delay_ps=150)
        self.assertEqual(result["status"], "HOLD")
        self.assertIsNone(result["productAcceptance"])
        self.assertEqual(result["diagnosticRecommendation"], "bottom")
        self.assertTrue(result["comparisonComplete"])
        for name, delay in (("all", 152), ("top", 151)):
            row = result["candidates"][name]
            self.assertAlmostEqual(row["worstDelayPs"], delay)
            self.assertFalse(row["withinBudget"])
            self.assertIn("delay_exceeded", row["reasons"])
        self.assertIn("energy_not_decayed", result["candidates"]["bottom"]["reasons"])
        self.assertIn("sampled_passivity_unconfirmed", result["candidates"]["bottom"]["reasons"])
        self.assertIn("convergence_unverified", result["candidates"]["bottom"]["reasons"])
        laser = {name: sweep(row, 143, 144, 153) for name, row in self.rows.items()}
        result = rank(self.rows, laser, max_delay_ps=150)
        self.assertIsNone(result["diagnosticRecommendation"])
        self.assertAlmostEqual(result["candidates"]["all"]["meshDelayPs"]["laser"], 153)
        row = result["candidates"]["all"]
        self.assertEqual((row["limitingMesh"], row["limitingFrequencyHz"]), ("laser", 2e8))
        for delta, expected in zip(row["successiveDelayDeltaPs"], [1, 9], strict=True):
            self.assertAlmostEqual(delta, expected)
        self.assertIn("delay_delta_not_decreasing", row["reasons"])

    def test_no_evidence_substitution_or_implicit_budget(self):
        for limit in (True, 0, float("nan"), 151):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "budget"):
                rank(self.rows, self.waves, max_delay_ps=limit)
        rows = extents(*coupon(), "S", aperture_mm=1.4)
        result = rank(rows, {k: sweep(v, 120, 130) for k, v in rows.items()}, max_delay_ps=150)
        self.assertIsNone(result["diagnosticRecommendation"])
        self.assertIn("missing_delay_budget", result["candidates"]["all"]["reasons"])
        self.waves["all"] = self.waves.pop("bottom")
        self.waves["top"]["ports"].reverse()
        result = rank(self.rows, self.waves, max_delay_ps=150)
        self.assertFalse(result["comparisonComplete"])
        for name, reason in (("top", "incomparable_sweep"), ("bottom", "missing_summary"), ("all", "input_digest_mismatch")):
            self.assertIn(reason, result["candidates"][name]["reasons"])
            self.assertIsNone(result["candidates"][name]["withinBudget"])
        del self.waves["none"]
        self.assertIsNone(rank(self.rows, self.waves, max_delay_ps=150)["diagnosticRecommendation"])

    def test_local_refinement_can_veto_the_common_grid_winner(self):
        self.assertEqual(rank(self.rows, self.waves, max_delay_ps=150)["diagnosticRecommendation"], "all")
        extra = sweep(self.rows["all"], 140, 141, 152)

        def compare():
            return rank(self.rows, self.waves, max_delay_ps=150, refinements={"all": extra})

        decision = compare()
        self.assertTrue(decision["comparisonComplete"])
        self.assertAlmostEqual(decision["candidates"]["all"]["worstDelayPs"], 152)
        self.assertEqual(decision["diagnosticChoices"], ["top", "bottom"])
        for field, value in (("reportSha256", "a"*64), ("inputDigest", self.rows["none"]["inputDigest"]),
                             ("fine", sweep(self.rows["all"], 140, 150)["fine"])):
            with self.subTest(field=field):
                original, extra[field] = extra[field], value
                self.assertFalse(compare()["comparisonComplete"])
                extra[field] = original
        extra["rawSha256"]["fine-1/port_it_2"] = "e"*64
        self.assertIn("invalid_sweep", compare()["candidates"]["all"]["reasons"])
        self.assertIsNone(compare()["diagnosticRecommendation"])

    def test_phase_roundoff_at_budget(self):
        for delay, expected in [(150, True), (150.000001, False)]:
            for wave in self.waves.values():
                samples = []
                for i in range(1, 11):
                    phi = math.tau * (i * 1e8) * delay * 1e-12
                    samples.append(dict(frequencyHz=i * 1e8, s21=[math.cos(phi), -math.sin(phi)]))
                for mesh in ("coarse", "fine"):
                    wave[mesh]["samples"] = samples
            result = rank(self.rows, self.waves, max_delay_ps=150)
            self.assertIs(result["candidates"]["all"]["withinBudget"], expected)

    def test_bipolar_check_keeps_worst_delay_across_both_pulses(self):
        self.waves["top"] = sweep(self.rows["top"], 151, 139)
        original = rank(self.rows, self.waves, max_delay_ps=150)
        self.assertEqual(original["diagnosticRecommendation"], "all")
        self.assertNotIn("pulseComparisonComplete", original)
        checks = {k: bipolar(row, 130, 135) for k, row in self.rows.items()}
        checks["all"] = bipolar(self.rows["all"], 152, 142)
        for wave in self.waves.values():
            wave["diagnostics"].update(energyDecayed=True, sampledPassive=True, convergenceEstablished=True)
        result = rank(self.rows, self.waves, max_delay_ps=150, pulse_checks=checks)
        self.assertTrue(result["comparisonComplete"] and result["pulseComparisonComplete"])
        self.assertEqual(result["diagnosticRecommendation"], "bottom")
        self.assertEqual(result["status"], "HOLD")
        self.assertIsNone(result["productAcceptance"])
        for name, delay, pulse in (("all", 152, checks["all"]), ("top", 151, self.waves["top"])):
            row = result["candidates"][name]
            self.assertFalse(row["withinBudget"])
            self.assertAlmostEqual(row["worstDelayPs"], delay)
            self.assertEqual(row["limitingPulseHz"], pulse["pulseHz"])
            self.assertEqual((row["limitingMesh"], row["limitingFrequencyHz"]), ("coarse", 2e8))
            self.assertIn("delay_exceeded", row["reasons"])
            self.assertIn("energy_not_decayed", row["reasons"])
            self.assertIn("sampled_passivity_unconfirmed", row["reasons"])
            self.assertIn("convergence_unverified", row["reasons"])
        self.assertAlmostEqual(result["candidates"]["all"]["meshDelayPs"]["coarse"], 140)
        self.assertAlmostEqual(result["candidates"]["all"]["pulseMeshDelayPs"]["coarse"], 152)
        self.assertAlmostEqual(result["candidates"]["all"]["pulseShiftPs"]["coarse"], 12)
        self.assertAlmostEqual(result["candidates"]["all"]["pulseSuccessiveDelayDeltaPs"][0], 10)

    def window_inputs(self):
        waves = {k: sweep(row, 140, 141, 143) for k, row in self.rows.items()}
        checks = {k: bipolar(row, 130, 135, 139) for k, row in self.rows.items()}
        windows = {k: dict(cutoffS=7e-9, delaysPs={
            pulse: {mesh: [100, 142, 110] for mesh in ("coarse", "fine", "laser")}
            for pulse in ("gaussian", "bipolar")}) for k in self.rows}
        return waves, checks, windows

    def test_common_window_can_only_veto_full_record_choices(self):
        waves, checks, windows = self.window_inputs()
        checks["top"] = bipolar(self.rows["top"], 151, 138, 139)
        before = rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks)
        self.assertNotIn("commonWindowCutoffS", before)
        self.assertNotIn("limitingWindow", before["candidates"]["all"])
        windows["all"]["delaysPs"]["bipolar"]["laser"][2] = 152
        windows["bottom"]["delaysPs"]["gaussian"]["fine"][0] = 150
        result = rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=windows)
        self.assertEqual(result["status"], "HOLD")
        self.assertIsNone(result["productAcceptance"])
        self.assertEqual(result["commonWindowCutoffS"], 7e-9)
        self.assertEqual(result["fullWindowDiagnosticChoices"], before["diagnosticChoices"])
        self.assertTrue(result["commonWindowChangedChoices"])
        self.assertEqual(result["diagnosticRecommendation"], "bottom")
        rows = result["candidates"]
        self.assertAlmostEqual(rows["all"]["fullWindowWorstDelayPs"], 143)
        self.assertEqual(rows["all"]["commonWindowWorstDelayPs"], 152)
        self.assertTrue(rows["all"]["commonWindowVeto"])
        self.assertFalse(rows["top"]["commonWindowVeto"])
        self.assertTrue(rows["bottom"]["withinBudget"])
        for name, ps, window, pulse, mesh, freq in (
            ("all", 152, "common", checks, "laser", 3e8),
            ("top", 151, "full", checks, "coarse", 2e8),
            ("bottom", 150, "common", waves, "fine", 1e8),
        ):
            row = rows[name]
            self.assertAlmostEqual(row["worstDelayPs"], ps)
            self.assertEqual(row["limitingWindow"], window)
            self.assertEqual(row["limitingPulseHz"], pulse[name]["pulseHz"])
            self.assertEqual((row["limitingMesh"], row["limitingFrequencyHz"]), (mesh, freq))
            self.assertEqual(row["reasons"].count("delay_exceeded"), int(ps > 150))
        windows["all"]["delaysPs"]["bipolar"]["laser"][2] = 142
        same = rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=windows)
        self.assertFalse(same["commonWindowChangedChoices"])
        self.assertEqual(same["diagnosticRecommendation"], before["diagnosticRecommendation"])

    def test_common_window_checks_last_frequency_of_separate_refinements(self):
        refined, checks, windows = self.window_inputs()
        for name in self.rows:
            for pulse, wave in (("gaussian", refined[name]), ("bipolar", checks[name])):
                for mesh, trace in windows[name]["delaysPs"][pulse].items():
                    for i in range(4, 11):
                        phi = math.tau * i * 1e8 * 140e-12
                        pair = [math.cos(phi), -math.sin(phi)]
                        wave[mesh]["samples"].append(dict(frequencyHz=i*1e8, s21=pair, s12=pair))
                        trace.append(140)
            windows[name]["delaysPs"]["gaussian"]["laser"][-1] = 150.001
            for mesh in ("coarse", "fine"):
                self.waves[name][mesh] = refined[name][mesh]
        result = rank(self.rows, self.waves, max_delay_ps=150, refinements=refined,
                      pulse_checks=checks, common_window=windows)
        self.assertTrue(result["comparisonComplete"])
        self.assertEqual(result["fullWindowDiagnosticChoices"], ["all"])
        self.assertEqual(result["diagnosticChoices"], [])
        self.assertIsNone(result["diagnosticRecommendation"])
        self.assertTrue(all(row["limitingFrequencyHz"] == 1e9 for row in result["candidates"].values()))
        # A matching local pulse pair still cannot substitute a different mesh for one extent.
        for study in (refined["top"], checks["top"]):
            for drive in study["laser"]["drives"]:
                drive["timestepS"] *= .99
        with self.assertRaisesRegex(ValueError, "common window"):
            rank(self.rows, self.waves, max_delay_ps=150, refinements=refined,
                 pulse_checks=checks, common_window=windows)

    def test_common_window_requires_same_cutoff_and_all_replayed_traces(self):
        waves, checks, windows = self.window_inputs()
        with self.assertRaisesRegex(ValueError, "common window"):
            rank(self.rows, waves, max_delay_ps=150, common_window=windows)
        changes = [
            lambda w: w.pop("top"),
            lambda w: w.update(other=w["all"]),
            lambda w: w["all"].update(cutoffS=7.1e-9),
            lambda w: w["none"].pop("cutoffS"),
            lambda w: w["all"]["delaysPs"].pop("gaussian"),
            lambda w: w["none"]["delaysPs"]["gaussian"].pop("laser"),
            lambda w: w["bottom"]["delaysPs"]["bipolar"]["coarse"].pop(),
            lambda w: w["top"]["delaysPs"]["gaussian"]["fine"].append(120),
        ]
        for i, change in enumerate(changes):
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "common window"):
                altered = deepcopy(windows)
                change(altered)
                rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=altered)
        for value in (0, -1, True, None, "150", math.inf, math.nan):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "common window"):
                altered = deepcopy(windows)
                altered["all"]["delaysPs"]["bipolar"]["laser"][0] = value
                rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=altered)
            with self.subTest(cutoff=value), self.assertRaisesRegex(ValueError, "common window"):
                altered = {k: dict(row, cutoffS=value) for k, row in windows.items()}
                rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=altered)
        del checks["top"]["laser"]
        with self.assertRaisesRegex(ValueError, "common window"):
            rank(self.rows, waves, max_delay_ps=150, pulse_checks=checks, common_window=windows)

    def test_partial_pulse_check_reports_violations_without_recommending(self):
        extra = sweep(self.rows["all"], 140, 141, 144)
        pulse = bipolar(self.rows["all"], 135, 139, 153)
        del pulse["coarse"], pulse["fine"]
        checks = {"all": pulse}
        result = rank(self.rows, self.waves, max_delay_ps=150, refinements={"all": extra}, pulse_checks=checks)
        self.assertFalse(result["comparisonComplete"] or result["pulseComparisonComplete"])
        self.assertIsNone(result["diagnosticRecommendation"])
        row = result["candidates"]["all"]
        self.assertEqual(row["missingPulseMeshes"], ["coarse", "fine"])
        self.assertAlmostEqual(row["worstDelayPs"], 153)
        self.assertEqual(row["limitingMesh"], "laser")
        self.assertIs(row["withinBudget"], False)
        for name in ("none", "top", "bottom"):
            self.assertIn("missing_pulse_check", result["candidates"][name]["reasons"])
            self.assertIsNone(result["candidates"][name]["withinBudget"])
        checks = {k: bipolar(row, 130, 135) for k, row in self.rows.items()}
        result = rank(self.rows, self.waves, max_delay_ps=150, refinements={"all": extra}, pulse_checks=checks)
        self.assertEqual(result["candidates"]["all"]["missingPulseMeshes"], ["laser"])
        self.assertIsNone(result["diagnosticRecommendation"])
        # Even a known violation cannot stand in for complete pulse coverage.
        checks["all"] = pulse
        checks["top"] = bipolar(self.rows["top"], 151, 141)
        result = rank(self.rows, self.waves, max_delay_ps=150, refinements={"all": extra}, pulse_checks=checks)
        self.assertEqual(result["diagnosticChoices"], ["bottom"])
        self.assertFalse(result["comparisonComplete"] or result["pulseComparisonComplete"])
        self.assertIsNone(result["diagnosticRecommendation"])
        self.assertIsNone(rank(self.rows, self.waves, max_delay_ps=150, pulse_checks={})["diagnosticRecommendation"])

    def test_bipolar_requires_matching_scope_and_both_drives(self):
        checks = {k: bipolar(row, 130, 135) for k, row in self.rows.items()}
        valid = checks["all"]
        changes = [
            lambda s: s.update(inputDigest=self.rows["top"]["inputDigest"]),
            lambda s: s.update(reportSha256="f"*64),
            lambda s: s["ports"].reverse(),
            lambda s: s["pulseHz"].update(center=6e8),
            lambda s: s.update(excitation="gaussian"),
            lambda s: s.update(status="PASS"),
            lambda s: s["rawSha256"].pop("fine-2/port_it_1"),
            lambda s: s["fine"]["drives"].pop(),
            lambda s: s["coarse"]["samples"][0].pop("s12"),
            lambda s: s["fine"]["drives"][1].update(sampleStride=9),
            lambda s: s.update(assumptions=["different dielectric"]),
            lambda s: s["fine"]["samples"][1].update(frequencyHz=2.1e8),
            lambda s: s["coarse"].update(drives=s["fine"]["drives"]),
        ]
        for i, change in enumerate(changes):
            with self.subTest(i=i):
                checks["all"] = deepcopy(valid)
                change(checks["all"])
                result = rank(self.rows, self.waves, max_delay_ps=150, pulse_checks=checks)
                self.assertFalse(result["comparisonComplete"] or result["pulseComparisonComplete"])
                self.assertIsNone(result["diagnosticRecommendation"])
                self.assertIn("invalid_pulse_check", result["candidates"]["all"]["reasons"])
        with self.assertRaisesRegex(ValueError, "unknown candidate"):
            rank(self.rows, self.waves, max_delay_ps=150, pulse_checks={"other": valid})

    def test_bad_sweep_or_different_band(self):
        self.waves["all"]["fine"]["samples"][1]["s21"] = [float("nan"), 0]
        self.waves["bottom"]["rawSha256"].clear()
        for mesh in ("coarse", "fine"):
            self.waves["top"][mesh]["samples"].pop()
        result = rank(self.rows, self.waves, max_delay_ps=150)
        self.assertEqual(result["diagnosticChoices"], ["none"])
        self.assertIsNone(result["diagnosticRecommendation"])
        for name in ("all", "bottom"):
            self.assertIn("invalid_sweep", result["candidates"][name]["reasons"])
        self.assertIn("incomparable_sweep", result["candidates"]["top"]["reasons"])
