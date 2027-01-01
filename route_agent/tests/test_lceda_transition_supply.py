"""RF24 bypass identity, U9 supply contacts and complex driving-point checks."""

import json
import shutil
import tempfile
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts import lceda_transition_supply as supply

RAIL = "VCC_3.3V"
MPN = "CC0402MRX5R6BB104"


def fixture():
    props = {"Value": "CC0402", "MFG.#1": "Yageo", "PART_NUMBER": MPN,
             "PART DESC": "CAP Ceramic 0.1uF 10V ±20% X5R Type 0402"}
    cap = dict(properties=props, nominalSI=1e-7, footprint="my-footprints:CC0402", excluded=None,
               pads=[dict(id="c1", net="GND", number="1"), dict(id="c2", net=RAIL, number="2")])
    chip = dict(properties=dict(Value="XCZU47"), footprint="my-footprints:FFVG1517", pads=[
        dict(id="a", number="A", net=RAIL, xyMil=[1, 0], pinFunction="VCCO_84_A_A"),
        dict(id="b", number="B", net="GND", xyMil=[1, 1], pinFunction="VSENSEM6_B"),
        dict(id="c", number="C", net="GND", xyMil=[3, 0], pinFunction="GND_C_C"),
        dict(id="d", number="D", net=RAIL, xyMil=[4, 0], pinFunction="VSENSEP7_D"),
        dict(id="e", number="E", net="GND", xyMil=[1, 0], pinFunction="GND_E_E"),
    ])
    planes = {RAIL: SimpleNamespace(contacts=dict.fromkeys(["a", "d", "c2"], 1)),
              "GND": SimpleNamespace(contacts=dict.fromkeys(["b", "c", "c1"], 0))}
    return cap, chip, planes


class Binding(unittest.TestCase):
    def test_reversed_pins_and_only_ground_functions(self):
        cap, chip, planes = fixture()
        caps, bulk, omitted = supply.capacitors({"C1": cap}, RAIL, planes)
        self.assertEqual(caps["C1"]["pins"], ["C1.2", "C1.1"])
        self.assertEqual(caps["C1"]["ids"], ["c2", "c1"])
        self.assertFalse(bulk or omitted)
        rows, excluded = supply.ports(chip, RAIL, planes)
        self.assertEqual(rows[0]["pins"], ["U9.A", "U9.C"])
        self.assertEqual(rows[0]["group"], "supply")
        self.assertEqual(excluded, ["U9.D"])
        del planes["GND"].contacts["c"]
        with self.assertRaisesRegex(ValueError, "ground"):
            supply.ports(chip, RAIL, planes)

    def test_exclude_missing_contacts_and_reject_mismatched_verified_parts(self):
        cap, _, planes = fixture()
        for row, change in ((cap, dict(nominalSI=1e-6)), (cap, dict(footprint="CC0603")),
                            (cap["properties"], {"MFG.#1": "other"}), (cap["properties"], {"PART DESC": "X7R"})):
            with self.subTest(change=change), patch.dict(row, change), self.assertRaisesRegex(ValueError, "conflicting"):
                supply.capacitors({"C1": cap}, RAIL, planes)
        mismatch = dict(cap, properties=cap["properties"] | {"PART_NUMBER": "CC0603KRX7R7BB105"})
        other = dict(cap, properties=cap["properties"] | {"PART_NUMBER": "unreviewed"})
        caps, _, excluded = supply.capacitors({"C1": cap, "C2": mismatch, "C3": other}, RAIL, planes)
        self.assertEqual(list(caps), ["C1"])
        self.assertIn("CC0603KPX7R6BB105.S2P", excluded["C2"]["reason"])
        self.assertEqual(excluded["C3"]["reason"], "no reviewed S1P")
        del planes["GND"].contacts["c1"]
        with self.assertRaisesRegex(ValueError, "no verified bypasses"):
            supply.capacitors({"C1": cap}, RAIL, planes)

    def test_only_exact_murata_bulk_enters_the_separate_nameplate_trial(self):
        cap, _, planes = fixture()
        props = {"Value": "CC0805", "MFG.#1": "Murata", "PART_NUMBER": supply.BULK,
                 "PART DESC": "CAP Ceramic 100uF 4V ±20% X6S Type 0805"}
        bulk = dict(cap, properties=props, nominalSI=100e-6, footprint="my-footprints:CC0805")
        parts = {"C1": cap, "C2": bulk}
        accepted, extra, excluded = supply.capacitors(parts, RAIL, planes)
        self.assertEqual(list(accepted), ["C1"])
        self.assertEqual(list(extra), ["C2"])
        self.assertIn("trial only", excluded["C2"]["reason"])
        bulk["nominalSI"] = 10e-6
        with self.assertRaisesRegex(ValueError, "conflicting"):
            supply.capacitors(parts, RAIL, planes)

    def test_c79_chart_is_separate_from_the_wrong_mpn_archive(self):
        cap, _, planes = fixture()
        props = {"Value": "CC0603", "MFG.#1": "Yageo", "PART_NUMBER": supply.PLOT_PART,
                 "PART DESC": "CAP Ceramic 1uF 16V ±10% X7R Type 0603"}
        chart = dict(cap, properties=props, nominalSI=1e-6, footprint="my-footprints:CC0603")
        parts = {"C1": cap, "C79": chart}
        accepted, _, omitted = supply.capacitors(parts, RAIL, planes)
        self.assertEqual(list(accepted), ["C1"])
        self.assertIn("CC0603KPX7R6BB105.S2P", omitted["C79"]["reason"])
        extended, _, excluded = supply.capacitors(parts, RAIL, planes, include_plot=True)
        self.assertFalse(excluded)
        self.assertEqual(extended["C79"]["partNumber"], supply.PLOT_PART)
        with self.assertRaisesRegex(ValueError, "wrong C79-C84"):
            supply.capacitors({"C77": chart}, RAIL, planes, include_plot=True)
        chart["nominalSI"] = 1e-7
        with self.assertRaisesRegex(ValueError, "conflicting"):
            supply.capacitors(parts, RAIL, planes, include_plot=True)

    def test_file_name_does_not_authenticate_a_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/(MPN+".zip")
            path.write_bytes(b"foreign data")
            with self.assertRaisesRegex(ValueError, "unverified YAGEO"):
                supply.vendor(path, MPN)

    @unittest.skipUnless(find_spec("skrf"), "benchmark scikit-rf unavailable")
    def test_mismatched_member_and_nonpassive_s1p(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/(MPN+".zip")
            for name, reflection, reason in (("other.S2P", 0, "different MPN"),
                                             (MPN+".S1P", 1.01, "invalid S1P")):
                lines = [f"{f} {reflection} 0" for f in np.linspace(20, 120e6, 401)]
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr(name, "!\n!\n!\n!\n# Hz S RI R 50\n"+"\n".join(lines))
                with patch.dict(supply.MODELS, {MPN: (supply.digest(path), 1e-7, "")}), self.assertRaisesRegex(ValueError, reason):
                    supply.vendor(path, MPN)

    def test_repour_only_binds_parent_snapshot_and_all_protected_records(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        evidence = root/"evidence"
        evidence.mkdir()
        parents = [str(i) for i in range(89)]

        def board(fill, trace="kept", width=1):
            rows = [("DOCHEAD", "doc", dict(docType="PCB", uuid="board")), ("LINE", "line", dict(net=trace))]
            for key in parents:
                rows += [("POUR", key, {}), ("POURED", json.dumps(["POURED", key]),
                                             dict(pourFill=[dict(id=fill, strokeWidth=width)]))]
            return "\n".join(json.dumps(dict(type=k, id=i))+"||"+json.dumps(body)+"|" for k, i, body in rows).encode()

        old, snapshot = board("before"), b"prior"
        sha = supply.native.sha
        request = dict(board=sha(old), snapshot=sha(snapshot), pcb="board")
        (evidence/"request.json").write_text(json.dumps(request))
        receipt = evidence/"repour.json"
        receipt.write_text(json.dumps(dict(original=sha(old), rebuilt=89, changedPours=89, copper=dict(pours=89))))
        saved = root/"project/pcb/B.epcb2"
        saved.parent.mkdir(parents=True)
        saved.write_bytes(board("after"))
        (evidence/"reopened.json").write_bytes(b"current")

        def replay(prior=snapshot):
            return supply.native.repour_only(root, old, prior, "board", sha(snapshot), supply.digest(receipt), sha(b"current"))

        with patch.object(supply.native, "saved_write", return_value=dict(parents=parents)) as save:
            self.assertEqual(replay()[2], dict(request, board=supply.digest(saved), snapshot=sha(b"current")))
            self.assertTrue(save.call_args.kwargs["fill_only"])
            (evidence/"request.json").write_text(json.dumps(dict(request, snapshot=sha(b"other"))))
            with self.assertRaisesRegex(ValueError, "unbound repour"):
                replay(b"other")
            (evidence/"request.json").write_text(json.dumps(request))
            saved.write_bytes(board("after", width=.99))
            with self.assertRaisesRegex(ValueError, "copper geometry"):
                replay()
            for invalid in (old, board("after", "changed")):
                saved.write_bytes(invalid)
                with self.assertRaisesRegex(ValueError, "unexpected repour"):
                    replay()
            saved.write_bytes(board("after"))
            save.return_value = dict(parents=parents[:-1]+[parents[0]])
            with self.assertRaisesRegex(ValueError, "incomplete"):
                replay()
            (evidence/"reopened.json").write_bytes(snapshot)
            with self.assertRaisesRegex(ValueError, "unbound repour"):
                replay()

    def test_verify_final_copy_and_reject_changed_board_or_reused_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root/"evidence"
            evidence.mkdir()
            saved = root/"project/pcb/B.epcb2"
            saved.parent.mkdir(parents=True)
            saved.write_bytes(b"final")
            snap = evidence/"reopened.json"
            snap.write_bytes(b"independent copy")
            info = dict(board=supply.digest(saved), snapshot=supply.digest(snap), pcb=supply.RF24["pcb"])
            check = root/"verified.json"
            lines = dict(info, board="lines", snapshot="reopened")
            pins = [[dict(pin=p) for p in row] for row in supply.device.PINS]
            stages = dict(original=dict(source=supply.RF24), lines=dict(source=lines), repoured=dict(source=info, ports=pins))
            check.write_text(json.dumps(dict(stages=stages, binding=dict(lines, viaId="v", rebuilt=89))))
            expected = supply.digest(check)
            (evidence/"disk.json").write_text(json.dumps(dict(explicit=True, sha256=info["board"])))
            (evidence/"save.json").write_text("true")
            (evidence/"save-returned.json").write_text("true")
            sessions = []
            for stage in ("save", "reopened"):
                record = dict(binding=dict(project="p", pcb=info["pcb"]), session=stage, renderer=stage)
                (evidence/(stage+"-intent.json")).write_text(json.dumps(record))
                sessions.append(record)
            for stage in ("base", "write", "after"):
                (evidence/(stage+"-intent.json")).write_text(json.dumps(sessions[0]))
            clean = dict(drc=0, ratlines=0)
            for stage in ("reopened", "after", "write"):
                (evidence/(stage+"-diagnostics.json")).write_text(json.dumps(clean))
            common = dict(sessions=sessions, layers=20, saved=info["board"], reopened=clean)
            (evidence/"repour.json").write_text(json.dumps(dict(common, clean=True, returnVia=dict(id="v"))))
            for stage in ("write", "write-returned"):
                (evidence/(stage+".json")).write_text(json.dumps(dict(viaId="v")))
            self.assertEqual(supply.stage(root, check, expected)[2], info)
            # A second, line-only copy must preserve the exact repoured
            # parent and bind its own independent save and new IDs.
            terminal = root/"channel.json"
            parent = dict(info, board="repoured", snapshot="prior")
            prior = root/"parent.json"
            with patch.dict(stages["repoured"], source=parent):
                prior.write_text(json.dumps(dict(stages=stages, binding=dict(lines, viaId="v", rebuilt=89))))
            ids = [str(i) for i in range(8)]
            report = dict(verified=supply.digest(prior), parent=parent, inputs=info, request="frozen", lineIds=ids)
            receipt = dict(common, request="frozen", baseline="repoured", explicitSave=True, added=8, after=clean)
            for stage in ("write", "write-returned"):
                (evidence/(stage+".json")).write_text(json.dumps(dict(ids=ids)))
            (evidence/"repair-verified.json").write_text(json.dumps(receipt))

            def read_terminal(**edit):
                terminal.write_text(json.dumps(report | edit))
                return supply.stage(root, prior, supply.digest(prior), terminal=terminal,
                                    terminal_sha256=supply.digest(terminal))[2]

            self.assertEqual(read_terminal(), info)
            repoured = dict(info, board="new", snapshot="new-snapshot")
            binding = dict(original=info, receiptSha256="f"*64)
            with self.assertRaisesRegex(ValueError, "repour scope"):
                read_terminal(repour=binding, inputs=repoured)
            with patch.object(supply.native, "repour_only", return_value=(b"new", b"snapshot", repoured)) as check_fill:
                options = dict(terminal=terminal, terminal_sha256=supply.digest(terminal), repour=root/"copy")
                self.assertEqual(supply.stage(root, prior, supply.digest(prior), **options)[2], repoured)
                check_fill.assert_called_once_with(root/"copy", saved.read_bytes(), snap.read_bytes(), info["pcb"],
                                                   info["snapshot"], binding["receiptSha256"], repoured["snapshot"])
                check_fill.return_value = (b"old", b"snapshot", info)
                with self.assertRaisesRegex(ValueError, "differs"):
                    supply.stage(root, prior, supply.digest(prior), **options)
            self.assertEqual(read_terminal(), info)
            for change in (dict(verified="wrong"), dict(parent=info), dict(request="another"),
                           dict(lineIds=ids[:7]), dict(lineIds=[*ids, ids[0]])):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, "unbound terminal"):
                    read_terminal(**change)
            for edit in (dict(layers=2), dict(sessions=[dict(s, session="different") for s in sessions])):
                (evidence/"repair-verified.json").write_text(json.dumps(receipt | edit))
                with self.assertRaisesRegex(ValueError, "independent"):
                    read_terminal()
            (evidence/"repair-verified.json").write_text(json.dumps(receipt))
            (evidence/"save-returned.json").write_text("false")
            with self.assertRaisesRegex(ValueError, "independent"):
                read_terminal()
            (evidence/"save-returned.json").write_text("true")
            for stage in ("write", "write-returned"):
                (evidence/(stage+".json")).write_text(json.dumps(dict(ids=[*ids, ids[-1]])))
            with self.assertRaisesRegex(ValueError, "LINE additions"):
                read_terminal()
            with self.assertRaisesRegex(ValueError, "expected RF24"):
                supply.stage(root, None, None)
            with self.assertRaisesRegex(ValueError, "source mismatch"):
                supply.stage(root, check, "wrong")
            with patch.dict(pins[0][0], pin="P10.43"):
                other = root/"other.json"
                other.write_text(json.dumps(dict(stages=stages, binding=dict(lines, viaId="v", rebuilt=89))))
                with self.assertRaisesRegex(ValueError, "wrong verified"):
                    supply.stage(root, other, supply.digest(other))
            (evidence/"save-intent.json").write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError, "independent"):
                supply.stage(root, check, expected)
            saved.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "wrong verified"):
                supply.stage(root, check, expected)


class TypicalPlots(unittest.TestCase):
    def setUp(self):
        f = supply.pdn.FREQ
        self.z = .04 + 1/(2j*np.pi*f*1e-6)
        rows = [dict(frequency=t, capacitance=1e-6, esr=z.real, impedance=abs(z),
                     inductance=z.imag/(2*np.pi*t), s11_magnitude=None) for t, z in zip(f, self.z, strict=True)]
        # Endpoints outside the test band do not define the capacitive model.
        self.chart = dict(part_number=supply.PLOT_PART, ambient_temp_c="25", freq_min=100, freq_max=1e10,
                          frequency_values=[dict(frequency=20), *rows, dict(frequency=120e6, capacitance=-1)],
                          vbias_values=[dict(vbias=v, capacitance_change_percent=p)
                                        for v, p in ((0, 0), (1, 5), (1, 5), (3, -15))])

    def parse(self, control=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"plot.json"
            path.write_text(json.dumps(self.chart))
            number = MPN if control is not None else supply.PLOT_PART
            with patch.dict(supply.PLOT_HASHES, {number: supply.digest(path)}):
                return supply.plot_model(path, number, {number: control})

    def test_frequency_and_bias_trials_have_independent_conditions(self):
        z, curve, info = self.parse()
        np.testing.assert_allclose(z, self.z)
        self.assertEqual(info["usedHz"], [1e3, 1e5])
        self.assertEqual(info["duplicateBiasRows"], 1)
        self.assertIsNone(info["sweepBiasV"])
        caps = {"C79": dict(partNumber=supply.PLOT_PART, nominalF=1e-6)}
        args = caps, {supply.PLOT_PART: curve}
        biased, trial = supply.bias_trial(*args, 2)
        self.assertAlmostEqual(trial["trialF"], .95e-6, places=14)
        np.testing.assert_allclose(biased[supply.PLOT_PART], 1/(2j*np.pi*supply.pdn.FREQ*.95e-6))
        with self.assertRaisesRegex(ValueError, "outside"):
            supply.bias_trial(*args, 3.3)

    def test_reject_wrong_or_conflicting_data_and_control(self):
        row = self.chart["frequency_values"][1]
        for target, change, reason in ((self.chart, dict(part_number="other"), "part"),
                                       (self.chart, dict(freq_min=1001), "frequency"),
                                       (self.chart, dict(freq_max=99999), "frequency"),
                                       (row, dict(esr=-.05), "capacitive"), (row, dict(capacitance=None), "capacitive"),
                                       (row, dict(impedance=9), "inconsistent"), (row, dict(inductance=-10), "inconsistent"),
                                       (self.chart["vbias_values"][2], dict(capacitance_change_percent=6), "bias")):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(ValueError, reason):
                self.parse()
        self.chart["part_number"] = MPN
        self.assertLess(self.parse(self.z)[2]["maxRelativeS1pZ"], 1e-12)
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.parse(self.z*1.01)


class DrivingPoint(unittest.TestCase):
    def setUp(self):
        self.copper = [(0, 1, .2, "via", "v"), (2, 3, .3, "line", "s")]
        self.branches = [(2, 0), (2, 0)]
        self.pairs = [(3, 1), (2, 0)]
        w = 2j*np.pi*supply.pdn.FREQ
        self.z = np.array([.03+1/(w*1e-6), .02+1/(w*1e-5)])
        parallel = 1/np.sum(1/self.z, axis=0)
        self.expected = np.stack([parallel+.5, parallel])

    def test_all_ports_against_parallel_branches_and_shared_series_resistance(self):
        args = self.copper, self.branches, self.pairs, 4
        np.testing.assert_allclose(supply.driving_point(*args, self.z), self.expected, rtol=1e-11)
        for invalid in (self.z[:, :-1], -self.z, self.z.conj(), self.z*np.nan):
            with self.assertRaisesRegex(ValueError, "invalid capacitive"):
                supply.driving_point(*args, invalid)

    def test_deduplicate_ports_reverse_map_and_detect_one_bad_check(self):
        cap, chip, planes = fixture()
        caps, _, _ = supply.capacitors({"C1": cap}, RAIL, planes)
        tests, _ = supply.ports(chip, RAIL, planes)
        tests.append(dict(pins=["U9.X", "U9.C"], ids=["x", "c"]))
        planes[RAIL].contacts["x"] = 1

        def ideal(pins, offset, _):
            return [], dict.fromkeys(pins, offset), offset+1

        for plane in planes.values():
            plane.subset = ideal
        check = self.z[:1].copy()
        check[0, -1] *= 1.01
        with patch.object(supply, "spice", return_value=check):
            result = supply.network(RAIL, planes, caps, tests, {MPN: self.z[0]}, Path("."))
        self.assertEqual(result["physicalPairs"], 2)
        self.assertEqual(result["uniqueNodePairs"], [(1, 0)])
        self.assertEqual(result["rows"], [0, 0])
        self.assertEqual(result["peakPinPairs"], [row["pins"] for row in tests])
        self.assertEqual(result["ngspicePoints"], len(supply.pdn.FREQ))
        self.assertFalse(result["numericalAgreement"])
        self.assertAlmostEqual(result["maxNgspiceRelative"], .01)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice unavailable")
    def test_each_frequency_and_port_with_ngspice(self):
        with tempfile.TemporaryDirectory() as tmp:
            z = supply.spice(self.copper, self.branches, self.pairs, self.z, Path(tmp)/"spice")
            np.testing.assert_allclose(z, self.expected, rtol=1e-8)
            self.z[1] = 1/(2j*np.pi*supply.pdn.FREQ*100e-6)
            trial = supply.spice(self.copper, self.branches, self.pairs, self.z, Path(tmp)/"bulk")
            np.testing.assert_allclose(trial, supply.driving_point(self.copper, self.branches, self.pairs, 4, self.z),
                                       rtol=1e-8)
