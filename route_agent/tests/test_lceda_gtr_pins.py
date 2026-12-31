"""Synthetic package and schematic records for the offline RFSoC supply audit."""

import io
import json
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts import lceda_gtr_pins as gtr


def fixture():
    # No vendor files or private run directory needed.
    pins = [(f"F{i}", "TEST", "GND") for i in range(1, 1509)]
    pins.extend([("AG38", "PS_MGTRRXP1_505", "gtr1_sata_rx_p"), ("AG39", "PS_MGTRRXN1_505", "gtr1_sata_rx_n")])
    pins.extend((a, "PS_MGTRAVCC", gtr.AVCC) for a in ("AD34", "AF34", "AH34"))
    pins.extend((a, "PS_MGTRAVTT", gtr.AVTT) for a in ("AC36", "AE36", "AG36", "AJ36"))
    package = "".join(f"{a}  {fn}   NA\r\n" for a, fn, _ in pins).encode()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(gtr.PACKAGE, package)
    files = {"amd-package-pinouts.zip": data.getvalue(), gtr.PACKAGE: package}
    pads = [dict(number=a, id=a, pinFunction=f"{fn}_{a}_{a}", net=n) for a, fn, n in pins]
    parts = {"U9": dict(footprint="my-footprints:FFVG1517", properties=dict(Value="XCZU47"), pads=pads)}

    def component(ref, value, nets, label=None, number=None, functions=("1", "2")):
        props = {"Value": value, "Description": value+" "+label if label else value, "ALTIUM_VALUE": label, "PART_NUMBER": number}
        pads = [dict(number=str(i), net=n, pinFunction=f"{fn}_{i}") for i, (n, fn) in enumerate(zip(nets, functions, strict=True), 1)]
        parts[ref] = dict(footprint="my-footprints:"+value, properties=props, pads=pads, nominalSI=None, excluded=None)

    for ref, vin, cout, out, in_bead, bead, rail, rset, setting, rilim, limit in (
        ("U5", "Net-(C108-2)", "C90", "VCC_MGT_0.85V", "FB14", "FB9", gtr.AVCC, "R250", "8.45K", "R166", "499"),
        ("U6", "Net-(C138-2)", "C135", "VCC_MGT_1.8V", "FB13", "FB10", gtr.AVTT, "R251", "36.1K", "R167", "36.1K"),
    ):
        program, current = f"Net-({cout}-2)", f"Net-({ref}-ILIM)"
        component(ref, "LT3045IMSE", [vin]*4+[f"unconnected-({ref}-PG-Pad5)", current, vin, program, "GND", out, out, out, "GND"],
                  functions="IN1 IN2 IN3 EN/UV PG ILIM PGFB SET GND OUTS OUT1 OUT GNDTH".split())
        component(cout, "CC0603", [program, "GND"])
        component(rset, "CR0603", ["GND", program], setting)
        component(rilim, "CR0603", ["GND", current], limit)
        component(bead, "FB0603", [out, rail], number="BLM18SN220TN1D")
        component(in_bead, "FB0603", [vin, "VCC_MGT_2.5V"], number="MPZ1608S221ATA00")
    component("R81", "CR0603", ["GND", "Net-(U2-FB1)"], "6.65K", "ERJ-3EKF1332V")
    component("R170", "CR0603", ["DAC_VCC_1.8V", "Net-(U2-FB3)"], "402K", "ERJ-3EKF1333V")
    sheets = {1: [], 2: []}
    for ref, part in parts.items():
        second = ref in ("R81", "R170")
        if second:
            part["excluded"] = "conflicting values"
        props = dict(part["properties"], Reference=ref, Footprint=part["footprint"])
        fields = "".join(f'\t\t(property "{k}" "{v}")\n' for k, v in props.items() if v is not None)
        sheets[2 if second else 1].append("\t(symbol\n\t\t(dnp no)\n\t\t(in_bom yes)\n"+fields+"\t)\n")
    files.update({f"regs{i}.kicad_sch": "".join(rows).encode() for i, rows in sheets.items()})
    return parts, files


class GtrPins(unittest.TestCase):
    def setUp(self):
        self.parts, self.files = fixture()
        self.enterContext(patch.dict(gtr.HASHES, {k: gtr.source.digest(v) for k, v in self.files.items()}))
        self.enterContext(patch.object(Path, "read_bytes", autospec=True, side_effect=lambda p: self.files[p.name]))

    def audit(self):
        return gtr.audit(self.parts, Path("synthetic"))

    def test_setpoint_is_not_a_measurement(self):
        report = json.loads(json.dumps(self.audit(), allow_nan=False))
        self.assertEqual(report["pinout"]["matchedBalls"], 1517)
        self.assertEqual(set(report["separateU2FeedbackConflicts"]), {"R81", "R170"})
        u5, u6 = (report["regulators"][ref] for ref in ("U5", "U6"))
        self.assertEqual(u5["calculated"]["requestedV"], 0.845)
        self.assertFalse(u5["calculated"]["outsideRecommendedRange"])
        self.assertAlmostEqual(u5["calculated"]["nominalLimitmA"], 150/.499)
        self.assertEqual(u6["u9Pins"], ["U9.AC36", "U9.AE36", "U9.AG36", "U9.AJ36"])
        self.assertEqual(u6["calculated"]["requestedV"], 3.61)
        self.assertTrue(u6["calculated"]["exceedsNominalInput"])
        self.assertAlmostEqual(u6["calculated"]["nominalLimitmA"], 150/36.1)
        self.assertTrue(report["activeSupplyModelBlocked"])
        self.assertIsNone(u6["measuredV"])
        self.assertIsNone(report["productAcceptance"])

    def test_each_file_and_member_pinned(self):
        for key in self.files:
            with self.subTest(key=key), patch.dict(gtr.HASHES, {key: "other"}), self.assertRaises(ValueError):
                self.audit()

    def test_do_not_count_an_unfitted_schematic_symbol(self):
        name = "regs1.kicad_sch"
        self.files[name] = self.files[name].replace(b"(dnp no)", b"(dnp yes)")
        with patch.dict(gtr.HASHES, {name: gtr.source.digest(self.files[name])}), self.assertRaisesRegex(ValueError, "schematic mismatch"):
            self.audit()

    def test_wrong_ball_function_net_or_id(self):
        pads = {p["number"]: p for p in self.parts["U9"]["pads"]}
        for ball, change in (("F1", dict(pinFunction="TEST_F1")), ("F1", dict(id="F2")), ("F1", dict(number="F2")),
                             ("AG38", dict(net="gtr1_sata_rx_n")), ("AG36", dict(net="VCC_1.8V"))):
            with self.subTest(change=change), patch.dict(pads[ball], change), self.assertRaisesRegex(ValueError, "U9"):
                self.audit()

    def test_schematic_value_filter_or_programming_mismatch(self):
        p = self.parts
        for target, change, error in (
            (p["R251"]["properties"], {"ALTIUM_VALUE": "18K"}, "schematic"),
            (p["R251"], dict(nominalSI=36100), "resistor"),
            (p["R170"]["properties"], {"PART_NUMBER": "other"}, "schematic"),
            (p["R170"]["pads"][0], dict(net="GND"), "R170"),
            (p["R81"], dict(nominalSI=6650), "feedback"),
            (p["FB9"]["pads"][1], dict(net=gtr.AVTT), "FB9"),
            (p["FB10"]["properties"], {"PART_NUMBER": "other"}, "filter"),
            (p["FB13"]["pads"][1], dict(net="VCC_3.3V"), "FB13"),
            (p["U6"]["pads"][7], dict(pinFunction="ILIM_8"), "pinout"),
            (p["R167"]["pads"][0], dict(net="VCC_1.8V"), "R167"),
            (p, {"Rextra": dict(pads=[dict(number="2", net="Net-(C135-2)")])}, "branch"),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaisesRegex(ValueError, error):
                self.audit()
