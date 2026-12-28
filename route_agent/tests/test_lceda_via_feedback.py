"""Shared return screening, electrical comparisons and independent readback."""
import json
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from shapely import Point, box

from route_agent.tests.test_lceda_pair import BUDGET
from route_agent.tests.test_lceda_return import fixture
from scripts import lceda_via_feedback as feedback

native = feedback.native


class ReturnFeedbackTests(unittest.TestCase):
    def review(self, select, *, old_x=55, omit_fill=False, spec=None):
        data, stack, order, pair, ground, planes = fixture()
        ref = data["GND"] = data.pop(ground)
        for via, sign in zip(ref["vias"], (-1, 1), strict=True):
            via["X"] = sign * old_x
        ref["lines"] = [dict(id="line", layer=1, xyMil=((-old_x, 0), (-76, 0)), lengthMm=1)]
        ref["pads"] = [dict(PrimitiveId="pad", Layer=1, Pad=["RECT", 6, 6], X=-76, Y=0,
                            SpecialPad=[], diskHole=None, pin="J.1")]
        path = [-90, -90, 90, -90, 90, 90, -90, 90]
        disk = {("POLY", "B"): dict(path=path, layerId=11, width=1)}
        outline = dict(PrimitiveId="B", Layer=11, LineWidth=1, Polygon=dict(polygon=path))
        state = dict(Polyline=[outline], Pad=ref["pads"], Poured=["P"], Pour=[dict(PrimitiveLock=False)])
        snapshot = dict(state=state, rules=dict(config={}), layers=[
            dict(id=k, layerStatus=1, locked=False) for k in order[::2]])
        proof = dict(ratlines=0, drcCategories={}, diskLines=5, sourceCounts=dict(VIA=4))
        extracted = data, stack, order, {"P": {}}, proof
        sizes = {f"via{kind}diameter{key}": value for kind in ("Inner", "Outer") for key, value in [("Min", .1), ("Max", 1)]}
        spacing = {k: ({native.ZONE: 1, "Board Outline": 1}, {native.ZONE: 1, "Board Outline": 1}) for k in order[::2]}
        obstacles = [(Point(0, 10), 1, "Track", "block")]
        if not omit_fill:
            obstacles.append((box(-80, -80, 80, 80), 2, "zone 15", "P"))
        with (patch.object(native.native.geometry, "extract", return_value=extracted),
              patch.object(native.native.geometry, "documents", return_value=("pcb", {"pcb": disk})),
              patch.object(native, "_rules", return_value=(spacing, 8, sizes)),
              patch.object(native.native, "planes", return_value=planes),
              patch.object(native, "_obstacles", return_value=obstacles)):
            args = b"saved", json.dumps(snapshot).encode()
            if spec:
                return feedback.rebind(*args, spec)
            return feedback._reviews(*args, pair, 19.5*native.MIL, (14, 8), select)

    def test_distinct_checked_sites_and_exact_rebind(self):
        first, last = self.review(lambda sites: [sites[0], sites[-1]])
        self.assertNotEqual(first["candidate"], last["candidate"])
        for spec in (first, last):
            self.assertEqual(spec["affectedPours"], ["P"])
            self.assertFalse(spec["applied"])
            for side in (spec["candidate"], spec["mate"]):
                self.assertLessEqual(side["distanceMm"], spec["trialMaxMm"])
            self.assertEqual(self.review(None, spec=dict(spec, savedSha256="old")), spec)
        with self.assertRaisesRegex(ValueError, "context"):
            self.review(None, spec=dict(first, signalVia="different"))

    def test_duplicate_obstructed_and_existing_returns_are_rejected(self):
        for select in (lambda sites: [sites[0]]*2, lambda sites: [(0, 10)], lambda sites: [(0, 50)]):
            with self.assertRaisesRegex(ValueError, "selection"):
                self.review(select)
        with self.assertRaisesRegex(ValueError, "shared return"):
            self.review(lambda sites: sites[:2], old_x=34)
        with self.assertRaisesRegex(ValueError, "missing plane"):
            self.review(lambda sites: sites[:2], omit_fill=True)

    def test_real_peec_solution_does_not_mutate_reference_net(self):
        data, stack, order, pair, ground, planes = fixture()
        data["GND"] = data.pop(ground)
        args = data, stack, order, pair, planes, 20, .8
        base = feedback._si(*args)
        via = dict(xMil=5., yMil=10., drillMil=8, diameterMil=14)
        added = feedback._si(*args, via)
        self.assertEqual(len(data["GND"]["vias"]), 2)
        self.assertEqual(len(added["returnVias"]), 3)
        self.assertEqual(len(added["sdd21Abs"]), 3)
        self.assertLess(max(base["scd21Abs"]), 1e-8)
        self.assertGreater(max(added["scd21Abs"]), 1e-5)
        with self.assertRaisesRegex(ValueError, "outside PEEC"):
            feedback._si(*args, dict(via, xMil=1000))
        with patch.object(feedback.peec, "PITCH_MM", [.48]*3), self.assertRaisesRegex(ValueError, "unresolved PEEC"):
            feedback._si(*args)

    def test_fixed_electrodes_and_rejected_partial_cutouts(self):
        center, window = feedback._window([0, 10, 80, 50])
        self.assertEqual(center, (40, 30))
        self.assertEqual(window.bounds, (-40, -20, 40, 20))
        for bounds in ([0, 0, 90, 0], [0, 0, 8, float("inf")]):
            with self.assertRaisesRegex(ValueError, "electrode window"):
                feedback._window(bounds)
        with self.assertRaisesRegex(ValueError, "electrodes"):
            feedback._sheet(window - Point(0, 20).buffer(1), window)
        with self.assertRaisesRegex(ValueError, "antipad outside"):
            feedback._pdn({"p": ("VCC", 22, 17, 60, window)}, window, feedback._solve,
                          cut=(Point(0, 16), {22: 4}))
        with self.assertRaisesRegex(ValueError, "missing power"):
            feedback._pdn({}, window, feedback._solve)

    @unittest.skipUnless(find_spec("triangle"), "benchmark mesher")
    def test_prediction_and_readback_use_identical_electrodes(self):
        window = box(-12, -8, 12, 8)
        def local(sheet):
            return {"p": ("VCC", 22, 17, 60, sheet)}
        base = feedback._pdn(local(window), window, feedback._solve)
        predicted = feedback._pdn(local(window), window, feedback._solve, baseline=base, cut=(Point(2, 1), {22: 3}))
        measured = feedback._pdn(local(window-Point(2, 1).buffer(3, quad_segs=64)), window, feedback._solve, baseline=base)
        self.assertEqual(measured[0]["deltaMicroOhm"], predicted[0]["deltaMicroOhm"])
        self.assertGreater(min(measured[0]["deltaMicroOhm"].values()), 0)
        with self.assertRaisesRegex(ValueError, "changed power"):
            feedback._pdn({"p": ("VDD", 22, 17, 60, window)}, window, feedback._solve, baseline=base)

    def test_incomplete_electrode_is_not_a_zero_cost(self):
        window = box(-12, -8, 12, 8)
        changed = {"a": ("VCC", 22, 17, 60, window - Point(0, -8).buffer(2))}
        baseline = [dict(net="VCC", layer=22, thicknessUm=17, pour="a")]
        row, = feedback._readback_power(changed, window, baseline)
        self.assertAlmostEqual(row["incompleteElectrodeMil"], 4)
        self.assertIsNone(row["deltaMicroOhm"])
        self.assertIsNone(row["solve"])
        with self.assertRaisesRegex(ValueError, "changed power"):
            feedback._readback_power(changed, window, [dict(baseline[0], net="VDD")])

    @unittest.skipUnless(find_spec("triangle"), "benchmark mesher")
    def test_larger_observed_clearance_eliminates_trial_and_resolves_survivor(self):
        window = box(-12, -8, 12, 8)
        local = {"a": ("VCC", 22, 17, 60, window)}
        base = feedback._pdn(local, window, feedback._solve)
        proposals = [dict(id=i, xMil=100, yMil=y, si={"scd21Abs": [.01]}) for i, y in enumerate([44., 50.])]
        scores = dict(candidates=proposals, baseline=dict(pdn=base))
        update = feedback._reprice(scores, local, (100, 50), window, {22: 3.})
        self.assertEqual(update["rejectedElectrodes"], [dict(id=0, electrodeMarginMil=-1.)])
        survivor, = update["candidates"]
        self.assertEqual(survivor["id"], 1)
        self.assertGreater(survivor["pdnWorstDeltaMicroOhm"], 0.)
        self.assertNotIn("pdn", proposals[1])
        with self.assertRaisesRegex(ValueError, "no return site"):
            feedback._reprice(scores, local, (100, 50), window, {22: 8.})

    @unittest.skipUnless(find_spec("triangle"), "benchmark mesher")
    def test_one_transition_pair_is_resolved_for_each_bend_and_hole(self):
        data, stack, _, pair, ground, _ = fixture()
        data["GND"] = data.pop(ground)
        order = [1, 361, 15, 362, 17, 364, 18, 365, 16, 363, 2]
        stack.update({k: dict(thickness=4. if k >= 361 else 1., permittivity=4.) for k in (17, 18, 364, 365)})
        shape = box(-80, -180, 80, 80)
        for name, x in zip(pair, (-11, 11), strict=True):
            net = data[name]
            net["vias"][0]["X"] = x
            net["pads"][0].update(X=x, Y=-140)
            net["pads"][1].update(X=x)
            shape -= Point(x, 0).buffer(10)
            net["lines"] = [
                dict(id=name, layer=1, widthMil=10, locked=False, xyMil=[(x, -140), (x, -20)]),
                dict(id=name+"1", layer=1, widthMil=10, xyMil=[(x, -20), (x, 0)]),
                dict(id=name+"2", layer=2, widthMil=10, xyMil=[(x, 0), (x, 20)])]
        options = dict(fanouts=[], obstacles=lambda i, r: [], spacing=3, line="a", mate_line="b",
                       start=-100, end=-60, gap=12, **BUDGET)
        sites = [dict(net="a", mate={"net": "b"}, referenceNet="GND", affectedPours=["V"],
                      candidate=dict(xMil=x, yMil=-72, diameterMil=14, drillMil=8, layers=[1, 2], unusedInnerLayers=[]))
                 for x in (32, -37)]
        args = dict(trunks=[["a"], ["b"]], options=options, offsets=[8, -8], sites=sites, clearance=3,
                    local={"V": ("VCC", 17, 25.4, 80, box(-55, -20, 55, 20))},
                    window_mil=[-55, -92, 55, -52], radii={17: 10}, wall_um=20, margin_mm=.8,
                    weights=dict(conversion=1, resistanceMicroOhm=1), limits=dict(distanceMm=2.4))
        result = feedback.plan_transition(data, stack, order, pair, {15: shape, 16: shape}, **args)
        self.assertFalse(result["applied"])
        self.assertEqual(list(result["rejectedGeometry"]), ["[32, -72, 8]"])
        costs = result["optimization"]["costs"]
        self.assertEqual(len(costs), 3)
        self.assertTrue(all(row["skewMm"] == 0 for row in costs.values()))
        # At a fixed hole, only a fresh PEEC solve can distinguish the two bends.
        left, right = (costs[k] for k in ("[-37, -72, -8]", "[-37, -72, 8]"))
        self.assertNotEqual(left["conversion"], right["conversion"])
        self.assertEqual(left["resistanceMicroOhm"], right["resistanceMicroOhm"])
        self.assertEqual(len(data["a"]["lines"]), 3)
        with self.assertRaisesRegex(ValueError, "trunk"):
            feedback.plan_transition(data, stack, order, pair, {15: shape, 16: shape},
                                     **dict(args, trunks=[["a2"], ["b"]]))

    def test_require_readback_of_shared_hole_with_getter_roundoff(self):
        point = dict(xMil=2, yMil=4, diameterMil=18, drillMil=8, distanceMm=.7)
        spec = dict(candidate=point, mate=dict(distanceMm=.72))
        actual = dict(status="reuse", nearestVia="V", candidate=dict(point, yMil=4.000000000001),
                      mate=dict(distanceMm=.72, nearestVia="V"))
        feedback._confirmed(actual, spec, "V")
        for update in (dict(candidate=dict(point, xMil=2.0001)), dict(status="suggestion"),
                       dict(mate=dict(actual["mate"], nearestVia="other"))):
            with self.assertRaisesRegex(ValueError, "unconfirmed"):
                feedback._confirmed(actual | update, spec, "V")
