"""PS-GTR supply island contacts and the measured capacitor's resonance."""
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts import lceda_gtr_supply as gtr
from scripts import lceda_transition_supply as supply


class Contacts(unittest.TestCase):
    def setUp(self):
        rail = self.rail = gtr.pinout.AVCC
        self.regulator = dict(rail=rail, outputBead="FB9", u9Pins=["U9.AD34"])
        self.parts = {"U9": dict(pads=[dict(id="a", net=rail)]), "FB9": dict(pads=[dict(id="b", net=rail)])}
        self.planes = {k: SimpleNamespace(contacts={}) for k in ("GND", rail)}
        self.planes[rail].contacts.update(a=0, b=1)
        for ref in gtr.RAILS[rail]:
            bulk = ref == "C258"
            name = "CC0603" if bulk else "CC0201"
            rows = []
            for num, net in (("2", "GND"), ("1", rail)):
                uid = ref+num
                self.planes[net].contacts[uid] = len(self.planes[net].contacts)
                rows.append(dict(net=net, number=num, id=uid))
            props = {"PART_NUMBER": gtr.BULK if bulk else gtr.cap.PART,
                     "MFG.#1": "Murata" if bulk else "Yageo", "Value": name}
            self.parts[ref] = dict(pads=rows, properties=props, excluded=None, nominalSI=47e-6 if bulk else 1e-6,
                                   footprint="my-footprints:"+name)
        self.ports = self.enterContext(patch.object(supply, "ports", return_value=([dict(pins=["U9.AD34", "U9.AD35"])], [])))

    def check(self):
        return gtr.contacts(self.parts, self.planes, self.regulator)

    def test_verify_all_land_contacts_and_specific_parts(self):
        _, branches = self.check()
        self.assertEqual(branches["C312"]["ids"], ["C3121", "C3122"])
        self.assertEqual(branches["C258"]["nominalF"], 47e-6)
        for edit in (dict(nominalSI=100e-6), dict(properties={"PART_NUMBER": gtr.BULK}),
                     dict(footprint="different"), dict(excluded="missing")):
            with self.subTest(change=edit), patch.dict(self.parts["C312"], edit), self.assertRaises(ValueError):
                self.check()
        with patch.dict(self.planes["GND"].contacts, {}, clear=True), self.assertRaisesRegex(ValueError, "C312"):
            self.check()
        with patch.dict(self.planes[self.rail].contacts, extra=1), self.assertRaisesRegex(ValueError, "island"):
            self.check()
        self.ports.return_value = [], ["U9.AD34"]
        with self.assertRaisesRegex(ValueError, "port"):
            self.check()


class Branches(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_zero_bias_fit_checked_as_actual_discrete_elements(self):
        components = dict(series=dict(R=.02, C=30e-6, L=.3e-9),
                          parallel=[dict(R=.01, L=1e-9), dict(R=.015, C=8e-6, L=2e-9)])
        z = gtr.bulk._impedance(gtr.GRID, components)
        model = {"parameters": components}
        with tempfile.TemporaryDirectory() as tmp:
            result = gtr.check_ladder(model, z, Path(tmp)/"exact")
            self.assertEqual(result["ngspicePoints"], len(gtr.GRID))
            self.assertLess(result["maxNgspiceRelative"], 1e-8)
            with self.assertRaisesRegex(ValueError, "ladder mismatch"):
                gtr.check_ladder(model, z*1.01, Path(tmp)/"other")
            with patch.dict(components["series"], C=-1), self.assertRaisesRegex(ValueError, "ladder elements"):
                gtr.check_ladder(model, z, Path(tmp)/"negative")

    def test_sheet_keeps_the_unused_electrode_and_both_barrels(self):
        plane = SimpleNamespace(root="r", edges=[(i, "r", .1, "via", i) for i in "abc"])
        via = [(1, 0, .1, "via", "a"), (2, 0, .1, "via", "c"), (3, 0, .1, "via", "a")]
        sheet = [("a", "b", 1.), ("a", "c", 1.), ("b", "c", 1.)]

        def stamp(matrix, nodes=None):
            return supply.spread(plane, 0, via, nodes or {"p": 1}, 4, matrix)

        edges, size = stamp(sheet)
        self.assertEqual(size, 6)
        self.assertEqual([e[1] for e in edges[:3]], [0, 5, 0])
        z = supply.pdn.impedance([*edges, (6, 1, 1., "C", "cap")], [(6, 2), (6, 3)], size+1, frequencies=[100.])
        np.testing.assert_allclose(z[:, 0], np.array([.2+2/3, .2])+1/(200j*np.pi))
        for bad in (sheet[:-1], sheet+sheet[:1], [*sheet[1:], ("d", "c", 1.)],
                    [*sheet[1:], ("b", "a", np.nan)], [*sheet[1:], ("a", "a", 1.)]):
            with self.assertRaises(ValueError):
                stamp(bad)
        with self.assertRaises(ValueError):
            stamp(sheet, {"p": 0})

    def test_spreading_delta_keeps_physical_port_order(self):
        case = dict(realOhm=[[.1, .2], [.2, .3]], imagOhm=[[.3, .2], [.2, .1]], rows=[1, 0, 1])
        self.assertEqual(gtr.port_values(case)[:, 0].tolist(), [.2+.2j, .1+.3j, .2+.2j])

    def test_capacitive_resistive_and_inductive_frequencies(self):
        f = np.array([1e4, 1e6, 8e7])
        z = np.array([[.05-15j, .04+0j, .03+.2j]])
        args = [(1, 2, .02)], [(2, 0)], [(1, 0)]
        result = supply.driving_point(*args, 3, z, frequencies=f)
        np.testing.assert_allclose(result, z+.02, rtol=1e-11)
        for grid in (f[::-1], f[:1], -f, f[::-1].astype(np.uint32), f+1j, np.array([True])):
            with self.assertRaises(ValueError):
                supply.driving_point(*args, 3, z, frequencies=grid)
        if shutil.which("ngspice"):
            with tempfile.TemporaryDirectory() as temp:
                check = supply.spice(*args, z, Path(temp)/"deck", frequencies=f)
            np.testing.assert_allclose(result, check, rtol=1e-8)
