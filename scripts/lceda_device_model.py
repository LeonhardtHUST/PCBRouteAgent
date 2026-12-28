"""Recheck RFSoC DFE with TI receiver loading and estimated YAGEO VTT capacitance at 0.6 V."""

import argparse
import io
import json
import subprocess
import zipfile
from pathlib import Path

import numpy as np

from . import lceda_board_sweep_compare as sweep
from . import lceda_load_pdn as pdn
from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import digest, require
from .lceda_native_sim import FS

SCEM639 = "99065c3bec73a50f868eba7e707cadeab40795349ec42e68ea90b4deb9448d4b"
PART = "SN74LVC1G125DBVR"
RECEIVERS = {"U11", "U12", "U20", "U29", "U43", "U44", "U45", "U46"}
VTT_CAPS = {"CC0603KRX5R5BB106": 10e-6, "CC0201KRX5R5BB104": 0.1e-6}
VTT_BIAS_FACTOR = .983  # Approximate ratio from both YAGEO spec sheets, page 2, at 0.6 V.


def input_admittance(archive, out):
    """Use only the reviewed vendor netlist. No archive paths or user SPICE startup files."""
    raw = archive.read_bytes()
    require(source.digest(raw) == SCEM639, "unverified TI model")
    with zipfile.ZipFile(io.BytesIO(raw)) as model:
        circuit = model.read("SN74LVC1G125.cir")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (out/"buffer.lib").write_bytes(circuit)
    (out/".spiceinit").write_text("set ngbehavior=ps\n")
    (out/"input.cir").write_text(f"""* SN74LVC1G125 receiver at static low
.include buffer.lib
Vcc vcc 0 DC 3.3
Vin a 0 DC 0 AC 1
Xbuffer y a 0 vcc 0 SN74LVC1G125
.temp 25
.control
set numdgt=16
set wr_singlescale
ac lin {len(FS)} {FS[0]} {FS[-1]}
wrdata admittance.dat -i(Vin)
quit
.endc
.end
""")
    with (out/"ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-b", "input.cir"], cwd=out, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=60)
    data = np.loadtxt(out/"admittance.dat")
    require(data.shape == (len(FS), 3) and np.array_equal(data[:, 0], FS), "wrong ngspice grid")
    y = data[:, 1] + 1j*data[:, 2]
    # At 3.3 V the model enables the 1 Mohm shunt. Its other input branch is 220 Mohm || 4.5 pF.
    require(np.allclose(y.real, 1/1e6 + 1/220e6, rtol=1e-4, atol=0)
            and np.allclose(y.imag, 2*np.pi*FS*4.5e-12, rtol=1e-6, atol=0), "unexpected TI input response")
    return y


def terminate(s, y):
    """Return input reflection and voltage at pin A per incident wave. Order S11 S21 S12 S22."""
    require(np.isfinite(y).all() and np.all(y.real >= 0) and np.isfinite(s).all(), "invalid receiver or channel")
    gamma = (1-50*y)/(1+50*y)
    den = 1-gamma*s[..., 3]
    require(np.all(abs(den) > 1e-12), "singular termination")
    forward = s[..., 1]/den
    return np.stack((s[..., 0] + s[..., 2]*gamma*forward, (1+gamma)*forward), axis=-1)


def paths(parts, models):
    """Match both pad IDs and orient each two-port toward the A input."""
    require({r for r, p in parts.items() if p["properties"]["PART_NUMBER"] == PART} == RECEIVERS,
            "unexpected buffer inventory")
    for ref in sorted(RECEIVERS):
        part = parts[ref]
        pins = {p["number"]: p for p in part["pads"]}
        require(part["properties"]["Value"] == PART and part["footprint"] == "my-footprints:SOT-23-5"
                and len(part["pads"]) == 5 and set(pins) == set("12345")
                and [pins[k]["pinFunction"] for k in sorted(pins)] == ["OEN_1", "A_2", "GND_3", "Y_4", "VCCA_5"]
                and [pins[k]["net"] for k in ("1", "3", "5")] == ["GND", "GND", "VCC_3.3V"], "wrong buffer pinout")
        net, sink = pins["2"]["net"], ref+".2"
        matches = [(ports, row) for (name, role, ports), row in models.items()
                   if name == net and role == "signal" and sink in ports]
        require(len(matches) == 1, "missing or ambiguous buffer path")
        ports, (ids, model, s) = matches[0]
        for port, uid in zip(ports, ids, strict=True):
            device, number = port.split(".")
            require([p["id"] for p in parts[device]["pads"] if p["number"] == number and p["net"] == net] == [uid],
                    "different pad identity")
        require(not model["open"], "unexpected open stubs")
        if ports[0] == sink:
            ports, s = ports[::-1], s[..., ::-1]
        yield net, ports, model, s


def vtt_bias(rail, ref, network, parts, curves, out):
    """Change only VTT capacitances. Read ~1.7% loss at 0.6 V from both YAGEO charts, page 2."""
    model = network["models"][0]
    pins = [ref+".3", ref+".4"]
    require(parts[ref]["properties"]["PART_NUMBER"] == "TPS51200DRCT" and model["curve"].endswith("_20um")
            and network["portInfo"][0]["pins"] == pins and network["portInfo"][0]["pinFunctions"] == ["VO_3", "PGND_4"],
            "wrong regulator or output port")
    edges = []
    for a, b, value, kind, uid in model["edges"]:
        if kind == "C":
            part = parts[uid]
            number = part["properties"]["PART_NUMBER"]
            require(number in VTT_CAPS and value == part["nominalSI"] and np.isclose(value, VTT_CAPS[number], atol=0)
                    and {p["net"] for p in part["pads"]} == {rail, "GND"}, "unverified VTT capacitor")
            value *= VTT_BIAS_FACTOR
        edges.append((a, b, value, kind, uid))
    nominal = network["nominalF"]
    total = sum(v for _, _, v, kind, _ in edges if kind == "C")
    require(nominal > 0 and np.isclose(total, nominal*VTT_BIAS_FACTOR, atol=0), "incomplete VTT load")
    port = model["portNodes"][0]
    baseline, biased = (pdn.impedance(e, [port], model["nodes"])[0] for e in (model["edges"], edges))
    error = float(np.max(abs(pdn.spice(edges, port, out/rail)/biased-1)))
    curves[rail] = np.stack((baseline, biased))
    return dict(pins=pins, nominalF=nominal, estimatedF=total, nominalOhm1kHz=abs(baseline[0]),
                estimatedOhm1kHz=abs(biased[0]), ngspiceRelative=error, numericalAgreement=error <= 1e-6)


def simulate(load, load_sha256, sections, archive, out):
    report = json.loads(source.frozen(load/"report.json", load_sha256))
    inputs = report["inputs"]
    require(report["summary"]["numericalAgreement"] and inputs["kicad"] == source.PCB_HASH
            and digest(source.SOURCE/"bpm_dfe.kicad_pcb") == source.PCB_HASH
            and digest(sections/"report.json") == inputs["sections"], "different source or sweep")
    parts = json.loads(source.frozen(load/"parts.json", report["outputs"]["parts.json"]))
    for module in (pdn, source, sweep.circuit):
        code = Path(module.__file__)
        require(report["programs"][code.name] == digest(code), "changed solver "+code.name)
    board, models, checks = sweep.load(sections)
    require(board["evidence"] == {k: inputs[k] for k in ("saved", "reopened")}, "different saved or reopened board")
    selected = list(paths(parts, models))
    y = input_admittance(archive, out)
    curves, rows = dict(signalHz=FS, inputSiemens=y, pdnHz=pdn.FREQ), {}
    for net, ports, model, s in selected:
        key = model["curve"]
        response = terminate(s, y)
        curves[key] = response
        curves[key+"_50ohm"] = s[..., :2]
        peak = int(np.argmax(abs(response[0, :, 1])))
        delta = float(np.max(abs(response[0]-response[2])))
        refinement = float(np.max(abs(response[1]-response[2])))
        rows[net] = dict(ports=ports, curve=key, peakVoltagePerIncident=abs(response[0, peak, 1]),
                         peakHz=FS[peak], matchedAtPeak=abs(s[0, peak, 1]), reflectionAtPeak=abs(response[0, peak, 0]),
                         matchedReflectionAtPeak=abs(s[0, peak, 0]), maxAbs=delta, refinement=refinement,
                         numericalAgreement=delta <= .02 and refinement <= .01)
    require(len(rows) == len(RECEIVERS), "shared input net")
    rails = {rail: vtt_bias(rail, ref, report["pdn"][rail], parts, curves, out)
             for rail, ref in (("VTT_PSDDR", "U22"), ("VTT_PLDDR", "U53"))}
    np.savez_compressed(out/"curves.npz", **curves)
    summary = dict(paths=len(rows), samples=len(FS), maxAbs=max(r["maxAbs"] for r in rows.values()),
                   refinement=max(r["refinement"] for r in rows.values()),
                   maxPdnRelative=max(r["ngspiceRelative"] for r in rails.values()),
                   numericalAgreement=all(r["numericalAgreement"] for r in [*rows.values(), *rails.values()]))
    result = dict(summary=summary, inputs=dict(inputs, load=load_sha256, SCEM639=SCEM639), part=PART,
                  model="https://www.ti.com/lit/zip/SCEM639", sweepChecks=checks, paths=rows,
                  vtt=rails, capacitors=[f"https://yageogroup.com/download/specsheet/{n}" for n in VTT_CAPS],
                  programs={p.name: digest(p) for p in (Path(__file__), Path(sweep.__file__), Path(pdn.__file__))},
                  outputs={str(p.relative_to(out)): digest(p) for p in out.rglob("*") if p.is_file()},
                  ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  productAcceptance=None, assumptions=[
                      "TI typical behavioral model at 25 C, 3.3 V ideal supply, OE low, A biased at 0 V, Y open.",
                      "FEM distributed, FD coarse, FD fine. Columns are reflection and pin A voltage per 50 ohm incident wave.",
                      "50 ohm matched baseline at the same pads. No driver, package, crosstalk or measured bandwidth.",
                      "VTT rows are nominal and estimated at 0.6 V (-1.7% from typical charts), 20 um barrels, open regulator.",
                      "No ESR, ESL, tolerance or VTT enable-state verification. VO to PGND is a passive test port.",
                      "Sweep frequencies test sensitivity only. No assembly verification or board measurements.",
                  ])
    (out/"report.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("load", "sections", "archive", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--load-sha256", required=True, help="Reviewed digest of the RFSoC passive load report")
    summary = simulate(**vars(parser.parse_args()))
    print(json.dumps(summary))
    raise SystemExit(0 if summary["numericalAgreement"] else 1)
