"""Solve the reopened coupon. All ports are de-embedded at pad centres."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import subprocess
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.constants import mu_0

if __package__:
    from . import lceda_ladder
    from .lceda_microstrip import solve
else:
    import lceda_ladder
    from lceda_microstrip import solve


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def series_shunt(stack, field, freq):
    """Smooth copper with finite thickness and a spreading return strip."""
    w, h, t = (stack[k] * .001 for k in ("width_mm", "height_mm", "thickness_mm"))
    rho = stack["rho"]
    ground = stack["ground_mm"] * .001
    if not freq:
        return rho / t / w + rho / ground / (w + 2 * h), 0
    omega = 2 * np.pi * freq
    k = np.sqrt(1j * omega * mu_0 / rho)
    resistance = rho * k * (1 / (w * np.tanh(k * t)) + 1 / ((w + 2 * h) * np.tanh(k * ground)))
    loss = field["filling"] * stack["df"] + field["mask_filling"] * stack["mask_df"]
    return resistance + 1j * omega * field["L_H_m"], omega * field["C_F_m"] * (loss + 1j)


def channel(z, y, length, ref):
    """Uniform line, both ends referred to the declared real port impedance."""
    g, zc = np.sqrt(z * y) * length, np.sqrt(z / y)
    a, b, c = np.cosh(g), zc * np.sinh(g) / ref, np.sinh(g) * ref / zc
    return np.array([b - c, 2, 2, b - c]) / (2 * a + b + c)


def driving_point(z, y, edges, ports, freq, load):
    # The plane is the reference node. Stamp exact distributed two-ports.
    size = max(max(i, j) for i, j, _ in edges) + 1
    m = np.zeros((size, size), dtype=complex)
    for a, b, length in edges:
        if freq:
            g, zc = np.sqrt(z * y) * length, np.sqrt(z / y)
            diag, off = 1 / (zc * np.tanh(g)), -1 / (zc * np.sinh(g))
        else:
            diag, off = 1 / (z * length), -1 / (z * length)
        m[a, a] += diag
        m[b, b] += diag
        m[a, b] += off
        m[b, a] += off
    src, cap, probe = ports
    s = 2j * np.pi * freq
    m[src, src] += 1 / (load["sourceOhm"] + s * load["sourceH"])
    if freq:
        m[cap, cap] += 1 / (load["esrOhm"] + s * load["eslH"] + 1 / (s * load["capF"]))
    current = np.zeros(size)
    current[probe] = 1
    return np.linalg.solve(m, current)[probe]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def physical(source):
    active, layers = False, {}
    for raw in source.splitlines():
        head, body = raw.removesuffix("|").split("||", 1)
        header = json.loads(head)
        if header["type"] == "DOCHEAD":
            active = json.loads(body)["docType"] == "PCB"
        if active and header["type"] == "LAYER_PHYS" and body:
            key = json.loads(header["id"])[1]
            require(key not in layers, "duplicate stack record")
            layers[key] = json.loads(body)
    return layers


def verify(args):
    run = args.run.resolve()
    command = [args.agent_python.absolute(), "-I", "-B", "-m"]
    host = json.loads(subprocess.check_output(command + [
        "route_agent.integrations.lceda.host", "--run", run,
        "--source", args.source, "--controller", args.controller,
        "--collector", args.collector, "--python", args.controller_python]))
    recomputed = json.loads(subprocess.check_output(command + [
        "route_agent.integrations.lceda.cli", "verify-plan",
        run / "agent/request.json", "--run", run / "agent"]))
    require(host["status"] == "verified" and host["independentReopen"] and host["fullBoardConnected"]
            and not host["reopened"]["drc"] and recomputed["status"] == "recomputed"
            and host["run"] == recomputed["runId"] == run.name, "incomplete controller or plan evidence")
    return host


def write_s2p(path, f, values):
    with path.open("x") as stream:
        stream.write("! 1 R1-2  2 D2-1  reference GND\n# Hz S RI R 50\n")
        for hz, row in zip(f, values, strict=True):
            stream.write(f"{hz:.15g} " + " ".join(f"{v.real:.15g} {v.imag:.15g}" for v in row) + "\n")


def relative(value, reference):
    return float(abs(value / reference - 1))


def compare(f, si, pdn):
    require(np.isfinite(f).all() and np.isfinite(pdn).all(), "invalid samples")
    require(si.shape == (2, 101, 4) and pdn.shape == (2, len(f)) and len(f) == 122 and f[0] == 0
            and np.all(np.diff(f) > 0) and np.isfinite(si).all(),
            "missing frequency or port values")
    require(np.all(np.abs(si[:, :, 1]) > 0) and np.all(pdn.real > 0)
            and np.all(pdn[:, 0].imag == 0), "invalid transmission, passivity or DC")
    require(np.max(np.linalg.svd(si.reshape(2, 101, 2, 2), compute_uv=False)) < 1.000001
            and np.allclose(si[:, :, 1], si[:, :, 2], atol=1e-8), "nonpassive or nonreciprocal channel")
    loss = -20 * np.log10(np.abs(si[:, :, 1]))
    require(np.isfinite(loss).all(), "invalid insertion loss")
    mag = np.abs(pdn[:, 1:])
    peak = np.argmax(mag, axis=1)
    result = dict(maxComplexDelta=float(np.max(np.abs(si[0]-si[1]))),
                  maxILDeltaDb=float(np.max(np.abs(loss[0]-loss[1]))),
                  dcRelative=relative(pdn[1, 0], pdn[0, 0]),
                  pdnNRMSE=float(np.linalg.norm(pdn[1, 1:] - pdn[0, 1:]) / np.linalg.norm(pdn[0, 1:])),
                  peakRelative=relative(mag[1].max(), mag[0].max()),
                  peakFrequencyRelative=relative(f[peak[1]+1], f[peak[0]+1]))
    result["passed"] = all(result[k] <= v for k, v in dict(
        maxComplexDelta=.05, maxILDeltaDb=.5, dcRelative=.05, pdnNRMSE=.1, peakRelative=.1,
        peakFrequencyRelative=.05).items())
    return result


def coupon_widths(geometry, intent, traces):
    """Bind reopened widths to the frozen power default and single signal calibration."""
    calibration = intent["LED_X"].get("impedanceCalibration")
    widths = dict(LED_X=.254, V_LED=.254)
    if calibration is not None:
        row, = calibration
        require(row["layer"] == 1 and row["referenceLayer"] == 15
                and relative(row["impedanceOhm"], 50) <= .05, "unsupported coupon calibration")
        widths.update(LED_X=row["widthMm"], V_LED=geometry["rules"]["track_width_mm"])
    require({line["Net"] for line in traces} == widths.keys()
            and all(line["Layer"] == 1 and math.isclose(line["LineWidth"] * .0254, widths[line["Net"]],
                                                       rel_tol=0, abs_tol=1e-9) for line in traces),
            "reopened coupon width or layer mismatch")
    return widths


def extract(run, host):
    req = read(run / "request.json")
    saved = run / "project" / req["board"]
    reopened = read(run / "reopened.json")
    geom = read(run / "agent/conversion/baseline/board.geometry.json")
    require(host["savedDigest"] == digest(saved) and host["copperLayers"] == 20, "wrong saved board")
    intent = req["electricalIntent"]["nets"]
    score = host["layoutScore"]["perNet"]
    require(set(intent) == set(score) == {"LED_X", "V_LED"} and intent["LED_X"]["impedanceOhm"] == 50
            and all(s["referenceNet"] == "GND" and s["referenceLayers"] == [15] for s in intent.values())
            and all(s["uncoveredMm"] == s["vias"] == 0 for s in score.values()), "invalid coupon routing")
    stack = physical(saved.read_text())
    require(stack == physical((run / "original.epcb2").read_text()), "changed physical stack")
    live = physical(reopened["source"])
    for i, row in stack.items():
        actual = live[i]
        require(row["zIndex"] == actual["zIndex"]
                and abs(row["thickness"] - actual["thickness"]) <= .00050001
                and all((row.get(k) or 0) == (actual.get(k) or 0) for k in ("permittivity", "lossTangent")),
                "reopened materials or layer order changed")
    require([r["id"] for r in geom["stackup"][:3]] == [1, 361, 15], "wrong reference stack")
    state = reopened["state"]
    require(len(state["Via"]) == 2 and all(v["Net"] == "GND" and v["ViaType"] == 0 for v in state["Via"]),
            "missing return vias")
    strips = [l for l in state["Line"] if l["Layer"] == 15]
    require(len(strips) == 5 and {l["StartY"] for l in strips} == {145, 185, 225, 265, 305}
            and all(l["Net"] == "GND" and l["StartY"] == l["EndY"] and l["StartX"] == 120
                    and l["EndX"] == 1480 and l["LineWidth"] == 98 for l in strips), "reference web mismatch")
    traces = [l for l in state["Line"] if l["Net"] in score]
    require(len(traces) == host["linesAdded"], "trace mismatch")
    widths = coupon_widths(geom, intent, traces)
    networks = {}
    for net, pins in (("LED_X", ("R1.2", "D2.1")), ("V_LED", ("D1.2", "C1.1", "R1.1"))):
        require(sum(l["Net"] == net for l in traces) == host["perNet"][net]["linesAdded"], "net trace count")
        nodes, edges = {}, []
        for line in traces:
            if line["Net"] != net:
                continue
            a, b = [(round(line[k+"X"], 4), round(line[k+"Y"], 4)) for k in ("Start", "End")]
            edges.append((nodes.setdefault(a, len(nodes)), nodes.setdefault(b, len(nodes)),
                          math.dist(a, b) * .0000254))
        require(len(nodes) == len(edges)+1 and math.isclose(sum(e[2] for e in edges)*1000, score[net]["lengthMm"],
                                                          abs_tol=.00001), "route tree mismatch")
        ports = []
        for pin in pins:
            pad, = [p for p in geom["pads"] if p["reference"]+"."+p["number"] == pin and p["net"] == net]
            observed, = [p for p in state["Pad"] if p["PrimitiveId"] == pad["component"] + pad["id"]
                         and p["Net"] == net and p["Layer"] == 1]
            point = (pad["x"] / .0254, -pad["y"] / .0254)
            require(math.dist(point, (observed["X"], observed["Y"])) < .072, "pad getter drift")
            port, = [n for xy, n in nodes.items() if math.dist(xy, point) < .001]
            ports.append(port)
        require(len(set(ports)) == len(ports), "coincident ports")
        networks[net] = dict(edges=edges, ports=tuple(ports), pins=pins, width_mm=widths[net])
    params = dict(width_mm=widths["LED_X"], thickness_mm=.0254*stack[1]["thickness"], height_mm=.0254*stack[361]["thickness"],
                  dk=stack[361]["permittivity"], mask_mm=.0254*stack[5]["thickness"], mask_dk=stack[5]["permittivity"])
    loss = dict(**params, rho=intent["V_LED"]["resistivityOhmM"], df=stack[361]["lossTangent"],
                mask_df=stack[5]["lossTangent"], ground_mm=.0254*stack[15]["thickness"])
    return params, loss, networks, intent


@lru_cache(maxsize=64, typed=True)
def _section_fields(**params):
    """Only the uniform cross section is reusable across circuit topologies."""
    return {method: [solve(**params, method=method, fine=fine) for fine in (False, True)]
            for method in ("fem", "fd")}


def _section_check(fields):
    mesh = max(relative(pair[1][k], pair[0][k]) for pair in fields.values()
               for k in ("Z_ohm", "delay_ps_mm", "C_F_m", "L_H_m"))
    fem, fd = fields["fem"][1], fields["fd"][1]
    return dict(fieldMeshChange=mesh, impedanceRelative=relative(fem["Z_ohm"], fd["Z_ohm"]),
                delayRelative=relative(fem["delay_ps_mm"], fd["delay_ps_mm"]))


def solve_networks(out, params, loss, networks, intent, *, widths_mm=None):
    """Run both models with one uniform width per net on the reviewed stack."""
    require(set(networks) == {"LED_X", "V_LED"} and all(loss.get(k) == v for k, v in params.items()),
            "different coupon nets or stack")
    if widths_mm is None:
        widths_mm = {name: params["width_mm"] for name in networks}
    require(isinstance(widths_mm, dict) and widths_mm.keys() == networks.keys()
            and all(type(w) in (int, float) and math.isfinite(w) and w > 0 for w in widths_mm.values()),
            "expected a positive width in mm for each coupon net")
    sections = {name: dict(loss, width_mm=w) for name, w in widths_mm.items()}
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Explicit lab terminations. This does not characterize the original LED board.
    load = dict(sourceOhm=.01, sourceH=1e-9, capF=10e-6, esrOhm=.01, eslH=.5e-9)
    si_net, rail = networks["LED_X"], networks["V_LED"]
    (_, _, length), = si_net["edges"]
    fs = np.linspace(1e6, 5e9, 101)
    fp = np.r_[0., np.geomspace(*intent["V_LED"]["bandHz"], 121)]
    fields = {name: deepcopy(_section_fields(**dict(params, width_mm=w))) for name, w in widths_mm.items()}
    checks = {name: _section_check(pair) for name, pair in fields.items()}
    convergence = max(row["fieldMeshChange"] for row in checks.values())

    def line(name, method, freq):
        return series_shunt(sections[name], fields[name][method][1], freq)

    si = [np.array([channel(*line("LED_X", "fem", f), length, 50) for f in fs])]
    pdn = [np.array([driving_point(*line("V_LED", "fem", f), rail["edges"], rail["ports"], f, load) for f in fp])]
    for segments in (16, 32):
        folder = out / f"ngspice-{segments}"

        def ladder(name, freq, termination, path):
            net = networks[name]
            return lceda_ladder.solve(*line(name, "fd", freq), net["edges"], net["ports"],
                                      float(freq), termination, segments, path)

        si.append(np.array([ladder("LED_X", f, None, folder / f"si-{i}") for i, f in enumerate(fs)]))
        pdn.append(np.array([ladder("V_LED", f, load, folder / f"pdn-{i}") for i, f in enumerate(fp)]))
    for i, name in enumerate(("fem", "fd16", "fd32")):
        write_s2p(out / (name + ".s2p"), fs, si[i])
    with (out / "pdn.csv").open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["frequency_Hz", *[n+"_"+k+"_ohm" for n in ("fem", "fd16", "fd32") for k in ("re", "im")]])
        for f, row in zip(fp, zip(*pdn, strict=True), strict=True):
            writer.writerow([f, *[x for v in row for x in (v.real, v.imag)]])
    check = compare(fp, np.array([si[0], si[2]]), np.array([pdn[0], pdn[2]]))
    refinement = compare(fp, np.array(si[1:]), np.array(pdn[1:]))
    check.update(impedanceRelative=max(row["impedanceRelative"] for row in checks.values()),
                 delayRelative=max(row["delayRelative"] for row in checks.values()))
    check["passed"] &= (max(check["impedanceRelative"], check["delayRelative"]) <= .05 and convergence <= .03
                        and refinement["passed"] and max(v for k, v in refinement.items() if k != "passed") <= .03)
    values = {}
    for i, (name, method) in enumerate((("fem", "fem"), ("ngspice", "fd"))):
        field = fields["LED_X"][method][1]
        index = int(np.argmax(abs(pdn[2*i][1:])) + 1)
        values[name] = dict(impedanceOhm=field["Z_ohm"], delayPs=field["delay_ps_mm"]*length*1000,
                            il5GHzDb=float(-20*np.log10(abs(si[2*i][-1, 1]))),
                            dcOhm=float(pdn[2*i][0].real), peakOhm=float(abs(pdn[2*i][index])),
                            peakHz=float(fp[index]), bandEdge=index in (1, len(fp)-1))
    targets = dict(impedanceTolerance=.05, impedanceOhm=intent["LED_X"]["impedanceOhm"],
                   delayPs=intent["LED_X"]["maxDelayPs"],
                   targetOhm=intent["V_LED"]["rippleV"]/intent["V_LED"]["stepA"])
    targets["met"] = all(relative(v["impedanceOhm"], targets["impedanceOhm"]) <= targets["impedanceTolerance"]
                         and v["delayPs"] <= targets["delayPs"] and v["peakOhm"] <= targets["targetOhm"]
                         for v in values.values())
    return dict(stack=loss, sections=sections, networks=networks, electricalIntent=intent,
                  termination=load, scope="test ports, smooth quasi-TEM lines, approximate plane return, no packages",
                  fields=fields["LED_X"], fieldsByNet=fields, sectionChecks=checks,
                  fieldMeshChange=convergence, circuitRefinement=refinement, crossCheck=check,
                  values=values, targets=targets, ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  solvers={p.name: digest(p) for p in (
                      Path(__file__), Path(lceda_ladder.__file__), Path(__file__).with_name("lceda_microstrip.py"))},
                  outputs={str(p.relative_to(out)): digest(p) for p in out.rglob("*") if p.is_file()})


def simulate(args):
    run, out = args.run, args.out
    if __package__:
        from . import lceda_coupon_thermal as thermal
    else:
        import lceda_coupon_thermal as thermal
    pwm = getattr(args, "pwm_results", None)
    sha = getattr(args, "pwm_sha256", None)
    require((pwm is None) == (sha is None), "supply both --pwm-results and --pwm-sha256")
    load = thermal.nominal_load(pwm, sha) if pwm is not None else None
    evidence = ("request.json", "reopened.json", "verified.json", "agent/delta.json",
                "agent/conversion/baseline/board.geometry.json", "agent/routing/offline.json")
    hashes = {k: digest(run / k) for k in evidence}
    host = verify(args)
    params, loss, networks, intent = extract(run, host)
    report = solve_networks(out, params, loss, networks, intent,
                            widths_mm={net: tree["width_mm"] for net, tree in networks.items()})
    if load is not None:
        report["thermal"] = thermal.solve_loaded(report, load)
    require(extract(run, host) == (params, loss, networks, intent)
            and hashes == {k: digest(run / k) for k in evidence}, "coupon changed during solve")
    report.update(run=run.name, host=host, evidence=hashes)
    values, targets, check = report["values"], report["targets"], report["crossCheck"]
    convergence, refinement = report["fieldMeshChange"], report["circuitRefinement"]
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    summary = dict(values=values, targets=targets, crossCheck=check, mesh=convergence, ladder=refinement)
    if load is not None:
        summary["thermal"] = {k: report["thermal"][k] for k in ("passed", "peakC", "lossW")}
    print(json.dumps(summary))
    if not check["passed"]:
        return 1
    return 0 if targets["met"] and (load is None or report["thermal"]["passed"]) else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pwm-results", type=Path)
    parser.add_argument("--pwm-sha256")
    for flag in ("run", "source", "agent-python", "controller", "collector", "controller-python", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    raise SystemExit(simulate(parser.parse_args()))
