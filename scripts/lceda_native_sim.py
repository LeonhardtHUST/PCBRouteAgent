"""Cross-check RFSoC DFE track models after LCEDA save and independent reopen.

Run in the benchmark environment with ngspice on PATH. The optional receipt
is archived by digest. Only the controller can attest the editor session.
"""

import argparse
import csv
import json
import subprocess
from pathlib import Path

import numpy as np

if __package__:
    from . import lceda_coupon_sim as model
    from . import lceda_ladder, lceda_microstrip, lceda_native_si
    from . import lceda_native_sim_geometry as geometry
else:
    import lceda_coupon_sim as model
    import lceda_ladder
    import lceda_microstrip
    import lceda_native_si
    import lceda_native_sim_geometry as geometry

# Legacy sensitivity case only. R235 is labelled 1 kΩ but its part number
# specifies 10 kΩ. Do not treat the 11 kΩ divider as a verified load.
LOAD = dict(sourceOhm=.01, sourceH=1e-9, dividerOhm=11000)
METHODS = ("fem", "fd16", "fd32")
SIGNALS = {geometry.XA: "xa", geometry.P: "out0p", geometry.N: "out0n"}
FS = np.linspace(1e6, 5e9, 101)
FP = np.r_[0., np.geomspace(1e4, 3e7, 121)]


def impedance(z, y, edges, ports, freq, load):
    """Reduce a transmission-line tree towards the R2.1 observation point."""
    source, divider, probe = ports
    links = [[] for _ in range(len(edges) + 1)]
    for a, b, length in edges:
        links[a].append((b, length))
        links[b].append((a, length))

    def admittance(node, parent):
        value = 0
        if node == source:
            value += 1 / (load["sourceOhm"] + 2j * np.pi * freq * load["sourceH"])
        if node == divider:
            value += 1 / load["dividerOhm"]
        for other, length in links[node]:
            if other == parent:
                continue
            child = admittance(other, node)
            if freq:
                zc = np.sqrt(z / y)
                t = np.tanh(np.sqrt(z * y) * length)
                value += (child + t / zc) / (1 + child * zc * t)
            else:
                value += child / (1 + child * z * length)
        return value

    return 1 / admittance(probe, None)


def fields(stack, width):
    params = {k: stack[k] for k in ("height_mm", "thickness_mm", "dk", "mask_mm", "mask_dk")}
    grids = {method: [lceda_microstrip.solve(width, **params, method=method, fine=fine) for fine in (False, True)]
             for method in ("fem", "fd")}
    metrics = ("Z_ohm", "delay_ps_mm", "C_F_m", "L_H_m")
    change = max(model.relative(a[k], b[k]) for a, b in grids.values() for k in metrics)
    error = {k: model.relative(grids["fd"][1][k], grids["fem"][1][k]) for k in metrics}
    return dict(widthMm=width, **grids, meshChange=change, relative=error, passed=change <= .03 and max(error.values()) <= .05)


def sweep(route, stack, grids, label, out):
    pdn = label == "vin"
    freqs = FP if pdn else FS
    line = dict(stack, width_mm=route["widthMm"])
    edges, ports = route["edgesM"], route["ports"]
    results = []
    for method, sections in zip(METHODS, (0, 16, 32), strict=True):
        field = grids["fd" if sections else "fem"][1]
        values = []
        for i, f in enumerate(freqs):
            z, y = model.series_shunt(line, field, f)
            if sections:
                folder = out / method / f"{label}-{i}"
                value = lceda_ladder.solve(z, y, edges, ports, f, LOAD if pdn else None, sections, folder)
            elif pdn:
                value = impedance(z, y, edges, ports, f, LOAD)
            else:
                value = model.channel(z, y, route["lengthMm"] / 1000, 50)
            values.append(value)
        results.append(values)
        if not pdn:
            with (out / f"{label}-{method}.s2p").open("x") as stream:
                stream.write(f"! 1 {route['pins'][0]}  2 {route['pins'][1]}  reference GND\n# Hz S RI R 50\n")
                for f, row in zip(freqs, values, strict=True):
                    stream.write(f"{f:.15g} " + " ".join(f"{v.real:.15g} {v.imag:.15g}" for v in row) + "\n")
    return np.array(results)


def results(routes, grids, pdn, signals):
    checks, values = {}, {}
    for name, si in signals.items():
        exact = model.compare(FP, si[[0, 2]], pdn[[0, 2]])
        refinement = model.compare(FP, si[1:], pdn[1:])
        checks[name] = dict(crossCheck=exact, refinement=refinement, passed=exact["passed"] and refinement["passed"]
                            and max(v for k, v in refinement.items() if k != "passed") <= .03)
    for index, method in ((0, "fem"), (2, "fd")):
        sample = {}
        for name, si in signals.items():
            route = routes[name]
            field = grids[route["widthMm"]][method][1]
            sample[name] = dict(impedanceOhm=field["Z_ohm"], delayPs=field["delay_ps_mm"] * route["lengthMm"],
                                il5GHzDb=float(-20 * np.log10(abs(si[index, -1, 1]))),
                                maxAbsS11=float(np.abs(si[index, :, 0]).max()))
        sample["isolatedSkewPs"] = abs(sample[geometry.P]["delayPs"] - sample[geometry.N]["delayPs"])
        peak = int(np.argmax(abs(pdn[index, 1:]))) + 1
        sample[geometry.VIN] = dict(dcOhm=float(pdn[index, 0].real), peakOhm=float(abs(pdn[index, peak])),
                                    peakHz=float(FP[peak]), bandEdge=peak in (1, len(FP)-1))
        values[METHODS[index]] = sample
    return dict(values=values, checks=checks, numericalAgreement=all(v["passed"] for v in [*grids.values(), *checks.values()]))


def simulate(args):
    paths = {k: getattr(args, k) for k in ("saved", "reopened", "kicad", "receipt") if getattr(args, k)}
    hashes = {k: model.digest(p) for k, p in paths.items()}
    model.require(hashes["kicad"] == geometry.BOARD, "wrong RFSoC DFE board")
    stack, routes, board = geometry.extract(args.saved.read_text(), model.read(args.reopened))
    out = args.out
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    grids = {width: fields(stack, width) for width in sorted({r["widthMm"] for r in routes.values()})}

    def run(name, label):
        route = routes[name]
        return sweep(route, stack, grids[route["widthMm"]], label, out)

    pdn = run(geometry.VIN, "vin")
    signals = {name: run(name, label) for name, label in SIGNALS.items()}
    report = results(routes, grids, pdn, signals)
    report["parallelOut0"] = lceda_native_si.odd_sections(routes[geometry.P], routes[geometry.N], stack)
    report["numericalAgreement"] &= all(row["passed"] for row in report["parallelOut0"])
    with (out / "pdn.csv").open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["frequency_Hz", *[n+"_"+k+"_ohm" for n in METHODS for k in ("re", "im")]])
        for f, row in zip(FP, pdn.T, strict=True):
            writer.writerow([f, *[x for v in row for x in (v.real, v.imag)]])
    model.require(hashes == {k: model.digest(p) for k, p in paths.items()}, "evidence changed during solve")
    print(json.dumps(report, allow_nan=False))
    report.update(
        board=board, evidence=hashes, stack=stack, grids=grids, routes=routes, termination=LOAD,
        assumptions=[
            "Isolated 50 ohm S2P ports at track endpoints. No driver, coupling, bend, package or pad models.",
            "OUT0 local odd mode only on parallel spans at pitch <1.5 mm. No mixed-mode channel model.",
            "VIN_12V from J12.2 to R2.1. Test supply impedance, hypothetical 11 kohm divider, open U42.7 input.",
            "R235 conflicts: label 1 kohm, part description 10 kohm. Excluded from verified loads.",
            "Smooth copper at 20 C. Missing mask Dk/Df assumed 3.5/0.02.",
            "Uniform L2 ground approximation, including projected cutouts. No 3D return or connector model.",
            "Numerical agreement compares the solvers only. No product targets or editor acceptance are inferred.",
        ],
        ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
        programs={p.name: model.digest(p) for p in [Path(__file__), *(Path(m.__file__) for m in
                  (model, geometry, geometry.native, lceda_ladder, lceda_microstrip, lceda_native_si, lceda_native_si.fem))]},
        outputs={str(p.relative_to(out)): model.digest(p) for p in out.rglob("*") if p.is_file()})
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    return 0 if report["numericalAgreement"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("saved", "reopened", "out"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--kicad", type=Path, default=Path("runs/lceda/benchmarks/rfsoc/bpm_dfe.kicad_pcb"))
    parser.add_argument("--receipt", type=Path, help="Optional controller receipt to bind by SHA-256")
    raise SystemExit(simulate(parser.parse_args()))
