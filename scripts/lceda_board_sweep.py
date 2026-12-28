"""Inventory named LCEDA nets and cross-check eligible planar SI and PDN paths.

Use the benchmark Python with ngspice on PATH. A reopened snapshot supplies
the independent editor geometry. The controller owns session and save proof.
"""

import argparse
import json
import re
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

if __package__:
    from . import lceda_board_sweep_circuits as circuit
    from . import lceda_board_sweep_fields as field
    from . import lceda_board_sweep_geometry as geometry
    from .lceda_coupon_sim import digest, read, require
else:
    import lceda_board_sweep_circuits as circuit
    import lceda_board_sweep_fields as field
    import lceda_board_sweep_geometry as geometry
    from lceda_coupon_sim import digest, read, require

POWER = re.compile(r"^(?:VCC|VIN|VTT|VDD|VREF|ADC_AVCC|DAC_AVCC|DAC_AVTT|LTM[0-9]+_VOUT)(?:_|\d|$)", re.I)


def solve_fields(data, stack, order, pours):
    profiles = {k: None if k in (1, 2) and k+4 not in stack else field.section(stack, order, k)
                for k in order[::2]}
    keys = sorted({(l["layer"], l["widthMil"]) for net in data.values() for l in net["lines"] if profiles[l["layer"]]})
    # A common section on several layers only needs one pair of field solves.
    jobs = {(i, w): (tuple(sorted(profiles[i].items())), w*geometry.MIL) for i, w in keys}
    with ProcessPoolExecutor(max_workers=3) as pool:
        tasks = {job: pool.submit(field.fields, (dict(job[0]), job[1])) for job in dict.fromkeys(jobs.values())}
        areas = geometry.references(data, order, pours)
        grids = {key: tasks[job].result() for key, job in jobs.items()}
    return profiles, grids, areas


def paths(net, power):
    links, pins = geometry.graph(net)
    if power:
        candidates = [(ports, path, []) for ports, path in geometry.branches(net, links, pins)]
        return candidates, None if candidates else "no simple pin leg on a layer without a same-net pour"
    if net["pours"]:
        return [], "same-net pours"
    if len(pins) < 2 or len(pins) != len(net["pads"]) or len(set(pins.values())) != len(pins):
        return [], "ambiguous or missing pad contact"
    first, second = sorted(pins)[:2]
    tree = geometry.route(links, pins[first], pins[second])
    if not tree:
        return [], "not a connected endpoint tree"
    return [((first, second), *tree)], None


def inspect_net(name, net, grids):
    lines = net["lines"]
    role = "reference" if name == "GND" else "supply" if POWER.match(name.split("/")[-1]) else "signal"
    summary = dict(role=role, pads=len(net["pads"]), vias=len(net["vias"]), pours=len(net["pours"]), ratlines=net["ratlines"],
                   lines=len(lines), lengthMm=sum(l["lengthMm"] for l in lines), sectionMm=0., layers={}, models=[])
    summary["duplicateMm"] = sum(l["lengthMm"] for l in lines if "coincidentWith" in l)
    summary["joinedEnds"] = sum(a != b for l in lines if "nodesMil" in l for a, b in zip(l["xyMil"], l["nodesMil"]))
    for line in lines:
        layer, width = line["layer"], line["widthMil"]
        group = summary["layers"].setdefault(layer, dict(lengthMm=0., references={}, widthsMil=[]))
        if width not in group["widthsMil"]:
            group["widthsMil"].append(width)
        group["lengthMm"] += line["lengthMm"]
        if (layer, width) in grids:
            summary["sectionMm"] += line["lengthMm"]
        for k, result in line["adjacent"].items():
            coverage = group["references"].setdefault(k, dict(coveredMm=0., gapMm=0., unknownMm=0., longestSegmentGapMm=0.))
            if result is None:
                coverage["unknownMm"] += line["lengthMm"]
            else:
                coverage["coveredMm"] += max(0., line["lengthMm"] - result["gapMm"])
                coverage["gapMm"] += result["gapMm"]
                coverage["longestSegmentGapMm"] = max(coverage["longestSegmentGapMm"], result["longestGapMm"])
    if not lines or role == "reference":
        summary["excluded"] = "no line copper" if not lines else "ground reference"
        return summary, []
    if net["ratlines"]:
        summary["excluded"] = "open ratlines"
        return summary, []
    if any((l["layer"], l["widthMil"]) not in grids for l in lines):
        summary["excluded"] = "unavailable material or unsupported dielectric loss"
        return summary, []
    selected, reason = paths(net, role == "supply")
    if reason:
        summary["excluded"] = reason
    return summary, selected


def sweep(candidate, params, grids, power, curve_id, curves, out, spice_check):
    ports, main, off = candidate
    path, branches = circuit.compact(main, off)
    args = path, branches, params, power
    curves[curve_id] = np.array([circuit.distributed(*args), circuit.nodal(*args, False), circuit.nodal(*args, True)])
    values = curves[curve_id]
    result = circuit.check(values, power)
    result.update(ports=ports, curve=curve_id, main=[l["id"] for a, b, l in main], open=[l["id"] for a, b, l in off],
                  mainMm=sum(l["lengthMm"] for a, b, l in main), openMm=sum(l["lengthMm"] for a, b, l in off))
    for method in ("fem", "fd"):
        result[method]["planarDelayPs"] = sum(grids[key][method][-1]["delay_ps_mm"]*length*1000 for a, b, key, length in path)
    if spice_check:
        indices = (0, 1+int(np.argmax(abs(values[-1, 1:])))) if power else (int(np.argmax(abs(values[-1, :, 0]))), len(circuit.FS)-1)
        checks = {}
        for i in sorted(set(indices)):
            spice = circuit.spice(*args, i, out / "ngspice" / f"{curve_id}-{i}")
            checks[i] = float(np.max(abs(spice-values[-1, i])))
        result.update(ngspiceMaxAbsByIndex=checks)
        result["numericalAgreement"] &= max(checks.values()) <= 1e-6
    return result


def analyze(data, profiles, grids, out):
    params = [circuit.parameters(grids, profiles, power) for power in (False, True)]
    nets, curves, results = {}, {}, []
    for i, (name, net) in enumerate(data.items()):
        summary, selected = inspect_net(name, net, grids)
        nets[name] = summary
        power = summary["role"] == "supply"
        selected.sort(key=lambda candidate: -sum(l["lengthMm"] for a, b, l in candidate[1]))
        for j, candidate in enumerate(selected):
            spice_check = j == 0 if power else "SSMP" in name.upper()
            result = sweep(candidate, params[power], grids, power, f"net{i}_{j}", curves, out, spice_check)
            summary["models"].append(result)
            results.append(result)
        summary["circuitMm"] = sum(m["mainMm"] + m["openMm"] for m in summary["models"])
        summary["unmodeledCircuitMm"] = max(0., summary["lengthMm"] - summary["duplicateMm"] - summary["circuitMm"])
    stats = dict(namedNets=len(nets), layersAndWidths=len(grids), lines=sum(n["lines"] for n in nets.values()),
                 roles=Counter(n["role"] for n in nets.values()), excluded=Counter(n["excluded"] for n in nets.values() if "excluded" in n),
                 signalNets=sum(bool(n["models"]) for n in nets.values() if n["role"] == "signal"),
                 powerNets=sum(bool(n["models"]) for n in nets.values() if n["role"] == "supply"),
                 powerBranches=sum(len(n["models"]) for n in nets.values() if n["role"] == "supply"),
                 ngspicePoints=sum(len(m.get("ngspiceMaxAbsByIndex", {})) for m in results),
                 disagreements=[m["curve"] for m in results if not m["numericalAgreement"]])
    stats["lengths"] = {key: sum(net[key] for net in nets.values()) for key in
                        ("lengthMm", "sectionMm", "duplicateMm", "circuitMm", "unmodeledCircuitMm")}
    stats["worst"] = {}
    for key in ("maxAbsComplexS", "nrmse", "relativeDc", "refinement"):
        worst = max(((m[key], name, m["curve"]) for name, net in nets.items() for m in net["models"] if key in m), default=None)
        stats["worst"][key] = dict(value=worst[0], net=worst[1], curve=worst[2]) if worst else None
    stats["maxFieldRelative"] = max((max(g["relative"].values()) for g in grids.values()), default=None)
    stats["maxFieldRefinement"] = max((g["meshChange"] for g in grids.values()), default=None)
    stats["maxSpiceAbs"] = max((x for m in results for x in m.get("ngspiceMaxAbsByIndex", {}).values()), default=None)
    stats["numericalAgreement"] = bool(results and all(g["passed"] for g in grids.values()) and not stats["disagreements"])
    np.savez_compressed(out / "curves.npz", signalHz=circuit.FS, pdnHz=circuit.FP, **curves)
    return dict(summary=stats, nets=nets, profiles=profiles, sections=[dict(layer=k, widthMil=w, **g) for (k, w), g in grids.items()])


def simulate(saved, reopened, out):
    def hashes():
        return dict(saved=digest(saved), reopened=digest(reopened))

    source = hashes()
    programs = {p.name: digest(p) for p in [Path(__file__), Path(__file__).with_name("lceda_native_sim_geometry.py"),
                Path(__file__).with_name("lceda_native_short_routes.py"), *(Path(m.__file__) for m in
                (geometry, geometry.native, geometry.readback, circuit, field, field.native, field.native.model, field.native.lceda_microstrip))]}
    data, stack, order, pours, proof = geometry.extract(saved.read_text(), read(reopened))
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    print("Matched saved and reopened copper", flush=True)
    profiles, grids, proof["groundMm2"] = solve_fields(data, stack, order, pours)
    (out / "segments.json").write_text(json.dumps(data, allow_nan=False))
    print(f"Projected ground fills and solved {len(grids)} layer/width combinations", flush=True)
    report = analyze(data, profiles, grids, out)
    require(source == hashes(), "input changed during solve")
    report.update(evidence=source, board=proof, stack=stack, layerOrder=order, productAcceptance=None,
        assumptions=[
            "Editor mil. Named ground is GND. Supply roles use the reported name pattern on the last path element.",
            "Each width uses ideal adjacent planes. Per-side full-width fill gaps and unknowns are geometric only.",
            "Reference lengths use each actual side separately. Different sides can overlap. Gaps are in filled copper only.",
            "SMD polygon drills follow disk footprint definitions. Conflicting getter values are recorded separately.",
            "No 3D return, coupling, via barrel, package, connector, bend, etch or thermal model.",
            "Exact overlapping records count once in circuits. Only coincident export endpoints with overlapping copper caps may join.",
            "Via centres and pad contacts are ideal nodes. Pad polygons set port locations, with no planar length inside the land added.",
            "Smooth copper at 20 C, rho 1.724e-8 ohm m. Approximate spreading return strip on one side for conductor loss.",
            "Missing mask Dk and Df assumed 3.5 and 0.02. Inner dielectric interface at trace bottom.",
            "50 ohm single-ended S11,S21,S12,S22 at the lexicographically first two pins. Remaining branches are open.",
            "PDN unit-current test from pin to ideal short at a via or pad. Each isolated leg omits all other conductors and loads.",
            "ngspice checks SSMP at worst sampled reflection and 5 GHz, and each longest selected supply leg at DC and peak.",
            "Missing VRM, decoupling, switching loads, product port assignments, budgets and measured reference curves.",
            "Numerical checks apply only to solved models. The controller separately verifies session identity and copper protection."
        ],
        supplyPattern=POWER.pattern, curveRows=["FEM distributed", "FD pi coarse", "FD pi fine"],
        tolerances=dict(fieldRelative=.05, fieldRefinement=.03, maxAbsS=.02, pdnNrmse=.02, dcRelative=.02,
                        circuitRefinement=.01, spiceAbs=1e-6),
        ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
        programs=programs,
        outputs={str(p.relative_to(out)): digest(p) for p in out.rglob("*") if p.is_file()})
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report["summary"]))
    return 0 if report["summary"]["numericalAgreement"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    raise SystemExit(simulate(**vars(parser.parse_args())))
