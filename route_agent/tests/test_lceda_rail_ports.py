"""Independent checks on the full-island feed and one-ball test loads."""
import shutil
import tempfile
import unittest
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts import lceda_rail_ports as rail


class RailPorts(unittest.TestCase):
    def test_shunt_output_and_exact_module_variant(self):
        pins = [dict(number=k, pinFunction=f"VOUT3_{i}_{k}", net="LTM2_VOUT3")
                for i, k in enumerate(("F1", "G1", "G2"), 1)]
        upstream = dict(pads=pins, properties={"PART_NUMBER": "LTM4644IY#PBF"})
        resistor = dict(properties={"PART_NUMBER": "KRL2012E-M-R010-F-T5"}, nominalSI=.01, excluded=None,
                        pads=[dict(id="a", number="1", layer=1, net="LTM2_VOUT3"),
                              dict(id="b", number="2", layer=1, net=rail.RAIL)])
        parts = dict(U2=upstream, R239=resistor)
        self.assertEqual(rail.feed(parts), "b")
        for item, change in [(pins[1], dict(net="other")), (resistor["pads"][1], dict(net="DAC_VCC_1.8V")),
                             (upstream["properties"], {"PART_NUMBER": "LTM4644IY-1#PBF"}),
                             (resistor, dict(nominalSI=.1)), (resistor, dict(excluded="unknown"))]:
            with patch.dict(item, change), self.assertRaisesRegex(ValueError, "R239"):
                rail.feed(parts)

    def test_independent_fanouts_to_shared_source(self):
        edges = [(1, 2, .1, "line", "p"), (1, 3, .1, "line", "q"), (2, 0, .1, "via", "a"),
                 (3, 0, .2, "via", "b"), (4, 0, .1, "via", "c")]
        arms, sinks = rail.paths(edges, 1, [4])
        # A star with one ohm leads, referenced to electrode a.
        result, fraction = rail.energy(np.eye(2)+1., "abc", arms, sinks)
        self.assertAlmostEqual(result[0], 1.1+1.2*1.3/2.5)
        self.assertAlmostEqual(fraction[0], 1.3/2.5)
        for bad in (edges[:-1], edges+edges[:1], edges[:-1]+[(4, 0, .1, "via", "a")]):
            with self.assertRaises(ValueError):
                rail.paths(bad, 1, [4])
        with self.assertRaisesRegex(ValueError, "coincident"):
            rail.paths(edges, 1, [1])

    def test_remote_short_is_a_new_degree_of_freedom(self):
        # b, c, d, e form a chain to a. Shorting c to d changes the
        # voltage drop to e, with a and b still sharing the feed.
        z = np.minimum.outer(np.arange(1, 5), np.arange(1, 5))
        args = z, "abcde", [("a", .25), ("b", .25)], [("e", .25)]
        r, f = rail.energy(*args)
        closed, fc = rail.energy(*args, short=("c", "d"))
        self.assertAlmostEqual(r[0]-closed[0], 1.)
        self.assertAlmostEqual(fc[0], f[0])
        for bad in (("b", "c"), ("d", "d"), ("d", "z")):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                rail.energy(*args, short=bad)
        with self.assertRaisesRegex(ValueError, "impedance"):
            rail.energy(np.tril(z), *args[1:])

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_floating_star_reduction_with_independent_voltage_drive(self):
        # A six-arm 1 ohm star reduces to a complete graph of 6 ohm resistors.
        names = "abcdef"
        edges = [(1, 2, .1, "line", "p"), (1, 3, .1, "line", "q"), (2, 0, .1, "via", "a"),
                 (3, 0, .1, "via", "b"), (4, 0, .1, "via", "c")]
        plane = SimpleNamespace(edges=[(i, 0, .1, "via", k) for i, k in enumerate(names, 1)], root=0,
                                subset=lambda *_: (edges, {"source": 1, "sink": 4}, 5))
        sheet = [(a, b, 6.) for a, b in combinations(names, 2)]
        data = dict(viaOrder=list(names), fine=dict(lowerImpedanceOhm=np.eye(5)+1., upperImpedanceOhm=np.eye(5)+1.))
        with tempfile.TemporaryDirectory() as folder:
            args = plane, "source", [dict(ids=["sink"], pins=["U9.A1"])], sheet, data, list("def")
            result = rail.dc(*args, Path(folder)/"check")
            self.assertAlmostEqual(result["ports"][0]["ohm"], 1.7)
            self.assertLess(result["maxRelative"], 1e-9)
            with patch.dict(data["fine"], upperImpedanceOhm=np.eye(5)*.5), self.assertRaisesRegex(ValueError, "bounds"):
                rail.dc(*args, Path(folder)/"bad")
