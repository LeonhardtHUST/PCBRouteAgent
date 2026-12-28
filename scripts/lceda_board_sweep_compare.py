"""Compare saved sweep directories at common terminals, frequency grids and model settings."""

import argparse
import json
import re
from pathlib import Path

import numpy as np

if __package__:
    from . import lceda_board_sweep_circuits as circuit
    from .lceda_coupon_sim import digest, read, require
else:
    import lceda_board_sweep_circuits as circuit
    from lceda_coupon_sim import digest, read, require


def spice_errors(folder, report, model, branch, fine):
    for index in model.get("ngspiceMaxAbsByIndex", {}):
        require(re.fullmatch(r"net[0-9]+_[0-9]+", model["curve"]) and index.isdecimal() and int(index) < len(fine),
                "invalid sample reference")
        path = f"ngspice/{model['curve']}-{index}/result.dat"
        require(digest(folder / path) == report["outputs"][path], "changed ngspice data")
        row = np.loadtxt(folder / path)
        hz = (circuit.FP if branch else circuit.FS)[int(index)]
        columns = (3 if hz else 2) if branch else 9
        require(row.shape == (columns,) and np.isclose(row[0], hz, rtol=1e-12, atol=0),
                "wrong ngspice frequency or data columns")
        measured = complex(*row[1:]) if branch else row[1::2] + 1j*row[2::2]
        error = float(np.max(abs(measured-fine[int(index)])))
        require(error <= report["tolerances"]["spiceAbs"], "ngspice and fine grid disagree")
        yield error


def load(folder):
    report = read(folder / "report.json")
    require(report["summary"]["numericalAgreement"] and all(g["passed"] for g in report["sections"]),
            "unverified numerical model")
    for filename in ("curves.npz", "segments.json"):
        require(digest(folder / filename) == report["outputs"][filename], "changed " + filename)
    data = read(folder / "segments.json")
    models = {}
    checks = dict(maxSingularValue=None, maxReciprocityError=None, ngspicePoints=0, maxNgspiceAbs=None)
    require(data.keys() == report["nets"].keys(), "inconsistent inventory")
    with np.load(folder / "curves.npz", allow_pickle=False) as raw:
        require(np.array_equal(raw["signalHz"], circuit.FS) and np.array_equal(raw["pdnHz"], circuit.FP), "frequency grid mismatch")
        for name, net in report["nets"].items():
            branch = net["role"] == "supply"
            shape = (3, len(circuit.FP)) if branch else (3, len(circuit.FS), 4)
            terminals = {p["pin"]: p["PrimitiveId"] for p in data[name]["pads"]}
            terminals.update({v["PrimitiveId"]: v["PrimitiveId"] for v in data[name]["vias"]})
            lengths = {l["id"]: l["lengthMm"] for l in data[name]["lines"]}
            for model in net["models"]:
                ports = tuple(model["ports"])
                key = name, net["role"], ports
                require(len(ports) == 2 and len(set(ports)) == 2 and key not in models and set(ports) <= terminals.keys(),
                        "unknown or ambiguous ports")
                for group in ("main", "open"):
                    require(sum(lengths[i] for i in model[group]) == model[group+"Mm"], "inconsistent path length")
                values = raw[model["curve"]]
                require(values.shape == shape and model["numericalAgreement"], "invalid model")
                metrics = circuit.check(values, branch)
                require(metrics["numericalAgreement"] and all(np.isclose(model[m][k], v, atol=1e-12, rtol=1e-12)
                        for m in ("fem", "fd") for k, v in metrics[m].items()), "curves and summary disagree")
                if not branch:
                    svd = np.linalg.svd(values.reshape(-1, 2, 2), compute_uv=False).max()
                    rec = np.max(abs(values[:, :, 1]-values[:, :, 2]))
                    require(svd <= 1.000001 and rec <= 1e-8, "nonpassive or nonreciprocal two-port")
                    checks["maxSingularValue"] = max(checks["maxSingularValue"] or 0., float(svd))
                    checks["maxReciprocityError"] = max(checks["maxReciprocityError"] or 0., float(rec))
                for error in spice_errors(folder, report, model, branch, values[-1]):
                    checks["ngspicePoints"] += 1
                    checks["maxNgspiceAbs"] = max(checks["maxNgspiceAbs"] or 0., error)
                models[key] = tuple(terminals[p] for p in ports), model, values
        ids = [m["curve"] for _, m, _ in models.values()]
        require(len(ids) == len(set(ids)) and set(raw.files) == {"signalHz", "pdnHz", *ids}, "incomplete curves")
    require(checks["ngspicePoints"] == report["summary"].get("ngspicePoints", 0), "missing ngspice samples")
    return report, models, checks


def compare(before, after):
    a, left, first_checks = load(before)
    b, right, last_checks = load(after)
    require(a["board"]["pcb"] == b["board"]["pcb"], "different PCB identity")
    for key in ("stack", "layerOrder", "profiles", "supplyPattern", "curveRows", "tolerances", "assumptions"):
        require(a[key] == b[key], "changed " + key)
    for filename in ("lceda_board_sweep_fields.py", "lceda_board_sweep_circuits.py", "lceda_coupon_sim.py",
                     "lceda_microstrip.py", "lceda_native_sim.py", "lceda_shared_geometry.py",
                     "lceda_board_sweep_geometry.py", "lceda_board_sweep.py"):
        require(a["programs"][filename] == b["programs"][filename] == digest(Path(__file__).with_name(filename)),
                "changed solver " + filename)
    common = left.keys() & right.keys()
    require(common, "no common ports")
    rows = []
    for key in sorted(common):
        name, role, ports = key
        p0, first, x = left[key]
        p1, last, y = right[key]
        require(p0 == p1, "changed terminal identity")
        delta = abs(y[[0, 2]] - x[[0, 2]])
        step = np.unravel_index(np.argmax(delta), delta.shape)
        power = role == "supply"
        rows.append(dict(net=name, role=role, ports=ports,
                         maxAbsComplexDelta=float(delta[step]), deltaUnit="ohm" if power else "dimensionless",
                         frequencyHz=(circuit.FP if power else circuit.FS)[step[1]],
                         solver=("fem", "fd")[step[0]], parameter="Z" if power else ("S11", "S21", "S12", "S22")[step[2]],
                         before={k: first[k] for k in ("curve", "mainMm", "openMm", "fem", "fd")},
                         after={k: last[k] for k in ("curve", "mainMm", "openMm", "fem", "fd")}))
    changed = {name: dict(before=a["nets"][name]["layers"], after=b["nets"][name]["layers"])
               for name in sorted(a["nets"].keys() & b["nets"].keys())
               if a["nets"][name]["layers"] != b["nets"][name]["layers"]}
    return dict(before=dict(report=digest(before / "report.json"), checks=first_checks, **a["evidence"]),
                after=dict(report=digest(after / "report.json"), checks=last_checks, **b["evidence"]),
                summary=dict(matchedSignalNets=sum(r["role"] == "signal" for r in rows),
                             matchedPowerBranches=sum(r["role"] == "supply" for r in rows), changedLayerSummaries=len(changed),
                             onlyBefore=len(left)-len(common), onlyAfter=len(right)-len(common)),
                onlyBefore=sorted(left.keys()-common), onlyAfter=sorted(right.keys()-common),
                layerChanges=changed, models=rows, productAcceptance=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.before, args.after)
    with args.out.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps(result["summary"]))
