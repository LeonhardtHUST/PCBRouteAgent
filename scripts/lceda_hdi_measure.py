"""Compare declared laboratory captures with the reopened HDI coupon. No solver or host calls."""

import argparse
import hashlib
import io
import json
import math
from datetime import datetime
from itertools import product
from pathlib import Path

import numpy as np

from route_agent.integrations.lceda.joint import input_digest
from route_agent.integrations.lceda.knowledge import knowledge_digest
from route_agent.integrations.lceda.request import parse_object

from .lceda_hdi_openems import FREQ, ORDER, check, model

PORTS = ["50 ohm R1.2 to GND 16", "50 ohm D2.1 to GND 31"]
COLUMNS = {"si": ("s11", "s21", "s12", "s22"), "pdn": ("zOhm",)}
CAPTURES = ("calibration", "holdout")
FIELDS = ("captureId", "boardSerial", "instrumentSerial", "fixtureId", "calibrationId",
          "deembeddingMethod", "uncertaintyBasis", "capturedUtc", "rawSha256", "csvSha256")
DEFAULT_PATHS = dict(save="save1", checked="strict", wave="wave/c", post="post", study="delay-limit")


def pinned(path, expected):
    check(path.is_file() and not path.is_symlink(), f"missing regular file {path.name}")
    data = path.read_bytes()
    check(data and hashlib.sha256(data).hexdigest() == expected, f"digest mismatch {path.name}")
    return data


def paths(root, manifest):
    custom = manifest.get("measurementPaths", {})
    check(isinstance(custom, dict) and custom.keys() <= DEFAULT_PATHS.keys(), "unexpected evidence paths")
    result = DEFAULT_PATHS | custom
    for name in result.values():
        check(isinstance(name, str) and name and not Path(name).is_absolute() and ".." not in Path(name).parts
              and (root/name).resolve() == root/name, "evidence path outside baseline or symlink")
    return result


def network(folder, wave):
    levels = ("fine", "laser") if "laser" in wave else ("fine",)
    check(wave["refinements"] == len(levels), "unexpected SI refinement count")
    for level in levels:
        for drive in (f"{level}-1", f"{level}-2"):
            check(not (folder/drive).is_symlink(), "symlink in drive path")
            for name in ("geometry.xml", "port_it_1", "port_it_2", "port_ut_1", "port_ut_2"):
                pinned(folder/drive/name, wave["rawSha256"][f"{drive}/{name}"])
    check(wave["ports"] == PORTS, "SI reference planes")
    samples = wave[levels[-1]]["samples"]
    check([s["frequencyHz"] for s in samples] == FREQ.tolist(), "SI grid")
    pairs = [[s[k] for k in COLUMNS["si"]] for s in samples]
    check(all(type(p) is list and len(p) == 2 and all(type(v) in (int, float) and math.isfinite(v) for v in p)
              for row in pairs for p in row), "SI samples")
    values = np.array([[complex(*p) for p in row] for row in pairs])
    return levels[-1], values


def baseline(root, sha):
    root = root.resolve()
    manifest = parse_object(pinned(root/"manifest.json", sha))
    files = manifest["files"]
    dirs = paths(root, manifest)

    def local(name):
        path = root/name
        check(path.resolve() == path, "symlink in evidence path")
        return path

    def read(name):
        return parse_object(pinned(local(name), files[name]))

    audit = read("audit.json")
    host = audit["host"]
    first, second = host["sessions"]
    pcb = "project/pcb/PCB1.epcb2"
    saved_pcb = str(Path(dirs["save"])/pcb)
    pcb_sha = files[saved_pcb]
    pinned(local(saved_pcb), pcb_sha)
    check(host["files"][pcb] == pcb_sha and first["binding"] == second["binding"]
          and first["renderer"] != second["renderer"] and first["session"] != second["session"]
          and first["binding"]["pcb"] == audit["terminals"]["pcb"] and audit["terminals"]["matches"] is True
          and len(host["checks"]) == 3 and all(r["drc"] == [] and r["ratlines"] == 0 for r in host["checks"]),
          "saved copy or independent readback")
    patch = str(Path(dirs["checked"])/"repair.json")
    repair = read(patch)
    geometry = read(str(Path(dirs["checked"])/"geometry.json"))
    readback = str(Path(dirs["save"])/"evidence/reopened.json")
    pinned(local(readback), files[readback])
    summary = str(Path(dirs["wave"])/"summary.json")
    wave = read(summary)
    post = read(str(Path(dirs["post"])/"result.json"))
    source = str(Path(dirs["study"])/"report.json")
    report = read(source)
    key = report["reopenedCandidate"]
    check(isinstance(key, str) and key.isdecimal(), "reopened candidate")
    plan = parse_object(local(Path(dirs["study"])/key/"result.json").read_bytes())["plan"]
    identity = input_digest(plan, geometry)
    check(repair == audit["repair"] and report["receipt"]["layerOrder"] == ORDER
          and repair["originalInputDigest"] == report["decision"]["inputDigests"][key]
          and repair["originalSavedDigest"] == report["receipt"]["savedDigest"]
          and repair["receiptSha256"] == report["receiptSha256"]
          and identity == repair["inputDigest"] == wave["inputDigest"] == post["inputDigest"]
          and files[readback] == repair["readbackSha256"] == wave["repairReadbackSha256"] == post["readbackSha256"]
          and files[patch] == wave["repairSha256"]
          and files[source] == post["referenceReportSha256"], "model or readback identity")
    model(plan, geometry)  # Validate stack, retained ground, pads and via chain.
    mesh, values = network(root/dirs["wave"], wave)
    pdn_sha = post["result"]["outputs"]["pdn.csv"]
    raw = pinned(local(Path(dirs["post"])/"pdn.csv"), pdn_sha)
    check(raw.splitlines()[0] == b"# Hz,biased_R,biased_X,zero_R,zero_X", "PDN units")
    pdn = np.loadtxt(io.BytesIO(raw), delimiter=",")
    rail = geometry["electricalIntent"]["nets"]["V_LED"]
    contacts = sorted((p["reference"], p["number"], p["layer"]) for p in geometry["pads"] if p["net"] == "V_LED")
    device = report["device"]
    load = report["model"]["load"]["currentRmsA"]
    check(contacts == [("C1", "1", 1), ("D1", "2", 1), ("R1", "1", 1)]
          and rail["referenceLayers"] == [16, 31] and all(r["referenceLayer"] == 16 for r in post["result"]["power"])
          and report["model"]["source"] == dict(source_ohm=.01, source_h=1e-9)
          and type(load) in (float, int) and math.isfinite(load) and load > 0
          and device["partNumber"] and device["ambientC"] == 25 and device["voltageV"] == 3.3, "PDN setup")
    check(pdn.shape == (4001, 5) and np.isfinite(pdn).all() and np.all(np.diff(pdn[:, 0]) > 0)
          and pdn[[0, -1], 0].tolist() == rail["bandHz"] == device["bandHz"] == [1e4, 3e7]
          and rail["referenceNet"] == "GND" and rail["voltageV"] == device["voltageV"], "PDN grid or bias")
    models = {"si": (FREQ, values), "pdn": (pdn[:, 0], pdn[:, 1:2]+1j*pdn[:, 2:3])}
    target = dict(manifestSha256=sha, pcbSha256=pcb_sha, inputDigest=identity, readbackSha256=files[readback],
                  siSha256=files[summary], pdnSha256=pdn_sha,
                  si=dict(net="LED_X", ports=PORTS, direction="Sij: drive j, receive i", bandHz=[1e8, 1e9],
                          referencePlane="pad centres", terminationOhm=50, mesh=mesh),
                  pdn=dict(net="V_LED", port="R1.1 to GND 16", sourcePad="D1.2", bypassPad="C1.1",
                           quantity="driving-point impedance (ohm)", bandHz=device["bandHz"],
                           biasV=device["voltageV"], ambientC=device["ambientC"], bypass=device["partNumber"],
                           source=report["model"]["source"], warmCopperRmsA=load))
    return target, models


def template(target):
    return dict(target=target, origin=None, labRecordSha256=None,
                captures={domain: {phase: dict.fromkeys((*FIELDS, "uncertaintyRadius")) for phase in CAPTURES}
                          for domain in COLUMNS})


def header(domain):
    return "Hz," + ",".join(k+"_"+part for k in COLUMNS[domain] for part in ("real", "imag"))


def capture(folder, domain, phase, row):
    check(set(row) == {*FIELDS, "uncertaintyRadius"}, "capture fields")
    for key in FIELDS:
        text = row[key]
        check(isinstance(text, str) and text == text.strip() and text.lower() not in ("", "unknown", "none", "n/a"),
              f"missing {key}")
    check(row["capturedUtc"].endswith("Z") and "T" in row["capturedUtc"], "capture UTC")
    radius = row["uncertaintyRadius"]
    check(type(radius) in (float, int) and math.isfinite(radius) and radius > 0, "uncertainty radius")
    name = f"{domain}-{phase}"
    pinned(folder/(name+".raw"), row["rawSha256"])
    data = pinned(folder/(name+".csv"), row["csvSha256"])
    check(data.splitlines()[0] == header(domain).encode(), "CSV units or direction")
    a = np.loadtxt(io.BytesIO(data), skiprows=1, delimiter=",", comments=None, ndmin=2)
    check(a.shape[1] == 1+2*len(COLUMNS[domain]) and len(a) >= 3 and np.isfinite(a).all()
          and np.all(np.diff(a[:, 0]) > 0), "invalid samples")
    return a[:, 0], a[:, 1::2]+1j*a[:, 2::2], radius


def compare(folder, domain, rows, reference, *, declared_lab):
    check(set(rows) == set(CAPTURES), "need calibration and holdout")
    hz, training, u = capture(folder, domain, "calibration", rows["calibration"])
    other, held, v = capture(folder, domain, "holdout", rows["holdout"])
    for key in ("captureId", "rawSha256", "csvSha256"):
        check(rows["calibration"][key] != rows["holdout"][key], f"reused {key}")
    check(datetime.fromisoformat(rows["calibration"]["capturedUtc"]) !=
          datetime.fromisoformat(rows["holdout"]["capturedUtc"]), "reused capture timestamp")
    check(not np.array_equal(training, held), "duplicate trace")
    grid, predicted = reference
    check(np.array_equal(hz, other) and np.array_equal(hz[[0, -1]], grid[[0, -1]]), "frequency coverage")
    interpolated = not np.array_equal(hz, grid)
    if interpolated:
        check(domain == "pdn", "SI frequency grid")
        predicted = np.interp(hz, grid, predicted[:, 0])[:, None]
    if declared_lab:
        check(rows["calibration"]["boardSerial"] == rows["holdout"]["boardSerial"],
              "boardSerial mismatch requires review")
        for i, key in enumerate(COLUMNS[domain]):
            check(not np.array_equal(training[:, i], predicted[:, i]), f"calibration {key} matches model")
            check(not np.array_equal(held[:, i], predicted[:, i]), f"holdout {key} matches model")
            check(not np.array_equal(held[:, i], training[:, i]), f"holdout {key} matches calibration")
    # Freeze the per-quantity observed maximum before looking at holdout errors.
    with np.errstate(over="raise", invalid="raise"):
        fit = abs(training-predicted)+u
        test = abs(held-predicted)+v
    check(np.isfinite(fit).all() and np.isfinite(test).all(), "non-finite residual")
    metrics = {}
    for i, key in enumerate(COLUMNS[domain]):
        a, b = fit[:, i], test[:, i]
        metrics[key] = dict(radius=float(a.max()), calibrationWorstHz=float(hz[a.argmax()]),
                            holdoutMax=float(b.max()), holdoutWorstHz=float(hz[b.argmax()]),
                            holdoutOutside=int((b > a.max()).sum()))
    return dict(points=len(hz), maxGapHz=float(np.diff(hz).max()), interpolatedModel=interpolated,
                observed=metrics, covered=all(r["holdoutOutside"] == 0 for r in metrics.values()))


def evaluate(root, sha, folder=None, capture_sha=None):
    result = dict(status="HOLD", productAcceptance=None, baselineSha256=sha, captureManifestSha256=capture_sha,
                  comparisons={}, gaps=[], solverCalls=0, refinements=0)
    errors = (ValueError, OSError, TypeError, KeyError, IndexError, OverflowError, FloatingPointError)
    try:
        result["knowledgeRelease"] = knowledge_digest()
        target, models = baseline(root, sha)
        result["target"] = target
        if folder is None:
            check(capture_sha is None, "missing capture directory")
            result["gaps"] = ["missing lab record and same-revision board identity",
                              "missing calibrated SI traces and holdout", "missing PDN traces and holdout"]
            return result
        record = parse_object(pinned(folder/"captures.json", capture_sha))
        check(set(record) == set(template(target)) and record["target"] == target, "wrong target or test conditions")
        check(record["origin"] in ("declaredLab", "synthetic"), "capture origin")
        result["origin"] = record["origin"]
        pinned(folder/"lab-record.bin", record["labRecordSha256"])
        rows = record["captures"]
        check(set(rows) == set(COLUMNS), "expected SI and PDN")
        declared_lab = record["origin"] == "declaredLab"
        for domain in COLUMNS:
            try:
                result["comparisons"][domain] = compare(folder, domain, rows[domain], models[domain],
                                                        declared_lab=declared_lab)
            except errors as exc:
                result["gaps"].append(f"{domain}: {exc}")
        if declared_lab and result["comparisons"].keys() == COLUMNS.keys():
            for si, pdn, field in product(CAPTURES, CAPTURES, ("captureId", "rawSha256")):
                if rows["si"][si][field] == rows["pdn"][pdn][field]:
                    result["gaps"].append(f"si-{si} and pdn-{pdn}: reused {field} requires review")
                    result["comparisons"].clear()
        for domain, comparison in result["comparisons"].items():
            if not comparison["covered"]:
                result["gaps"].append(f"{domain}: holdout exceeds observed radius")
        result["gaps"].append("lab provenance requires independent review" if declared_lab else "synthetic only")
        result["gaps"].append("no validated model error bound or product limits")
    except errors as exc:
        result["gaps"].append(str(exc))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--captures-sha256")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    result = evaluate(args.baseline, args.manifest_sha256, args.captures, args.captures_sha256)
    args.out.mkdir(parents=True, exist_ok=False)
    if not args.captures and "target" in result:
        (args.out/"captures.json").write_text(json.dumps(template(result["target"]), indent=2))
        for domain in COLUMNS:
            for phase in CAPTURES:
                (args.out/f"{domain}-{phase}.csv").write_text(header(domain)+"\n")
    (args.out/"report.json").write_text(json.dumps(result, indent=2, allow_nan=False))
    print(json.dumps(dict(status=result["status"], gaps=result["gaps"], report=str(args.out/"report.json"))))


if __name__ == "__main__":
    main()
