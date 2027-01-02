"""Propose ground bridges on a verified HDI copy and reconcile a separate Connect readback."""
import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from route_agent.integrations.lceda import host, joint, patch_search, planning, reference_patch

from . import lceda_hdi_openems as wave
from .lceda_coupon_sim import read, require


def _items(sample, kind):
    rows = sample["state"][kind]
    result = {r["PrimitiveId"]: r for r in rows}
    require(len(result) == len(rows), "duplicate primitive")
    if kind == "Component":
        # A standalone copy has its own library namespace. Keep both object UUIDs.
        for uid, row in result.items():
            result[uid] = dict(row, **{k: {a: v for a, v in row[k].items() if a != "libraryUuid"}
                                       for k in ("Component", "Footprint")})
    return result


def _line(net, layer, *values):
    require(type(layer) is int and all(type(v) in (int, float) and math.isfinite(v) for v in values),
            "invalid bridge")
    return net, layer, *(round(v, 8) for v in values)


def reconcile(before, sample, lines):
    """Check a trusted editor snapshot against existing copper and the exact additions."""
    require(sample["drc"] == [] and sample["rats"] == dict(items=[], total=0, hasMore=False),
            "unclean readback")
    require(before["layers"] == sample["layers"] and before["rules"] == sample["rules"],
            "changed stack or rules")
    for kind in ("Via", "Arc", "Component", "Pad", "Pour", "Poured", "Fill", "Region", "Polyline"):
        require(_items(before, kind) == _items(sample, kind), "changed " + kind)
    old, current = _items(before, "Line"), _items(sample, "Line")
    require(all(current.get(k) == row for k, row in old.items()), "changed original line")
    added = Counter()
    for key in current.keys() - old.keys():
        row = current[key]
        require(row["PrimitiveType"] == "Line" and row["PrimitiveLock"] is False, "unexpected primitive")
        added[_line(row["Net"], row["Layer"], row["StartX"], row["StartY"],
                    row["EndX"], row["EndY"], row["LineWidth"])] += 1
    expected = Counter(_line(r["net"], r["layer"], r["x1"], r["y1"], r["x2"], r["y2"], r["width"])
                       for r in lines)
    require(added == expected, "unexpected bridge geometry")


def _pinned(path, expected):
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, "unexpected evidence digest")
    return json.loads(data)


def _replay(plan, geometry, candidates, sweeps, *, bipolar=False, records=None):
    """Rebuild each candidate and recompute its S parameters from pinned port records."""
    summaries, pins = {}, {}
    for name, path, expected in sweeps:
        require(name in candidates and name not in summaries, "unknown or repeated extent")
        path = Path(path)
        entry = candidates[name]
        summary = _pinned(path, expected)
        require(summary["inputDigest"] == entry["inputDigest"], "wrong patch model")
        require(summary.get("excitation") == ("bipolar" if bipolar else None), "wrong excitation")
        if bipolar:
            require("laser" in summary and summary["pulseHz"] == dict(center=wave.BIPOLAR_HZ, max=wave.BIPOLAR_HZ)
                    and [summary[k] for k in ("maxSteps", "fineMaxSteps", "laserMaxSteps")]
                    == list(wave.BIPOLAR_STEPS.values()), "wrong bipolar sampling")
        root = path.parent
        revised = reference_patch.apply_lines(geometry, entry["lines"])
        model = wave.model(plan, revised)
        require(read(root/"model.json") == json.loads(json.dumps(model)), "changed openEMS model")
        require(wave.raw_hashes(root) == summary["rawSha256"], "changed openEMS records")
        levels, diagnostics = wave.analyze(root, model, "laser" in summary, audit=True, bipolar=bipolar)
        for key, result in dict(levels, diagnostics=diagnostics).items():
            require(summary[key] == json.loads(json.dumps(result)), "openEMS replay mismatch")
        require(wave.raw_hashes(root) == summary["rawSha256"], "records changed during replay")
        if records is not None and "laser" in summary:
            key = (name, "bipolar" if bipolar else "gaussian")
            require(key not in records, "repeated three-mesh sweep")
            records[key] = (root, model, summary["rawSha256"])
        summaries[name] = summary
        pins[name] = expected
    return summaries, pins


def _common_window(candidates, records):
    """Replay the audited traces up to the earliest probe end across all sweeps."""
    require(records.keys() == {(name, pulse) for name in candidates for pulse in ("gaussian", "bipolar")},
            "common window requires both three-mesh sweeps for every extent")
    meshes = ("coarse", "fine", "laser")
    expected = {f"{mesh}-{i}/{file}" for mesh in meshes for i in (1, 2) for file in wave.RAW_FILES}
    waves = {}
    for (name, pulse), (root, model, raw) in records.items():
        require(raw.keys() == expected and wave.raw_hashes(root) == raw, "incomplete or changed common window records")
        for mesh in meshes:
            waves[name, pulse, mesh] = [
                wave.recorded_samples(root/f"{mesh}-{i+1}", model, i, laser=mesh == "laser",
                                      audit=True, bipolar=pulse == "bipolar")[0]
                for i in range(2)]
    cutoff = float(min(t[-1] for drives in waves.values() for drive in drives for t, _ in drive))
    result = {name: dict(cutoffS=cutoff, delaysPs={"gaussian": {}, "bipolar": {}}) for name in candidates}
    for (name, pulse, mesh), drives in waves.items():
        s = wave.truncate_network(drives, cutoff, bipolar=pulse == "bipolar")
        result[name]["delaysPs"][pulse][mesh] = wave.phase_delay_ps(s).tolist()
    for root, _, raw in records.values():
        require(wave.raw_hashes(root) == raw, "records changed during common window replay")
    return result


def compare(plan, geometry, net, aperture_mm, sweeps, refinements=(), pulse_checks=(), *, common_window=False, edge_in=False):
    require(net == "LED_X", "the openEMS fixture only models LED_X")
    candidates = patch_search.extents(plan, geometry, net, aperture_mm=aperture_mm, edge_in=edge_in)
    records = {} if common_window else None
    summaries, pins = _replay(plan, geometry, candidates, sweeps, records=records)
    extra, extra_pins = _replay(plan, geometry, candidates, refinements, records=records)
    pulses, pulse_pins = _replay(plan, geometry, candidates, pulse_checks, bipolar=True, records=records)
    options = {}
    if common_window:
        require(summaries.keys() == candidates.keys(), "common window requires all baseline sweeps")
        options["common_window"] = _common_window(candidates, records)
    ranking = patch_search.rank(candidates, summaries, max_delay_ps=candidates["none"]["maxDelayPs"],
                                refinements=extra, pulse_checks=pulses if pulse_checks else None, **options)
    if pulse_checks:
        ranking["pulseSha256"] = pulse_pins
    return dict(ranking, summarySha256=pins, refinementSha256=extra_pins)


def rescore(plan, revised, repair, receipt, pins, out):
    """Re-solve the reopened winner under its original electrical and thermal conditions."""
    from . import lceda_hdi_feedback as feedback

    path, sha, folder = pins
    study = _pinned(Path(path), sha)
    key = study["reopenedCandidate"]
    model = study["model"]
    require(repair["readbackSha256"] and repair["net"] == feedback.SIGNAL[0]
            and repair["apertureMm"] == model["apertureMm"]
            and repair["inputDigest"] == joint.input_digest(plan, revised)
            and study["receipt"] == receipt and study["receiptSha256"] == repair["receiptSha256"]
            and isinstance(key, str) and key == study["decision"]["winner"]
            and study["decision"]["inputDigests"][key] == repair["originalInputDigest"],
            "expected the independently reopened winner")
    device = feedback.bias.load(Path(folder), voltage_v=study["device"]["voltageV"], ambient_c=25)
    require(device == study["device"], "changed device")
    use_robust = "robust" in model
    require(model["programs"] == feedback.solver_programs(include_robust=use_robust), "changed solver")
    result = feedback.solve(plan, revised, device, model, out, folder=Path(folder))
    require(result["referenceCoverage"][repair["net"]] == repair["after"]
            and model["programs"] == feedback.solver_programs(include_robust=use_robust), "changed coverage or solver")
    evidence = dict(inputDigest=repair["inputDigest"], readbackSha256=repair["readbackSha256"],
                    referenceReportSha256=sha, result=result, productAcceptance=None)
    (out/"result.json").write_text(json.dumps(evidence, allow_nan=False))


def study(args):
    edge_in = getattr(args, "edge_in", False)
    require(not edge_in or args.extent or args.sweep, "--edge-in requires --extent or --sweep")
    common_window = getattr(args, "common_window", False)
    require(not common_window or (args.sweep and args.pulse_check),
            "--common-window requires --sweep and --pulse-check")
    run = args.run
    agent = run/"agent"
    receipt = host.summarize(run, args.source, _pinned(args.receipt, args.receipt_sha256))
    require(receipt["fullBoardConnected"] and receipt["independentReopen"] and not receipt["reopened"]["drc"],
            "expected a connected, reopened board")
    archive = (agent/"conversion/baseline/board.geometry.json").read_bytes()
    planning.verify_plan(agent/"request.json", agent, geometry_sha256=hashlib.sha256(archive).hexdigest())
    plan = read(agent/"delta.json")["plan"]
    geometry = json.loads(archive)
    require((args.readback is None) == (args.readback_sha256 is None), "missing readback or digest")
    require(not args.rescore or args.readback, "rescoring requires independent readback")
    require(not (args.refinement or args.pulse_check) or args.sweep, "extra checks require a common-grid comparison")
    if args.sweep:
        require(not args.readback, "reconcile a single extent separately")
        ranking = compare(plan, geometry, args.net, args.aperture_mm, args.sweep, args.refinement, args.pulse_check,
                          common_window=common_window, edge_in=edge_in)
        ranking.update(receiptSha256=args.receipt_sha256, originalSavedDigest=receipt["savedDigest"])
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out/"ranking.json").write_text(json.dumps(ranking, allow_nan=False, indent=2))
        print(json.dumps({k: ranking[k] for k in ("status", "diagnosticRecommendation", "comparisonComplete")}))
        return 0 if ranking["comparisonComplete"] else 2
    if args.extent:
        choices = patch_search.extents(plan, geometry, args.net, aperture_mm=args.aperture_mm, edge_in=edge_in)
        require(args.extent in choices, "unknown repair extent")
        patch = choices[args.extent]
    else:
        patch = reference_patch.propose(plan, geometry, args.net, aperture_mm=args.aperture_mm)
    require(patch["lines"], "no eligible bridge")
    if args.readback:
        reconcile(read(run/"reopened.json"), _pinned(args.readback, args.readback_sha256), patch["lines"])
    revised = reference_patch.apply_lines(geometry, patch["lines"])
    report = dict(patch, net=args.net, apertureMm=args.aperture_mm, receiptSha256=args.receipt_sha256,
                  originalSavedDigest=receipt["savedDigest"], originalInputDigest=joint.input_digest(plan, geometry),
                  inputDigest=joint.input_digest(plan, revised), readbackSha256=args.readback_sha256,
                  productAcceptance=None)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out/"geometry.json").write_text(json.dumps(revised, allow_nan=False))
    (args.out/"repair.json").write_text(json.dumps(report, allow_nan=False, indent=2))
    if args.rescore:
        rescore(plan, revised, report, receipt, args.rescore, args.out/"post")
    print(json.dumps({k: sum(s["uncoveredAxisMm"] for s in patch[k]) for k in ("before", "after")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "source", "receipt", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--net", required=True)
    parser.add_argument("--aperture-mm", type=float, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--readback", type=Path)
    parser.add_argument("--readback-sha256")
    parser.add_argument("--rescore", nargs=3, metavar=("REPORT", "SHA256", "DEVICE_ARCHIVE"),
                        help="solve the checked repair with the reopened winner's pinned device and model")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--extent", help="one repair extent, e.g. top or bottom")
    parser.add_argument("--edge-in", action="store_true",
                        help="also try nested bands of rows from the window edges inward, e.g. top:1")
    modes.add_argument("--sweep", action="append", nargs=3, metavar=("EXTENT", "SUMMARY", "SHA256"),
                       help="compare pinned openEMS runs without exporting copper")
    parser.add_argument("--refinement", action="append", nargs=3, default=[], metavar=("EXTENT", "SUMMARY", "SHA256"),
                        help="also check a local mesh derived from the same coarse and fine sweeps")
    parser.add_argument("--pulse-check", action="append", nargs=3, default=[], metavar=("EXTENT", "SUMMARY", "SHA256"),
                        help="require a bipolar replay for every extent before recommending one")
    parser.add_argument("--common-window", action="store_true",
                        help="also compare both excitations through the shortest probe record across all extents")
    raise SystemExit(study(parser.parse_args()))
