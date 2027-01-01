"""Controls for interval-based HDI screening and MLCC error propagation."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from route_agent.integrations.lceda import joint, loop_model
from route_agent.tests.test_lceda_adaptive import geometry
from route_agent.tests.test_lceda_hdi_feedback import part
from route_agent.tests.test_lceda_via_loop import fixture
from scripts import lceda_hdi_feedback as hdi
from scripts import lceda_hdi_robust as robust


class RobustFeedback(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.geom = geometry()
        self.model = dict(limitC=30, impedanceTolerance=.05, robust=robust.budget([.25, 3, .002, .5]))
        self.spec = self.geom["electricalIntent"]["nets"]

    def estimate(self, z=50, delay=12, peak=.008, rise=2, *, residual=0., spread=0.):
        center = dict(equivalentOhm=z, maxDelayPs=delay, peakOhm=peak, riseK=rise)
        return robust.intervals(center, dict.fromkeys(center, spread), dict(loadRadiusOhm=residual),
                                self.model, self.spec["C"], self.spec["V"])

    def choose(self, *cases, nominal=False):
        plans = {str(i): dict(unit="mil", vias=[], lines=[
            dict(net=n, width=10+i, x1=10, x2=80, y1=y, y2=y, layer=1) for n, y in zip("CV", [30, 70])])
                 for i in range(len(cases))}

        def solve(plan, geom, device, model, dest, **kwargs):
            dest.mkdir(exist_ok=True)
            result = cases[int(dest.name)]
            center = result["center"]
            usage = dict(si=max(abs(center["equivalentOhm"]-50)/2.5, center["maxDelayPs"]/30),
                         pdn=center["peakOhm"]/.02, thermal=center["riseK"]/5)
            return dict(utilization=usage) if nominal else dict(robust=result, utilization=usage)

        evaluate = hdi.feedback(self.root, self.geom, {} if nominal else self.model, {},
                                signal=("C", ()), rail=("V", ()))
        with patch.object(hdi, "solve", solve):
            return joint.choose(plans, self.geom, evaluate=evaluate)

    def test_each_model_error_must_be_declared_and_positive(self):
        for invalid in [None, [], [1]*3, [1]*5, *[[1, 1, 1, x] for x in (0, -1, True, float("nan"), float("inf"))]]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                robust.budget(invalid)
        for invalid in (float("nan"), -1, True):
            with self.assertRaises(ValueError):
                self.estimate(residual=invalid)
        self.model["robust"]["additionalRadius"].pop("peakOhm")
        with self.assertRaisesRegex(ValueError, "missing"):
            self.estimate()

    def test_both_impedance_sides_and_delay_control_worst_signal(self):
        low = self.estimate(z=47.6)["normalized"]
        high = self.estimate(z=52.4)["normalized"]
        self.assertEqual(low, high)
        self.assertAlmostEqual(low["si"][1], 1.06)
        self.assertEqual(self.estimate(delay=0)["normalized"]["si"], [0, .1])
        self.assertEqual(self.estimate(delay=27)["normalized"]["si"], [.8, 1.])
        for case, reason in [(self.estimate(z=47.6), "si"), (self.estimate(delay=28), "si"),
                             (self.estimate(rise=4.75), "thermal")]:
            with self.subTest(reason=reason):
                decision = self.choose(case)
                self.assertEqual(decision["rejected"], {"0": [reason]})
                self.assertIsNone(decision["winner"])

    def test_model_and_numerical_radii_add_and_drive_power_retry(self):
        case = self.estimate(peak=.017, residual=.001, spread=.0001)
        decision = self.choose(case)
        self.assertIsNone(decision["winner"])
        self.assertEqual(decision["reason"], "no_feasible_plan")
        self.assertEqual(decision["rejected"], {"0": ["pdn"]})
        row = decision["evidence"]["0"]
        self.assertGreater(row["evidence"]["nextProfiles"]["V"]["widthMm"], .254)
        self.assertAlmostEqual(row["utilization"]["pdn"], 1.005)
        self.assertEqual(row["utilization"]["pdn"], row["pdn"][1])
        self.assertEqual(robust.nominal(decision)["winner"], "0")
        nominal = self.choose(case, nominal=True)
        self.assertEqual(nominal["winner"], "0")
        point = nominal["evidence"]["0"]
        self.assertEqual(point["pdn"], [point["utilization"]["pdn"]]*2)
        self.assertNotEqual(row["modelDigest"], point["modelDigest"])

    def test_strict_dominance_and_unresolved_overlap(self):
        best = self.estimate()
        worse = self.estimate(delay=21, peak=.014, rise=3.5)
        self.assertEqual(self.choose(best, worse)["winner"], "0")
        close = self.estimate(delay=15, peak=.01, rise=2.5)
        decision = self.choose(best, close)
        self.assertIsNone(decision["winner"])
        self.assertEqual(decision["frontier"], ["0", "1"])
        self.assertEqual(decision["reason"], "uncertain_comparison")
        self.assertEqual(robust.nominal(decision)["winner"], "0")

    def test_reference_gap_stops_search_without_scoring_the_missing_solve(self):
        _, geom = fixture()
        plan = dict(unit="mil", vias=[], lines=[dict(net="P", layer=1, x1=161, x2=270, y1=100, y2=100, width=5)])
        with self.assertRaises(hdi.via_loop.ReferenceGap) as gap:
            hdi.via_loop.projection(plan, geom, "P", aperture_mm=.5)
        complete = dict(unit="mil", vias=[], lines=[dict(net=n, width=10, layer=1, x1=10, x2=80, y1=y, y2=y)
                                                  for n, y in zip("CV", [30, 70])])
        other = dict(complete, lines=[dict(r, width=11) for r in complete["lines"]])
        callback = hdi.feedback(self.root, self.geom, self.model, {}, signal=("C", ()), rail=("V", ()))
        solved = dict(utilization=dict(si=.4, pdn=.4, thermal=.4), robust=self.estimate())
        (self.root/"0").mkdir()
        with patch.object(hdi, "solve", side_effect=[solved, gap.exception]):
            first = joint.choose({"0": complete}, self.geom, evaluate=callback)
            with self.assertRaises(hdi.via_loop.ReferenceGap):
                joint.choose({"0": complete, "1": other}, self.geom, evaluate=callback)
        hold = callback.hold
        self.assertIsNone(hold["winner"])
        self.assertEqual(hold["completedDecision"]["winner"], first["winner"])
        self.assertEqual(hold["evidence"], first["evidence"])
        self.assertNotIn("1", hold["completedDecision"]["costs"])
        self.assertEqual(hold["rejected"], {"1": ["referenceGap"]})
        self.assertGreater(hold["unsolved"]["uncoveredAreaMm2"], 0)
        self.assertEqual(hold["unsolved"]["inputDigest"], joint.input_digest(other, self.geom))
        self.assertEqual(hdi.read(self.root/"1/rejection.json")["plan"], other)
        self.assertFalse((self.root/"1/result.json").exists())
        for model, failure in (({}, gap.exception), (self.model, ValueError("unverified reference"))):
            callback = hdi.feedback(self.root, self.geom, model, {})
            with patch.object(hdi, "solve", side_effect=failure), self.assertRaises(ValueError):
                callback({"0": complete}, self.geom)
            self.assertFalse(hasattr(callback, "hold"))


class BypassDisk(unittest.TestCase):
    def setUp(self):
        self.hz = np.geomspace(1e4, 3e7, 41)
        self.branch = dict(tapIndex=1, stub=[part(2)], esrOhm=.01, eslH=.7e-9, capacitanceF=.2e-6,
                           bandHz=[1e4, 3e7], source={"sha256": "a"*64})
        self.power = [part(2), part(3)]
        self.center = hdi.bias.impedance(self.branch, self.hz)
        self.expected = loop_model.impedance(self.power, self.branch, self.hz, **hdi.SOURCE)

    def test_all_residual_phases_inside_envelope_with_stub_and_rail(self):
        radius = abs(self.center)*.1
        bound = robust.disk_radius(self.power, self.branch, hdi.SOURCE, self.hz, self.center, radius, self.expected)
        s = 2j*np.pi*self.hz
        rail = loop_model._input(self.power[1:], s, .01+s*1e-9)
        for phase in np.linspace(0, 2*np.pi, 65):
            cap = self.center + radius*np.exp(1j*phase)
            bypass = loop_model._input(self.branch["stub"], s, cap)
            trial = loop_model._input(self.power[:1], s, 1/(1/rail+1/bypass))
            self.assertTrue(np.all(abs(trial-self.expected) <= bound+1e-14))

    def test_exact_resistive_extremum_and_network_pole(self):
        hz = np.array([1e4])
        branch = dict(tapIndex=0, stub=[])
        source = dict(source_ohm=1, source_h=0)

        def radius(r):
            return robust.disk_radius([], branch, source, hz, np.array([1.]), np.array([r]), np.array([.5]))

        self.assertAlmostEqual(radius(.5)[0], .5-1/3)
        with self.assertRaisesRegex(ValueError, "pole"):
            radius(2.)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            robust.disk_radius(self.power, self.branch, hdi.SOURCE, self.hz, self.center,
                               abs(self.center)*.1, self.expected*1.01)

    def test_reject_wrong_band_changed_device_and_nonpassive_s1p(self):
        def trial(hz):
            return robust.s1p_trial(None, self.power, self.branch, hdi.SOURCE, hz, self.expected, None)

        for hz in (self.hz[:-1], self.hz[1:], np.repeat(self.hz, 2)):
            with self.assertRaisesRegex(ValueError, "band"):
                trial(hz)
        for evidence in ((self.center, {}), (-self.center, self.branch["source"])):
            with patch.object(hdi.bias.cap, "load", return_value=evidence), self.assertRaisesRegex(ValueError, "evidence"):
                trial(self.hz)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_alternate_numerics_and_residuals_survive_full_circuit_solve(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))/"ac"
        device = dict(self.branch, baseline=dict(self.branch, capacitanceF=.7e-6), voltageV=1, ambientC=25)
        model = dict(source=hdi.SOURCE, load=dict(currentRmsA=.8), via={}, apertureMm=1.4,
                     limitC=30, impedanceTolerance=.05, robust=robust.budget([.25, 3, .002, .5]))
        alternate = {k: dict(inductanceH=.61e-9, capacitanceF=.4e-12)
                     for k in ("fdFine", "fdCoarse", "femCoarse")}
        signal = [dict(part(2), layer=1, alternateLC=alternate)]
        paths = [(signal, 0, []), (self.power, 1, self.branch["stub"])]

        def measured(folder, hz):
            return hdi.bias.impedance(device["baseline"], hz)*1.01, device["source"]

        with patch.object(loop_model, "paths", side_effect=paths), \
                patch.object(hdi.via_loop, "projection", return_value={}), \
                patch.object(hdi.bias.cap, "load", measured):
            result = hdi.solve({}, geometry(), device, model, root, signal=("C", ()), rail=("V", ()))
        report = result["robust"]
        self.assertAlmostEqual(report["s1p"]["maxRelativeZ"], .01/1.01)
        self.assertGreater(report["s1p"]["loadRadiusOhm"], 0)
        self.assertGreater(report["numericalSpread"]["equivalentOhm"], 0)
        self.assertGreater(report["numericalSpread"]["riseK"], 0)
        self.assertEqual(result["outputs"]["s1p.csv"], hdi.digest(root/"s1p.csv"))
        for metric, (low, high) in report["normalized"].items():
            self.assertLess(low, result["utilization"][metric])
            self.assertGreater(high, result["utilization"][metric])
