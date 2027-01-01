"""Closed-form controls for HDI path reduction, thermal feedback and pinned replay."""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from route_agent.integrations.lceda import joint, loop_model, multi, reviewed
from route_agent.tests.test_lceda_adaptive import geometry
from scripts import lceda_hdi_feedback as hdi


def part(length):
    return dict(resistanceOhm=.001*length, inductanceH=.3e-9*length,
                capacitanceF=.2e-12*length, lengthMm=length, areaMm2=.01724)


class Model(unittest.TestCase):
    def test_inline_contact_preserves_path_and_rejects_misses_or_hidden_stubs(self):
        pins = [("L", "1"), ("S", "1"), ("C", "1")]
        pads = [dict(net="P", layer=1, reference=k, number="1", shape="RECT",
                     x=x*.0254, y=y*.0254, width=.4, height=.4)
                for k, x, y in [("L", 0, 0), ("S", 100, 0), ("C", 40, -10)]]
        geom = dict(pads=pads)
        line = dict(layer=1, x1=0, y1=0, x2=100, y2=0, net="P", width=10)
        plan = dict(lines=[line])

        def paths():
            return loop_model.paths(plan, geom, "P", pins, lambda row, length: part(length),
                                    plating_mm=.02, max_distance_mm=1)

        with patch.object(loop_model.via_loop, "extract", return_value=[]):
            main, tap, stub = paths()
            self.assertEqual((tap, stub), (1, []))
            self.assertAlmostEqual(sum(s["lengthMm"] for s in main), 2.54)
            self.assertAlmostEqual(main[0]["lengthMm"], 1.016)
            self.assertAlmostEqual(main[0]["tapOffsetMm"], .254)
            pads[2]["y"] = -.4
            with self.assertRaisesRegex(ValueError, "contact"):
                paths()
            pads[2]["y"] = -.254
            plan["lines"].append(dict(line, y1=20, y2=20))
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                paths()
            plan["lines"][-1] = dict(line, x1=100, x2=110)
            with self.assertRaisesRegex(ValueError, "branch"):
                paths()
            plan["lines"].append(dict(plan["lines"][-1]))
            with self.assertRaisesRegex(ValueError, "tree"):
                paths()

    def test_copper_coordinate_preserves_series_resistance_and_conservation(self):
        # Half the cross section for half the length gives identical heating.
        hot, heat = hdi.heated([part(2), dict(part(1), areaMm2=.00862, resistanceOhm=.002)], .8, 1.724e-8)
        control, expected = hdi.heated([part(4)], .8, 1.724e-8)
        self.assertAlmostEqual(heat["peakC"], expected["peakC"])
        self.assertAlmostEqual(sum(r["resistanceOhm"] for r in hot), control[0]["resistanceOhm"])
        self.assertAlmostEqual(heat["lossW"], sum(r["resistanceOhm"] for r in hot)*.8**2)
        self.assertGreater(hot[0]["resistanceOhm"], .002)
        with self.assertRaisesRegex(ValueError, "stable"):
            hdi.heated([part(4)], 1e4, 1.724e-8)

    def test_fold_crossing_and_second_bypass_contact(self):
        row = dict(width=10)
        a, b = (1, 0, 0), (1, 1000000, 0)
        vertical = ((1, 500000, -400000), (1, 500000, 400000), row)
        with self.assertRaisesRegex(ValueError, "bridge"):
            loop_model._check_contacts([(a, b, row), vertical])
        pad = dict(width=1., height=1., shape="RECT")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            loop_model._tap(pad, a, [(a, b, row), vertical])

    def test_extra_electrical_target_cannot_be_ignored(self):
        g = geometry()
        g["electricalIntent"]["nets"]["extra"] = g["electricalIntent"]["nets"]["C"]
        with self.assertRaisesRegex(ValueError, "exactly"):
            hdi.solve({}, g, {}, {}, None, signal=("C", ()), rail=("V", ()))

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_via_and_biased_stub_against_independent_spice(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sig, supply = [part(2), part(.15), part(3)], [part(4), part(.2)]
        device = dict(tapIndex=1, stub=[part(2)], esrOhm=.02, eslH=.7e-9, capacitanceF=.22e-6, bandHz=[1e4, 3e7])
        trial = hdi.spice.solve(root/"ac", sig, supply, device, **hdi.SOURCE)
        hz = trial["hz"]
        a, b = loop_model.channel(sig, hz, 50)
        np.testing.assert_allclose(a, trial["s11"], atol=1e-7)
        np.testing.assert_allclose(b, trial["s21"], atol=1e-7)
        band = hz <= 3e7
        z = loop_model.impedance(supply, device, hz[band], **hdi.SOURCE)
        np.testing.assert_allclose(z, trial["z"][band], rtol=1e-7)
        with self.assertRaisesRegex(ValueError, "band"):
            loop_model.impedance(supply, device, hz, **hdi.SOURCE)


class Replay(unittest.TestCase):
    def setUp(self):
        self.g = geometry()
        self.p = dict(unit="mil", vias=[], lines=[
            dict(net=k, width=10, x1=10, x2=80, y1=y, y2=y, layer=1) for k, y in zip("CV", [30, 70])])
        receipt = dict(status="verified", sourceDigest="b"*64, independentReopen=True,
                       fullBoardConnected=True, reopened=dict(drc={}))

        def evaluate(plans, g):
            return {"0": dict(inputDigest=joint.input_digest(self.p, g), modelDigest="a"*64,
                              si=[.7, .7], pdn=[.6, .6], thermal=[.4, .4],
                              utilization=dict(si=.7, pdn=.6, thermal=.4))}

        evaluate.iterative = evaluate.require_limits = True
        evaluate.priority_net = "V"
        decision = joint.choose({"0": self.p}, self.g, evaluate=evaluate)
        decision["iterations"] = [dict(candidate="0", priorityNet="V", routeProfiles={},
                                       winner="0", frontier=["0"], costs=decision["costs"])]
        self.report = dict(receipt=receipt, decision=decision)
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        mapping = self.temp/"mapping.json"
        mapping.write_text(json.dumps(dict(sourceDigest=receipt["sourceDigest"])))
        self.prepared = dict(mapping=mapping, baseline=None)

    def replay(self):
        path = self.temp/"pinned.json"
        path.write_text(json.dumps(self.report))
        env = dict(PCBROUTEAGENT_REVIEWED_FEEDBACK=str(path),
                   PCBROUTEAGENT_REVIEWED_SHA256=hashlib.sha256(path.read_bytes()).hexdigest())
        with patch.dict(os.environ, env):
            return reviewed.configured(self.prepared, None)

    def select(self, cb):
        def candidates():
            yield "one"
        world = SimpleNamespace(extract_delta=lambda *args: dict(plan=self.p))
        with patch.dict(sys.modules, {"route_agent.integrations.lceda.world_api": world}), redirect_stdout(io.StringIO()):
            return multi._select(candidates(), self.prepared, self.g, cb)

    def test_pinned_replay_requires_complete_matching_history(self):
        self.assertEqual(self.select(self.replay()), "one")
        self.report["decision"]["iterations"][0]["winner"] = None
        with self.assertRaisesRegex(multi.RouteRejected, "decision"):
            self.select(self.replay())

    def test_reject_changed_inputs_invalid_pins_and_hold(self):
        cb = self.replay()
        self.p["lines"][0]["width"] = 12
        with self.assertRaisesRegex(ValueError, "copper"):
            self.select(cb)
        with patch.dict(os.environ, dict(PCBROUTEAGENT_REVIEWED_FEEDBACK=str(self.temp/"pinned.json"),
                                        PCBROUTEAGENT_REVIEWED_SHA256="a"*64)):
            with self.assertRaisesRegex(ValueError, "digest"):
                reviewed.configured(self.prepared, None)
            with self.assertRaisesRegex(ValueError, "single"):
                reviewed.configured(self.prepared, cb)
        self.report["decision"]["winner"] = None
        with self.assertRaisesRegex(ValueError, "infeasible"):
            self.replay()
