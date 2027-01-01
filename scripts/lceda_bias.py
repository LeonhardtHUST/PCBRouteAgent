"""Small-signal CC0201KRX5R5BB105 sensitivity and RF24 PS-GTR port comparison.

Use the benchmark Python with scikit-rf. The bias curve is separate from
the impedance sweep. Its application to a constant series RLC is a trial.
"""

import argparse
import json
import math
import subprocess
from pathlib import Path

import numpy as np

from . import lceda_gtr_cap as cap
from .lceda_coupon_sim import digest, require

BAND = (1e4, 30e6)


def _fit(hz, z):
    """Minimize sum |Zrlc/Zs1p - 1|² with real coefficients in convenient units."""
    s = 2j*np.pi*hz
    # Columns multiply reciprocal microfarads, milliohms and nanohenries.
    basis = np.column_stack([1e6/s, np.full(len(s), 1e-3), 1e-9*s])/z[:, None]
    matrix = np.vstack([basis.real, basis.imag])
    target = np.r_[np.ones(len(hz)), np.zeros(len(hz))]
    values, _, rank, _ = np.linalg.lstsq(matrix, target, rcond=None)
    require(rank == 3 and np.isfinite(values).all() and (values > 0).all(), "invalid passive RLC fit")
    error = abs(basis @ values - 1)
    return dict(capacitanceF=float(1e-6/values[0]), esrOhm=float(values[1]*1e-3), eslH=float(values[2]*1e-9),
                samples=len(hz), maxRelativeZ=float(error.max()), worstHz=float(hz[error.argmax()]),
                rmsRelativeZ=float(np.sqrt(np.mean(error**2))))


def load(folder: Path, *, voltage_v: float, ambient_c: float) -> dict:
    """Fit the verified S1P once per model and scale only C by the Y-SIM DC curve."""
    require(type(ambient_c) in (int, float) and ambient_c == 25, "Y-SIM requires 25 C ambient")
    require(type(voltage_v) in (int, float) and 0 <= voltage_v <= 6.3, "voltage outside Y-SIM curve")
    hz = np.geomspace(*BAND, 401)
    z, source = cap.load(folder, hz)
    plot = source["plot"]
    require(plot["ambientC"] == ambient_c and plot["biasV"][0] <= voltage_v <= plot["biasV"][-1],
            "unverified Y-SIM conditions")
    baseline = _fit(hz, z)
    change = float(np.interp(voltage_v, plot["biasV"], plot["changePercent"]))
    c = baseline["capacitanceF"]*(1+change/100)
    return dict(partNumber=source["partNumber"], voltageV=voltage_v, ambientC=ambient_c, bandHz=list(BAND),
                changePercent=change, capacitanceF=c, esrOhm=baseline["esrOhm"], eslH=baseline["eslH"],
                resonanceHz=1/(math.tau*math.sqrt(c*baseline["eslH"])), baseline=baseline, source=source,
                biasedMeasurementError=None, productAcceptance=None, assumptions=[
                    "Assume S1P represents 0 V at 25 C. Actual bias, temperature and fixture removal are unknown.",
                    "Fit complex relative impedance by least squares on log-spaced interpolated S1P samples.",
                    "Interpolate Y-SIM DC change linearly and scale fitted C at all frequencies. Hold ESR and ESL fixed.",
                    "Baseline residuals describe this fit only. No biased impedance, AC drive or mounting validation."])


def impedance(model, hz):
    """Series impedance at in-band frequencies only."""
    hz = np.asarray(hz)
    require(hz.dtype.kind in "iuf" and hz.size and np.all((hz >= BAND[0]) & (hz <= BAND[1])),
            "frequency outside RLC band")
    s = 2j*np.pi*hz
    return model["esrOhm"] + s*model["eslH"] + 1/(s*model["capacitanceF"])


def simulate(root, folder, out):
    """Compare the two contacted MLCC branches per rail at the same U9 ports."""
    from . import lceda_gtr_supply as gtr

    supply = gtr.supply
    geometry = supply.load.geometry
    modules = (cap, gtr, gtr.pinout, gtr.spreading, gtr.spreading.plane, gtr.spreading.native, supply,
               supply.load, supply.pdn, supply.source, supply.native, supply.device, geometry, geometry.native, geometry.readback)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    text, raw, inputs = supply.stage(root, None, None)
    data, stack, order, fills, proof = geometry.extract(text.decode(), json.loads(raw))
    require(inputs["pcb"] == proof["pcb"] and not proof["ratlines"] and not proof["drcCategories"],
            "unverified RF24 readback")
    parts = supply.load.bind(supply.source.source_board(), text.decode(), data, stack, order)
    audit = gtr.pinout.audit(parts, folder)
    planes = {k: supply.pdn.Plane(data[k], stack, order, fills, k == "GND") for k in ("GND", *gtr.RAILS)}
    require(planes["GND"].info["layer"] == 15 and all(planes[k].info["layer"] == 23 for k in gtr.RAILS),
            "wrong reference or rail layers")
    hz = np.unique(np.r_[np.geomspace(*BAND, 81), 1e5, 1e6, 1e7])
    original, _ = cap.load(folder, hz)
    zero = load(folder, voltage_v=0, ambient_c=25)
    voltages = {gtr.pinout.AVCC: .85, gtr.pinout.AVTT: 1.8}
    rails = {}
    out.mkdir(parents=True, exist_ok=False)
    for key, regulator in audit["regulators"].items():
        rail = regulator["rail"]
        tests, branches = gtr.contacts(parts, planes, regulator)
        caps = {ref: item for ref, item in branches.items() if item["partNumber"] == cap.PART}
        sheet, info = gtr.spreading.solve(data[rail], stack, fills)
        require(info["net"] == rail and info["numericalAgreement"], "unverified PS-GTR sheet")
        trial = load(folder, voltage_v=voltages[rail], ambient_c=25)
        (out/key).mkdir()
        cases = {}
        for name, z in (("s1p", original), ("zero", impedance(zero, hz)), ("trial", impedance(trial, hz))):
            case = supply.network(rail, planes, caps, tests, {cap.PART: z}, out/key/name, frequencies=hz, sheet=sheet)
            require(case["numericalAgreement"], "unresolved PS-GTR numerical comparison")
            cases[name] = case
        rails[rail] = dict(tests=tests, branches=caps, sheet=info, model=trial, cases=cases)
    require(rails.keys() == voltages.keys() and supply.stage(root, None, None) == (text, raw, inputs)
            and hashes == {p.name: digest(p) for p in programs}, "changed RF24 evidence or programs")
    runs = [case for r in rails.values() for case in r["cases"].values()]
    summary = dict(ngspicePoints=sum(r["ngspicePoints"] for r in runs),
                   maxNgspiceRelative=max(r["maxNgspiceRelative"] for r in runs))
    report = dict(inputs=inputs, programs=hashes, audit=audit, planes={k: p.info for k, p in planes.items()},
                  frequenciesHz=hz.tolist(), zero=zero, rails=rails, summary=summary,
                  ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  relativeTolerance=supply.SPICE_TOLERANCE, productAcceptance=None, supplyNoiseVpp=None,
                  outputs={str(p.relative_to(out)): digest(p) for p in sorted(out.rglob("*")) if p.is_file()},
                  limitations=["Unit-current AC tests. Rail labels set trial biases. Actual DC voltages and loads unknown.",
                               "L10 DC sheet, fanout and barrel resistance, equipotential L2 ground. No copper AC parasitics.",
                               "Only the two local 0201 bypasses per rail. No bulk, ferrite, regulator or package response."])
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "folder", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    print(simulate(**vars(parser.parse_args())))
