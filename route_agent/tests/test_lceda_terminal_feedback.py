"""Bind the receiver-side plan to the source and exact saved segments."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import lceda_terminal_feedback as terminal
from scripts.lceda_native_transition import encode, sha


class TerminalFeedback(unittest.TestCase):
    def setUp(self):
        self.source = dict(board="A", pcb="B", snapshot="S")
        self.lines = [dict(net="N", layer=27, width=3.0999606, x1=i+.1234567, y1=1., x2=i+1.1234567, y2=1.)
                      for i in range(8)]
        self.proposal = terminal._proposal(self.source, dict(lines=self.lines, removeLines=["one", "two"]))
        self.digest = sha(encode(self.proposal))

    def test_rejected_transition_cannot_become_a_terminal_baseline(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            prior = folder/"verified.json"
            for replan, failures in ((True, []), (False, ["conversionRise"])):
                raw = encode(dict(replanRequired=replan, limitFailures=failures))
                prior.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, "resolve the transition"):
                    terminal.plan(folder, prior, sha(raw), None, folder/"out")
                self.assertFalse((folder/"out").exists())

    def test_canonical_winner_and_its_verified_parent_are_required(self):
        costs = {self.digest: dict(lostCouplingMm=.3, armRatio=.12, phaseSkewPs=.1, conversion=.001, skewMm=.000001)}
        rank = terminal.optimize(costs, weights=terminal.WEIGHTS, limits=terminal.BOUNDS)
        selection = dict(source=self.source, verified="parent", archive=terminal.channel.device.ARCHIVE,
                         optimization=rank, grid=terminal.GRID, pitch=terminal.PITCH, frequenciesHz=terminal.FREQ.tolist(),
                         productAcceptance=None, applied=False)
        with TemporaryDirectory() as temp:
            root = Path(temp)

            def freeze(**changes):
                raw = encode(selection | changes)
                request = encode(dict(self.proposal, selectionSha256=sha(raw)))
                (root/"request.json").write_bytes(request)
                (root/"selection.json").write_bytes(raw)
                return root, sha(request), self.source, "parent"

            args = freeze()
            self.assertEqual(terminal._bound(*args)[1], json.loads(encode(selection)))
            (root/"selection.json").write_bytes(encode(selection)+b" ")
            with self.assertRaises(ValueError):
                terminal._bound(*args)
            for edit in (dict(verified="alien"), dict(source={}), dict(archive="wrong"), dict(applied=True),
                         dict(productAcceptance=True), dict(optimization=rank | {"winner": "other"}),
                         dict(optimization=rank | {"weights": {}}), dict(frequenciesHz=[3e9])):
                with self.subTest(edit=edit), self.assertRaises(ValueError):
                    terminal._bound(*freeze(**edit))

    def test_match_unordered_added_ids_only_at_a_common_precision(self):
        def disk(lines):
            return {("LINE", i): dict(layerId=r["layer"], netName=r["net"], width=r["width"],
                                      startX=r["x1"], startY=r["y1"], endX=r["x2"], endY=r["y2"])
                    for i, r in enumerate(reversed(lines))}

        projected = [{k: round(v, 4) if type(v) is float else v for k, v in r.items()} for r in self.lines]
        self.assertEqual(terminal._written(disk(self.lines), range(8), self.lines), (self.lines, False))
        self.assertEqual(terminal._written(disk(projected), range(8), self.lines), (projected, True))
        for issue in (self.lines[0], projected[1], dict(projected[0], width=3.1001), dict(projected[0], net="P"),
                      dict(projected[0], layer=26)):
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                terminal._written(disk([issue, *projected[1:]]), range(8), self.lines)
        with self.assertRaises(ValueError):
            terminal._written(disk(projected), range(7), self.lines)

    def test_screening_retains_extremes_and_runs_both_clipping_conventions(self):
        def shape(loss, risk, margin):
            return dict(coupledBeforeMm=3, coupledAfterMm=3-loss, opposedOverlapMil=risk, minArmGapMil=1,
                        referenceMarginMil=margin, obstacleMarginMil=margin+1, skewAfterMm=1e-6)

        candidates = dict(a=shape(.2, .2, 3), b=shape(.4, .08, 2), c=shape(.8, .2, 5), d=shape(.9, .3, 1))
        keys, _ = terminal._shortlist(candidates)
        self.assertEqual(keys, ["a", "b", "c"])
        cases = dict(full=dict(channel=dict(phasePMinusNPs=[-.1, .02], scd21Abs=[.002])),
                     cut=dict(channel=dict(phasePMinusNPs=[.04, .02], scd21Abs=[.003])))
        scores = terminal._costs(candidates["a"], cases)
        self.assertEqual((scores["phaseSkewPs"], scores["conversion"]), (.1, .003))
