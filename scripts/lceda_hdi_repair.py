"""Propose ground bridges on a verified HDI copy and reconcile a separate Connect readback."""
import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from route_agent.integrations.lceda import host, joint, planning, reference_patch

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


def study(args):
    run = args.run
    agent = run/"agent"
    receipt = host.summarize(run, args.source, _pinned(args.receipt, args.receipt_sha256))
    require(receipt["fullBoardConnected"] and receipt["independentReopen"] and not receipt["reopened"]["drc"],
            "expected a connected, reopened board")
    archive = (agent/"conversion/baseline/board.geometry.json").read_bytes()
    planning.verify_plan(agent/"request.json", agent, geometry_sha256=hashlib.sha256(archive).hexdigest())
    plan = read(agent/"delta.json")["plan"]
    geometry = json.loads(archive)
    patch = reference_patch.propose(plan, geometry, args.net, aperture_mm=args.aperture_mm)
    require(patch["lines"], "no eligible bridge")
    require((args.readback is None) == (args.readback_sha256 is None), "missing readback or digest")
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
    study(parser.parse_args())
