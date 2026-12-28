"""Only comparable, feasible, numerically resolved alternatives may enter the board plan."""
import hashlib
import json
import unittest

from shapely import LineString, box

from route_agent.integrations.lceda.feedback import optimize
from scripts.lceda_coupled_field import _project, signature
from scripts.lceda_optimize import assess, bind, choose


class FeedbackTests(unittest.TestCase):
    def test_dominance_limits_and_stable_ties(self):
        scores = dict(a={"s": 1, "r": 2}, b={"s": 2, "r": 3}, c={"s": 2, "r": 1},
                      d={"s": 1, "r": 2}, e={"s": 0, "r": 99})
        result = optimize(scores, weights={"s": 1, "r": 1}, limits={"r": 5})
        self.assertEqual(result["frontier"], ["a", "c", "d"])
        self.assertEqual(result["winner"], "a")
        self.assertEqual(result["rejected"], {"e": ["r"]})
        self.assertEqual(result["bounds"]["r"], (1, 3))
        self.assertEqual(optimize(scores, weights={"s": 1, "r": 4}, limits={"r": 5})["winner"], "c")
        with self.assertRaisesRegex(ValueError, "no feasible"):
            optimize(scores, weights={"s": 1}, limits={"r": .1})

    def test_no_imputed_unknown_metrics(self):
        for v in [None, True, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                optimize({"a": {"loss": v}}, weights={"loss": 1})
        with self.assertRaises(ValueError):
            optimize({"a": {}}, weights={"loss": 1})

    def test_no_electrical_cost_outside_solved_window(self):
        points = [(0, -30), (0, -9), (3, -6), (3, 6), (0, 9), (0, 30)]
        rows = [dict(x1=x, y1=y, x2=u, y2=v) for (x,y), (u,v) in zip(points, points[1:])]
        trace = LineString([points[0], points[-1]])
        self.assertGreater(_project(rows, trace, box(-8, -12, 8, 12), 2)[1], 0)
        with self.assertRaisesRegex(ValueError, "window"):
            _project(rows, trace, box(-8, -8, 8, 8), 2)

    def _inputs(self):
        source = dict(board="b", snapshot="s", pcb="x", copper=[1, 15, 2])
        c = dict(meshSha256="mesh", Cdd_fF=5., Cdc_fF=.1)
        field = dict(before=c, after=c)
        pair = dict(coarse=field, fine=field, pairSha256="trace", skewMm=.01)
        f = dict(source=source, candidates=[pair], nets=["A", "B"], windowMil=[0, 0, 10, 10],
                 gapMil=4., reopened=None, productAcceptance=None)

        def site(key, conversion, delta):
            return dict(reviewSha256=key, distanceMm=.5, mateDistanceMm=.6, pdnWorstDeltaMicroOhm=delta,
                        si=dict(pair=["P", "N"], marginMm=1.6, dk=4., paths=[dict(ports=[1, 2]), dict(ports=[3, 4])],
                                refinementAgreement=True, algebraAgreement=True, scd21Abs=[conversion]),
                        pdn=[dict(pour="core", net="VCC", layer=22, thicknessUm=17, deltaMicroOhm=dict(x=delta, y=delta))])

        a, b = site("one", .01, 20), site("two", .02, 10)
        v = dict(source=source.copy(), applied=False, productAcceptance=None, windowMil=[20, 0, 30, 10],
                 frequenciesHz=[1e7], baseline=site("base", .05, 0), candidates=[a, b])
        return f, v

    def test_si_and_supply_trade_off_changes_the_frozen_choice(self):
        f, v = self._inputs()
        _, b = v["candidates"]
        for metric, win in [("conversion", "one"), ("resistanceMicroOhm", "two")]:
            result = choose(f, v, .02, .8, weights={metric: 2})
            self.assertEqual(result["selected"]["reviewSha256"], win)
        self.assertEqual(choose(f, v, .02, .8, limits={"conversion": .011})["selected"]["reviewSha256"], "one")
        with self.assertRaisesRegex(ValueError, "no feasible"):
            choose(f, v, .001, .8)
        b["pdn"][0]["deltaMicroOhm"]["y"] = float("nan")
        with self.assertRaisesRegex(ValueError, "sample"):
            choose(f, v, .02, .8)
        b["pdn"][0]["deltaMicroOhm"]["y"] = 10
        b["pdn"][0]["layer"] = 23
        with self.assertRaisesRegex(ValueError, "incomparable"):
            choose(f, v, .02, .8)
        b["pdn"][0]["layer"] = 22
        b["si"]["refinementAgreement"] = False
        with self.assertRaisesRegex(ValueError, "solve"):
            choose(f, v, .02, .8)
        v["source"]["snapshot"] = "different"
        with self.assertRaisesRegex(ValueError, "baselines"):
            choose(f, v, .02, .8)

    def _readback(self):
        fields, vias = self._inputs()
        proposal = dict(board="b", snapshot="s", pcb="x", changes=[], plan={})
        pair = fields["candidates"][0]
        pair["pairSha256"] = signature(proposal)
        site = vias["candidates"][0]
        point = dict(xMil=25, yMil=5, distanceMm=site["distanceMm"])
        mate = dict(net="N", distanceMm=site["mateDistanceMm"])
        review = dict(savedSha256="b", reopenedSha256="s", pcb="x", net="P", candidate=point,
                      mate=mate, affectedPours=["core"])
        raw = json.dumps(review).encode()
        site.update(**point, reviewSha256=hashlib.sha256(raw).hexdigest())
        vias.update(candidates=[site], wallUmAssumed=20, rhoOhmMAssumed=1.72e-8)
        decision = bind(fields, vias, {pair["pairSha256"]: proposal}, {site["reviewSha256"]: raw},
                        max_skew_mm=.02, max_mm=.8, limits={"resistanceMicroOhm": 25})
        final = dict(fields["source"], board="final", snapshot="reopened")
        binding = dict(viaId="V")
        measured = dict(fields, reopened=dict(final, repour=binding),
                        candidates=[dict(pair, pairSha256=signature(json.loads(decision[1])))])
        actual = dict(review, savedSha256="final", reopenedSha256="reopened", status="reuse",
                      nearestVia="V", mate=dict(mate, nearestVia="V"))
        verified = dict(after=final, binding=binding, actualReview=actual, pdnComplete=True,
                        pdn=[dict(site["pdn"][0], deltaMicroOhm=dict(x=21, y=25))], si=site["si"],
                        windowMil=vias["windowMil"], frequenciesHz=vias["frequenciesHz"],
                        wallUmAssumed=20, rhoOhmMAssumed=1.72e-8, productAcceptance=None)
        return (decision, fields, vias, measured), verified

    def test_readback_replans_only_above_the_frozen_budget(self):
        args, verified = self._readback()
        result = assess(*args, verified)
        self.assertEqual(result["selectionSha256"], json.loads(args[0][1])["selectionSha256"])
        self.assertEqual(result["predicted"]["resistanceMicroOhm"], 20)
        self.assertEqual(result["actual"]["resistanceMicroOhm"], 25)
        self.assertEqual(result["error"]["resistanceMicroOhm"], 5)
        self.assertFalse(result["replanRequired"])
        self.assertIsNone(result["productAcceptance"])
        verified["pdn"][0]["deltaMicroOhm"]["x"] = 26
        result = assess(*args, verified)
        self.assertEqual(result["violated"], ["resistanceMicroOhm"])
        self.assertTrue(result["replanRequired"])

    def test_readback_rejects_stale_or_unconfirmed_review(self):
        for update in (dict(savedSha256="b"), dict(reopenedSha256="s"), dict(status="suggestion")):
            with self.subTest(update=update):
                args, verified = self._readback()
                verified["actualReview"].update(update)
                with self.assertRaisesRegex(ValueError, "unbound"):
                    assess(*args, verified)

    def test_incomplete_power_readback_is_never_scored(self):
        for complete in (False, None, 1):
            with self.subTest(complete=complete):
                args, verified = self._readback()
                verified["pdnComplete"] = complete
                if complete is False:
                    verified["pdn"][0].update(solve=None, deltaMicroOhm=None)
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    assess(*args, verified)
