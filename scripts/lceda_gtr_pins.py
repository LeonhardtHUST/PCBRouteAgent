"""Audit the RFSoC PS-GTR ball map and labelled supply circuits after lceda_load.bind."""

import io
import re
import zipfile

from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import require

BOARD = "https://github.com/jamead/rfsocdfe-hw/blob/1d2a388383ef09bb33cfe1f51446806f710e2d8b/"
AMD = "https://docs.amd.com/r/en-US/ds926-zynq-ultrascale-plus-rfsoc/"
PACKAGE = "zupall/xczu47drffvg1517pkg.txt"
HASHES = {
    "amd-package-pinouts.zip": "63314451c63f18781e99169a7769efeff4c026d725590281401de96d370b6b91",
    PACKAGE: "83c966c65fee961d43545eccab55437028af12498835085b43e89d30007aac78",
    "regs1.kicad_sch": "19c21d311a333dcae5a2328531d43cbe2598a0c12bc8533b45cb46376fa95224",
    "regs2.kicad_sch": "69a0118104be57370aa2641e234064dc2c06f87dc25bf79c60690e1dd6522840",
}
AVCC = "/fpga___PS_Power/VCC_MGTRAVCC"
AVTT = "/fpga___PS_Power/VCC_MGTRAVTT"
SET_CURRENT_UA = 100
ILIM_MA_KOHM = 150


def _pinout(chip, folder):
    archive = "amd-package-pinouts.zip"
    raw = (folder/archive).read_bytes()
    require(source.digest(raw) == HASHES[archive], "unverified AMD archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.namelist().count(PACKAGE) == 1, "missing or ambiguous AMD package")
        member = z.read(PACKAGE)
    require(source.digest(member) == HASHES[PACKAGE], "wrong AMD package data")
    rows = re.findall(r"^([A-Z]+\d+) +(\S+) +", member.decode("ascii"), re.M)
    functions = dict(rows)
    pads = chip["pads"]
    require(chip["footprint"] == "my-footprints:FFVG1517" and chip["properties"]["Value"] == "XCZU47"
            and len(rows) == len(functions) == len(pads) == len({p["id"] for p in pads}) == 1517
            and {p["number"] for p in pads} == functions.keys(), "wrong U9 package or ball inventory")
    for pad in pads:
        ball = pad["number"]
        require(pad["pinFunction"] == f"{functions[ball]}_{ball}_{ball}", "wrong U9 function at " + ball)
    for net, function, expected in (("gtr1_sata_rx_p", "PS_MGTRRXP1_505", {"AG38"}),
                                    ("gtr1_sata_rx_n", "PS_MGTRRXN1_505", {"AG39"}),
                                    (AVCC, "PS_MGTRAVCC", {"AD34", "AF34", "AH34"}),
                                    (AVTT, "PS_MGTRAVTT", {"AC36", "AE36", "AG36", "AJ36"})):
        require({p["number"] for p in pads if p["net"] == net} == expected ==
                {ball for ball, name in rows if name == function}, "wrong U9 net for " + function)
    return dict(reference="XCZU47DR FFVG1517", matchedBalls=len(pads), rxPins=["U9.AG38", "U9.AG39"],
                netPadCounts={n: sum(p["net"] == n for p in pads) for n in ("GND", "VCC_3.3V", "VCC_1.8V")},
                assembledPart=None, packageModel=None)


def _schematic(parts, folder, name, refs):
    """Compare BOM fields of top-level instances in these two hash-pinned KiCad exports."""
    sheet = source.frozen(folder/name, HASHES[name])
    require(refs <= parts.keys(), "missing PCB components for " + name)
    matched = set()
    for block in re.findall(r"^\t\(symbol\n(.*?)^\t\)$", sheet, re.M | re.S):
        props = dict(re.findall(r'^\t\t\(property "([^"]+)" "([^"]*)"', block, re.M))
        ref = props.get("Reference")
        if ref not in refs:
            continue
        part = parts[ref]
        fields = ("Value", "Description", "ALTIUM_VALUE", "MFG.#1", "PART_NUMBER", "PART DESC")
        require(ref not in matched and "\t\t(dnp no)" in block and "\t\t(in_bom yes)" in block
                and props["Footprint"] == part["footprint"]
                and all(props.get(k) == part["properties"].get(k) for k in fields), "schematic mismatch at " + ref)
        matched.add(ref)
    require(matched == refs, "missing schematic symbols in " + name)
    return dict(url=BOARD+name, matchedSymbols=sorted(matched))


def _pads(parts, ref, nets):
    pads = sorted(parts[ref]["pads"], key=lambda pad: int(pad["number"]))
    require([p["number"] for p in pads] == [str(i+1) for i in range(len(nets))]
            and [p["net"] for p in pads] == nets, "wrong pad connections at " + ref)
    return [p["pinFunction"] for p in pads]


def _regulator(parts, ref):
    if ref == "U5":
        input_bead, vin, output_bead, out, rail = "FB14", "Net-(C108-2)", "FB9", "VCC_MGT_0.85V", AVCC
        rset, rilim, cap, recommended = "R250", "R166", "C90", [0.825, 0.875]
    else:
        input_bead, vin, output_bead, out, rail = "FB13", "Net-(C138-2)", "FB10", "VCC_MGT_1.8V", AVTT
        rset, rilim, cap, recommended = "R251", "R167", "C135", [1.746, 1.854]
    set_net, limit_net = f"Net-({cap}-2)", f"Net-({ref}-ILIM)"
    functions = _pads(parts, ref, [vin]*4 + [f"unconnected-({ref}-PG-Pad5)", limit_net, vin, set_net, "GND", out, out, out, "GND"])
    require(parts[ref]["properties"]["Value"] == "LT3045IMSE" and functions == [
        "IN1_1", "IN2_2", "IN3_3", "EN/UV_4", "PG_5", "ILIM_6", "PGFB_7", "SET_8",
        "GND_9", "OUTS_10", "OUT1_11", "OUT_12", "GNDTH_13"], "wrong LT3045 pinout at " + ref)
    _pads(parts, input_bead, [vin, "VCC_MGT_2.5V"])
    _pads(parts, output_bead, [out, rail])
    require(parts[input_bead]["properties"]["PART_NUMBER"] == "MPZ1608S221ATA00"
            and parts[output_bead]["properties"]["PART_NUMBER"] == "BLM18SN220TN1D", "wrong filter for " + ref)
    _pads(parts, cap, [set_net, "GND"])
    resistors = {}
    for resistor, net, expected in ((rset, set_net, [ref+".8", rset+".2", cap+".1"]),
                                     (rilim, limit_net, [ref+".6", rilim+".2"])):
        _pads(parts, resistor, ["GND", net])
        actual = [r+"."+p["number"] for r, part in parts.items() for p in part["pads"] if p["net"] == net]
        require(sorted(actual) == sorted(expected), "unexpected programming branch at " + resistor)
        props = parts[resistor]["properties"]
        label = props["ALTIUM_VALUE"]
        require(props["PART_NUMBER"] is None and parts[resistor]["nominalSI"] is None
                and props["Description"] == "CR0603 "+label, "unexpected resistor data at " + resistor)
        resistors[resistor] = float(label.removesuffix("K")) * (1000 if label.endswith("K") else 1)
    # LT3045 nominal programming equations. RSET requests a voltage even when VIN is too low.
    requested = SET_CURRENT_UA * resistors[rset] / 1e6
    return dict(inputBead=input_bead, inputRail="VCC_MGT_2.5V", nominalInputV=2.5, outputNet=out, outputBead=output_bead, rail=rail,
                u9Pins=sorted("U9."+p["number"] for p in parts["U9"]["pads"] if p["net"] == rail),
                setResistor=rset, limitResistor=rilim, labelledOhm=resistors, recommendedV=recommended,
                calculated=dict(requestedV=requested, nominalLimitmA=ILIM_MA_KOHM * 1000 / resistors[rilim],
                                exceedsNominalInput=requested > 2.5, outsideRecommendedRange=not recommended[0] <= requested <= recommended[1]),
                measuredV=None)


def audit(parts, folder):
    """Require bound terminal data. Keep unresolved operating points separate from file mismatches."""
    pins = _pinout(parts["U9"], folder)
    sheets = [_schematic(parts, folder, "regs1.kicad_sch", {"U5", "U6", "FB13", "FB14", "C90", "C135", "R250", "R251", "R166", "R167"}),
              _schematic(parts, folder, "regs2.kicad_sch", {"R81", "R170"})]
    regulators = {ref: _regulator(parts, ref) for ref in ("U5", "U6")}
    conflicts = {}
    for ref, nets in (("R81", ["GND", "Net-(U2-FB1)"]), ("R170", ["DAC_VCC_1.8V", "Net-(U2-FB3)"])):
        _pads(parts, ref, nets)
        part = parts[ref]
        require(part["excluded"] == "conflicting values" and part["nominalSI"] is None, "unexpected feedback value at " + ref)
        conflicts[ref] = part["properties"].copy()
    return dict(inputs=dict(HASHES, kicad=source.PCB_HASH), schematics=sheets, pinout=pins, regulators=regulators,
                LT3045=dict(setCurrentUA=SET_CURRENT_UA, limitScaleMAKOhm=ILIM_MA_KOHM),
                separateU2FeedbackConflicts=conflicts, activeSupplyModelBlocked=True, productAcceptance=None,
                limitations=[
                    "Schematic checks cover component fields. Connections come from the bound PCB terminals.",
                    "The SET and ILIM resistors have no part numbers. Calculations use labels and nominal LT3045 constants.",
                    "U6 requests more than its nominal input. Confirm R251, R167 and the fitted regulator before modelling.",
                    "No measurements, package parasitics or active supply impedance are available from this audit."],
                sources=dict(board=BOARD+"bpm_dfe.kicad_pcb",
                             pinout="https://download.amd.com/adaptive-socs-and-fpgas/developer/adaptive-socs-and-fpgas/package-pinout-files/zuppackages/zupall.zip",
                             receiver=AMD+"PS-GTR-Transceiver", supplies=AMD+"Recommended-Operating-Conditions",
                             regulator="https://www.analog.com/media/en/technical-documentation/data-sheets/lt3045.pdf#page=12"))
