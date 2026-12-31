"""Reopened PS-GTR contacts, component bindings and conditional bypass impedance.

Use the same --verified and optional --terminal reports as lceda_transition_supply.
The two rail networks stop at the output-side bead lands. A 1 A AC port defines
an impedance. It supplies no evidence of the assembled receiver load or noise.
"""

import argparse
import json
import math
import subprocess
from pathlib import Path

import numpy as np

from . import lceda_gtr_bulk as bulk
from . import lceda_gtr_cap as cap
from . import lceda_gtr_pins as pinout
from . import lceda_gtr_sheet as spreading
from . import lceda_transition_supply as supply
from .lceda_coupon_sim import digest, require

BULK = bulk.PART
RAILS = {pinout.AVCC: ("C312", "C313", "C258"), pinout.AVTT: ("C314", "C315", "C259")}
GRID = np.unique(np.r_[np.geomspace(*cap.BAND, 81), 1e5, 1e6, 1e7])
CASES = (("bypassOnly", False, False), ("idealBulkTrial", True, False),
         ("spreadBypass", False, True), ("spreadIdealBulk", True, True))


def contacts(parts, planes, regulator):
    """Require U9 supply functions, their GND returns and both ends of each local bypass."""
    rail = regulator["rail"]
    tests, missing = supply.ports(parts["U9"], rail, planes)
    require(not missing and sorted(t["pins"][0] for t in tests) == regulator["u9Pins"], "missing PS-GTR port")
    pads = {(ref, p["id"]) for ref, part in parts.items() for p in part["pads"] if p["net"] == rail}
    require({k for k, _ in pads} == {*RAILS[rail], "U9", regulator["outputBead"]}
            and {uid for _, uid in pads} == planes[rail].contacts.keys(), "unconfirmed PS-GTR island")
    branches = {}
    for ref in RAILS[rail]:
        part = parts[ref]
        rows = sorted(part["pads"], key=lambda r: r["net"] == "GND")
        properties = part["properties"]
        number, package, maker, value = ((BULK, "CC0603", "Murata", 47e-6) if ref == RAILS[rail][-1]
                                         else (cap.PART, "CC0201", "Yageo", 1e-6))
        require(not part["excluded"] and part["footprint"] == "my-footprints:"+package
                and properties["PART_NUMBER"] == number and properties["Value"] == package
                and properties["MFG.#1"] == maker and math.isclose(part["nominalSI"], value, rel_tol=1e-12)
                and [p["net"] for p in rows] == [rail, "GND"] and {p["number"] for p in rows} == {"1", "2"}
                and all(p["id"] in planes[p["net"]].contacts for p in rows), "invalid bypass "+ref)
        branches[ref] = dict(partNumber=number, ids=[p["id"] for p in rows], nominalF=value)
    return tests, branches


def port_values(case):
    return (np.array(case["realOhm"])+1j*np.array(case["imagOhm"]))[case["rows"]]


def check_ladder(info, z, out):
    """Resolve the fitted capacitor as discrete elements, with no impedance interpolation."""
    parameters = info["parameters"]
    sections = [{k: v} for k, v in parameters["series"].items()] + parameters["parallel"]
    deck = ["* Zero-bias bulk fit", "Vtest input 0 DC 0 AC 1"]
    start = "input"
    for i, elements in enumerate(sections):
        end = "0" if i+1 == len(sections) else f"x{i}"
        require(elements and elements.keys() <= {"R", "L", "C"}
                and all(0 < v < math.inf for v in elements.values()), "invalid ladder elements")
        deck.extend(f"{part}{i} {start} {end} {value}" for part, value in elements.items())
        start = end
    deck += [".control", "set numdgt=16", "set wr_singlescale", "foreach f " + " ".join(map(str, GRID)),
             "ac lin 1 $f $f", "wrdata ladder.dat i(vtest)", "set appendwrite", "end", "quit", ".endc", ".end"]
    out.mkdir()
    (out/"ladder.cir").write_text("\n".join(deck)+"\n")
    with (out/"ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "ladder.cir"], cwd=out, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=60)
    table = np.loadtxt(out/"ladder.dat")
    require(table.shape == (len(GRID), 3) and np.isfinite(table).all()
            and np.allclose(table[:, 0], GRID, rtol=1e-12, atol=0), "incomplete ladder response")
    current = table[:, 1]+1j*table[:, 2]
    error = float(abs(1+current*z).max())
    require(error < supply.SPICE_TOLERANCE, "bulk ladder mismatch")
    return dict(ngspicePoints=len(GRID), maxNgspiceRelative=error)


def solve(planes, parts, regulator, samples, out, sheet, fitted=None):
    """Separate the two measured 1 uF components from the 47 uF nameplate sensitivity."""
    tests, branches = contacts(parts, planes, regulator)
    rail = regulator["rail"]
    results = {}
    for name, include_bulk, distributed in CASES:
        caps = {k: c for k, c in branches.items() if include_bulk or c["partNumber"] == cap.PART}
        case = supply.network(rail, planes, caps, tests, samples, out/name, frequencies=GRID,
                              sheet=sheet if distributed else None)
        require(case["numericalAgreement"], "unresolved PS-GTR numerical comparison")
        if distributed:
            ideal = results["idealBulkTrial" if include_bulk else "bypassOnly"]
            delta = port_values(case)-port_values(ideal)
            row, col = np.unravel_index(abs(delta).argmax(), delta.shape)
            case.update(maxSpreadingDeltaOhm=float(abs(delta[row, col])), deltaPort=tests[row]["pins"],
                        deltaHz=float(GRID[col]))
        results[name] = case
    if fitted is not None:
        z, model = fitted
        voltage = "0.85" if rail == pinout.AVCC else "1.8"
        effective = model["bias"]["effectiveF"][voltage]
        for name, impedance in (("spreadFittedBulk", z), ("spreadBiasTrial", 1/(2j*np.pi*GRID*effective))):
            case = supply.network(rail, planes, branches, tests, samples | {BULK: impedance}, out/name,
                                  frequencies=GRID, sheet=sheet)
            require(case["numericalAgreement"], "unresolved bulk comparison")
            if name == "spreadBiasTrial":
                case.update(chartVoltageV=float(voltage), idealBulkF=effective)
            results[name] = case
    return dict(tests=tests, branches=branches, **results)


def simulate(root, folder, out, bulk_pdf=None, **evidence):
    import skrf

    def read_stage():
        return supply.stage(root, **evidence)

    geometry = supply.load.geometry
    modules = (pinout, cap, bulk, supply, supply.source, supply.pdn, supply.load, geometry, geometry.native,
               geometry.readback, supply.native, supply.device, spreading, spreading.plane, spreading.native)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    text, raw, inputs = read_stage()
    data, stack, order, fills, proof = supply.load.geometry.extract(text.decode(), json.loads(raw))
    require(inputs["pcb"] == proof["pcb"] and not proof["ratlines"] and not proof["drcCategories"]
            and set(RAILS) | {"GND"} <= data.keys(), "unverified PS-GTR board")
    parts = supply.load.bind(supply.source.source_board(), text.decode(), data, stack, order)
    audit = pinout.audit(parts, folder)
    planes = {k: supply.pdn.Plane(data[k], stack, order, fills, k == "GND") for k in ("GND", *RAILS)}
    require(planes["GND"].info["layer"] == 15 and all(planes[k].info["layer"] == 23 for k in RAILS),
            "wrong reference or rail layers")
    impedance, model = cap.load(folder, GRID)
    samples = {cap.PART: impedance, BULK: 1/(2j*np.pi*GRID*47e-6)}
    fitted = bulk.load(bulk_pdf, GRID) if bulk_pdf is not None else None
    out.mkdir(parents=True, exist_ok=False)
    if fitted is not None:
        fitted[1]["ladder"] = check_ladder(fitted[1], fitted[0], out/"bulk")
    rails = {}
    for key, reg in audit["regulators"].items():
        (out/key).mkdir()
        rail = reg["rail"]
        sheet, info = spreading.solve(data[rail], stack, fills)
        require(info["net"] == rail and info["numericalAgreement"], "unverified PS-GTR sheet")
        rails[rail] = dict(sheet=info, **solve(planes, parts, reg, samples, out/key, sheet, fitted))
    cases = [v for r in rails.values() for v in r.values() if isinstance(v, dict) and "ngspicePoints" in v]
    summary = dict(ports=sum(len(r["tests"]) for r in rails.values()),
                   ngspicePoints=sum(r["ngspicePoints"] for r in cases),
                   maxNgspiceRelative=max(r["maxNgspiceRelative"] for r in cases))
    require(rails.keys() == RAILS.keys() and read_stage() == (text, raw, inputs)
            and (not fitted or digest(bulk_pdf) == bulk.PDF_SHA256)
            and hashes == {p.name: digest(p) for p in programs}, "changed PS-GTR evidence")
    report = dict(inputs=dict(inputs, **{k: v for k, v in evidence.items() if k.endswith("sha256")}),
                  outputs={str(p.relative_to(out)): digest(p) for p in sorted(out.rglob("*")) if p.is_file()},
                  scikitRF=skrf.__version__, ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  relativeTolerance=supply.SPICE_TOLERANCE,
                  programs=hashes, frequenciesHz=GRID.tolist(), model=model, bulkModel=fitted and fitted[1],
                  audit=audit, rails=rails,
                  planes={k: p.info for k, p in planes.items()}, summary=summary,
                  supplyNoiseLimitVpp=.010, supplyNoiseVpp=None, operatingCurrentA=None, productAcceptance=None,
                  noiseSource="https://docs.amd.com/r/en-US/ug583-ultrascale-pcb-design/Power-Supply-Noise",
                  assumptions=["Independent unit-current test into the nearest connected U9 GND function.",
                               "Equipotential L2 GND. Compare ideal L10 with DC sheet spreading on each rail.",
                               "Fanout DC resistance, 20 um assumed hole wall. No skin effect, trace or via inductance.",
                               "Frequency sweep is a passive sensitivity test with frequency-independent copper.",
                               "YAGEO S1P used as supplied. DC bias chart recorded separately. No fixture correction.",
                               "Ideal bulk uses 47 uF. The optional fitted bulk is zero-bias only.",
                               "Bias trial uses the chart value as an ideal C, with the same YAGEO S1P as above.",
                               "No ferrite, regulator or RFSoC package model.",
                               "No assembled DC operating point, load spectrum, correlated ports or measured noise."])
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "folder", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--bulk-pdf", type=Path)
    for key in ("verified", "terminal"):
        parser.add_argument("--"+key, type=Path)
        parser.add_argument("--"+key+"-sha256")
    print(simulate(**vars(parser.parse_args())))
