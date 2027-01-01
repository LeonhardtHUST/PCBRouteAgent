"""Check the native line save and return review as two distinct, ordered steps."""
import math
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from route_agent.integrations.lceda.feedback import optimize
from route_agent.tests import test_lceda_return as example
from route_agent.tests import test_lceda_transition as pair
from scripts import lceda_transition_feedback as feedback
from scripts.lceda_native_transition import Transition, _anchors, encode, sha, updated


class NativeTransition(unittest.TestCase):
    def setUp(self):
        fixture = pair.TransitionTests()
        fixture.setUp()
        self.ctx = ctx = Transition.__new__(Transition)
        ctx.legs = fixture.legs
        ctx.source = dict(board="A", snapshot="S", pcb="B")
        ctx.pair = ["P", "N"]
        ctx.data = {k: dict(lines=leg) for k, leg in zip(ctx.pair, ctx.legs)}
        ctx.anchors = list(_anchors(ctx.legs, 1))
        ctx.constraints = {k: v for k, v in fixture.limits.items() if k not in ctx.anchors[0]}
        ctx.limits = dict(minOverlapMil=5)
        self.search = fixture.search
        self.plan, = fixture.candidates()
        self.request = ctx.request(self.plan)

    def test_site_screen_observes_hard_limits_before_selecting_representatives(self):
        costs = {k: dict(resistanceMicroOhm=r, distanceMm=d) for k, r, d in
                 (("far", 670, .78), ("a", 678, .74), ("b", 679, .73), ("near", 681, .7))}
        rank, keys = feedback._rank_sites(costs, dict(distanceMm=.74, resistanceMicroOhm=679, skewMm=.01))
        self.assertEqual(keys, ["a", "b"])
        self.assertEqual(set(rank["rejected"]), {"far", "near"})
        with self.assertRaisesRegex(ValueError, "no feasible"):
            feedback._rank_sites(costs, dict(distanceMm=.72, resistanceMicroOhm=679))

    def test_every_site_fits_independent_measurement_before_the_first_solve(self):
        config = {"route": {"pair": ["P", "N"]},
                  "return": dict(windowMil=[-70, -70, 70, 70], maxMm=.8, sizeMil=[18, 8])}
        reviews = [dict(candidate=dict(xMil=x, yMil=0, diameterMil=18)) for x in (39, 42)]
        with patch.object(feedback.via, "_reviews", return_value=reviews), \
                patch.object(feedback.via.dc, "_read") as read, \
                self.assertRaisesRegex(ValueError, "outside measurement window"):
            feedback._sites(None, b"", b"", config)
        read.assert_not_called()

    def test_readback_uses_the_same_barrel_for_both_meshes(self):
        anchors = [[-10.7, 20.3], [-9., 22.]]
        point = dict(xMil=-10.7, yMil=20.3)
        y = math.nextafter(20.3, math.inf)
        barrel = dict(PrimitiveId="v", Net="GND", X=-10.7, Y=y)
        actual = feedback._readback_anchors(anchors, point, "v", [barrel])
        self.assertEqual(actual, [[-10.7, y], [-9., 22.]])
        self.assertEqual(anchors[0], [-10.7, 20.3])
        # A duplicate rounded coordinate used to produce a degenerate cell.
        grid, _ = feedback.peec.axis(20., 23., 1., [v[1] for v in actual] + [y])
        self.assertIn(y, grid)
        for vias in ([], [barrel, barrel], [dict(barrel, Net="VDD")], [dict(barrel, Y=math.nan)],
                     [dict(barrel, Y=math.nextafter(y, math.inf))], [dict(barrel, PrimitiveId="other")]):
            with self.subTest(vias=vias), self.assertRaises(ValueError):
                feedback._readback_anchors(anchors, point, "v", vias)
        for wrong in (anchors[1:], anchors * 2):
            with self.assertRaises(ValueError):
                feedback._readback_anchors(wrong, point, "v", [barrel])

    def test_matched_scoring_compares_each_frequency_on_both_fine_grids(self):
        common = dict(pair=["P", "N"], paths=[1, 2], referenceAnchorsMil=[(2, 3), (3, 2)], referenceContactsMil=[],
                      referenceCopper={15: "a", 32: "b"}, dk=4, returnVias=[],
                      meshes=[dict(pitchMm=p, checks=[dict(hz=f) for f in feedback.peec.FREQUENCIES])
                              for p in feedback.peec.PITCH_MM],
                      meshScd21Abs=[[.8]*3, [.5]*3, [.25, .125, .25], [.25]*3])
        bare = [dict(common, marginMm=m) for m in (1.6, 1.4)]
        added = [dict(r, returnVias=[dict(X=2, Y=3)], meshScd21Abs=[[.9]*3, [.7]*3, [.125]*3, [.125]*3])
                 for r in bare]
        self.assertEqual(feedback._matched(bare, added), dict(conversion=.125, conversionRise=0.))
        added[1]["meshScd21Abs"][2][1] = .1875
        self.assertEqual(feedback._matched(bare, added), dict(conversion=.1875, conversionRise=.0625))
        swapped = deepcopy(common["meshes"])
        swapped[-1]["checks"].reverse()
        for change in (dict(paths=[]), dict(referenceCopper={}), dict(marginMm=1.6), dict(meshes=[]),
                       dict(meshes=swapped), dict(returnVias=[dict(X=3, Y=2)]), dict(returnVias=[dict(X=5, Y=2)]),
                       dict(returnVias=[]), dict(meshScd21Abs=[[.1]*3]*3)):
            with self.subTest(change=change), patch.dict(added[1], change), self.assertRaises(ValueError):
                feedback._matched(bare, added)

    def test_copper_readback_updates_shared_costs_without_moving_the_joint_solve(self):
        base = dict(skewMm=0, skewPs=0, reflection=.02, impedanceErrorOhm=1, uncoupledMm=3,
                    resistanceMicroOhm=676, distanceMm=.74, conversion=.002)
        costs = {"a/x": base, "b/x": dict(base, skewPs=1), "a/y": dict(base, distanceMm=.75)}
        rank = optimize(costs, weights=dict(resistanceMicroOhm=1), limits=dict(distanceMm=.8))
        measured = dict(base, resistanceMicroOhm=676.00001, reflection=.021, conversion=.001)
        failed, revised = feedback._rescore(rank, measured)
        self.assertFalse(failed)
        self.assertEqual(revised["costs"]["a/x"], measured)
        self.assertEqual(revised["costs"]["b/x"], dict(costs["b/x"], resistanceMicroOhm=676.00001))
        self.assertEqual(revised["costs"]["a/y"], dict(costs["a/y"], reflection=.021))
        self.assertEqual(revised["winner"], "a/y")
        self.assertEqual(base["resistanceMicroOhm"], 676)
        self.assertEqual(feedback._rescore(rank, dict(base, distanceMm=.81)), (["distanceMm"], None))

    def test_autoselect_short_via_launch_and_measure_reordered_ids(self):
        ctx = self.ctx
        self.assertEqual(ctx.anchors, [dict(line="P", mate_line="N", tune_line="N")])
        self.assertEqual(list(_anchors(ctx.legs[::-1], 1)), [dict(line="N", mate_line="P", tune_line="N")])
        before = deepcopy(ctx.data)
        changed = updated(ctx.data, ctx.pair, self.plan)
        self.assertEqual(before, ctx.data)
        for net in changed.values():
            net["lines"].reverse()
        report = ctx.measure(changed, self.request, 6)
        self.assertAlmostEqual(report["normalGapMil"], 6)
        self.assertLess(report["skewAfterMm"], report["skewBeforeMm"])
        for key in ("N1", "N/5"):
            bad = deepcopy(changed)
            row, = [r for r in bad["N"]["lines"] if r["id"] == key]
            row["widthMil"] += .1
            with self.assertRaises(ValueError):
                ctx.measure(bad, self.request, 6)

    def test_screen_does_not_use_a_missing_reference(self):
        with patch.object(self.ctx, "projection", side_effect=[ValueError("missing plane"), {}]):
            accepted, reasons = self.ctx.candidates(self.search | dict(leads=[2, 3]))
        self.assertEqual(reasons["missing plane"], 1)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["leadMil"], 3)
        self.ctx.limits["minOverlapMil"] = 100
        with self.assertRaisesRegex(ValueError, "no referenced"):
            self.ctx.candidates(self.search)

    def test_imported_pair_must_round_together_at_every_new_endpoint(self):
        ctx = self.ctx
        shift = .0000472
        for leg in ctx.legs:
            for r in leg:
                r["xyMil"] = [(x+shift, y) for x, y in r["xyMil"]]
        proposal = deepcopy(self.plan)
        for line in proposal["lines"]:
            for key in ("x1", "x2"):
                line[key] += shift
        request = ctx.request(proposal)
        actual = updated(ctx.data, ctx.pair, self.plan)
        result = ctx.measure(actual, request, 6)
        self.assertAlmostEqual(result["editorTranslationMil"][0], -shift)
        self.assertAlmostEqual(result["skewAfterMm"], self.plan["skewAfterMm"])
        for line in actual["P"]["lines"][-2:]:
            line["xyMil"] = [(x+shift, y) for x, y in line["xyMil"]]
        with self.assertRaises(ValueError):
            ctx.measure(actual, request, 6)

    def test_extraneous_copper_cannot_hide_in_the_new_line_ids(self):
        old = {"B": {("LINE", k): {} for k in ("P", "N", "untouched")}}
        new = {"B": {("LINE", "untouched"): {}}}
        added = set()
        for i, _ in enumerate(self.plan["lines"]):
            key = str(i)
            new["B"]["LINE", key] = dict(locked=False)
            added.add(key)
        feedback._protected(old, new, self.request, added)
        for edit in ({("VIA", "V"): {}}, {("LINE", "untouched"): {"changed": True}},
                     {("LINE", "3"): {"locked": True}}):
            with self.assertRaisesRegex(ValueError, "protected"):
                feedback._protected(old, {"B": new["B"] | edit}, self.request, added)

    def test_prepared_disk_and_intent_are_bound_to_the_exact_plan(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            e = folder/"evidence"
            e.mkdir()
            expected = sha(encode(self.request))
            (e/"repair-verified.json").write_bytes(encode(dict(request=expected, baseline="A", original="prep", added=16)))
            intent = dict(request=expected, original="A", prepared="prep")
            prepared = dict(pcb="B", board="prep", plan=self.request["plan"])
            args = folder, self.request, expected, b"saved", self.ctx.source
            ids = [str(i) for i in range(16)]
            for i, plan in ((intent, prepared), (dict(intent, prepared="other"), prepared),
                            (intent, dict(prepared, board="other")), (intent, dict(prepared, plan={}))):
                (folder/"repair-intent.json").write_bytes(encode(i))
                (e/"request.json").write_bytes(encode(plan))
                with patch.object(feedback, "saved_write", return_value={"ids": ids}) as verify:
                    if i == intent and plan == prepared:
                        self.assertEqual(feedback._verified_lines(*args), set(ids))
                    else:
                        with self.assertRaisesRegex(ValueError, "unverified line save"):
                            feedback._verified_lines(*args)
                        verify.assert_not_called()

    def test_bind_recomputes_winner_even_if_selection_was_rehashed(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            spec = dict(net="P", mate=dict(net="N"), pcb="B", savedSha256="A", reopenedSha256="S")
            (d/"review.json").write_bytes(encode(spec))
            a, b = sha(encode(self.request)), sha(encode(spec))
            costs = {a+"/"+b: dict(skew=1), "other": dict(skew=2)}
            rank = optimize(costs, weights=dict(skew=1), limits={})
            selection = dict(source=self.ctx.source, selected=dict(pairSha256=a, reviewSha256=b), applied=False,
                             optimization=rank, productAcceptance=None, config=dict(route=dict(pair=self.ctx.pair),
                                                                                    weights=dict(skew=1), limits={}))

            def freeze():
                (d/"selection.json").write_bytes(encode(selection))
                raw = encode(dict(self.request, selectionSha256=sha(encode(selection))))
                (d/"request.json").write_bytes(raw)
                return sha(raw)

            expected = freeze()
            self.assertEqual(feedback._bound(d, expected)[2], spec)
            with patch.dict(rank["costs"][rank["winner"]], conversionRise=0), self.assertRaisesRegex(ValueError, "mixed"):
                feedback._bound(d, freeze())
            with patch.dict(selection, referenceAnchorsMil=[(0, 1)]), self.assertRaisesRegex(ValueError, "mixed"):
                feedback._bound(d, freeze())
            rank["costs"]["other"]["skew"] = .5
            with self.assertRaisesRegex(ValueError, "wrong selected"):
                feedback._bound(d, freeze())
            with self.assertRaisesRegex(ValueError, "unbound"):
                feedback._bound(d, expected)

    def test_rebind_moves_recomputed_reference_lengths_only(self):
        site = dict(diameterMil=18, drillMil=8, xMil=12, yMil=30)
        previous = dict(candidate=site, net="P", mate=dict(net="N"), trialMaxMm=1, referenceSections=["before"])
        rebound = dict(previous, referenceSections=["after"])
        for change in ({}, dict(candidate=dict(site, xMil=13)), dict(referenceSections=["before"])):
            with patch.object(feedback.via, "_reviews", return_value=[rebound | change]):
                if not change:
                    self.assertEqual(feedback._updated_review(b"", b"", previous, {"P": ["after"]}), rebound)
                else:
                    with self.assertRaisesRegex(ValueError, "changed return"):
                        feedback._updated_review(b"", b"", previous, {"P": ["after"]})

    def test_frozen_cutout_does_not_follow_the_sweep(self):
        data, _, _, names, ground, plane = example.fixture()
        def window(bounds):
            return feedback.peec.window(data, names, ground, plane, .8, envelope_mil=bounds)[1]
        a = window([-25, -40, 25, 40])
        data["a"]["lines"][0]["xyMil"] = ((-15., -19.), (-15., 0.))
        b = window([-25, -40, 25, 40])
        self.assertTrue(all(a[k].equals(b[k]) for k in a))
        for bad in ([-10, -40, 10, 40], [-25, 40, 25, -40], [-25, 0, 25, float("inf")]):
            with self.assertRaisesRegex(ValueError, "envelope"):
                window(bad)
