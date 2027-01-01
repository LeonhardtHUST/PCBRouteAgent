"""Plan and remeasure the receiver side of a verified, repoured SATA_RX channel."""

import argparse
import json
import math
from pathlib import Path

import numpy as np
from shapely import LineString, Point, box, get_parts

from route_agent.integrations.lceda import terminal, transition
from route_agent.integrations.lceda.feedback import optimize
from route_agent.integrations.lceda.repair import _check_width, _default, _spacing
from route_agent.integrations.lceda.terminal import editor_lines, measure_terminal, terminal_candidates

from . import lceda_board_sweep_geometry as geometry
from . import lceda_transition_channel as channel
from . import lceda_transition_feedback as feedback
from .lceda_coupon_sim import require
from .lceda_native_transition import _outline, encode, read, repour_only, sha
from .lceda_reference_repair import obstacles

# These are experimental search bounds on the RFSoC copy, not fabrication limits.
GRID = dict(reserves=list(range(10, 19)), chamfers=[2.5, 3., 3.5, 4.], overshoots=[11., 12., 13.])
LIMITS = dict(minArmGapMil=20., minSegmentMil=3.1, maxReserveMil=18., maxOffsetMil=34.,
              maxOvershootMil=13., maxSkewMm=1e-5)
PITCH = dict(pitch=8., pitch_tolerance=.01)
FREQ = np.array([1e7, 1e8, 1.2e8])
WEIGHTS = dict(lostCouplingMm=1., armRatio=.5, phaseSkewPs=1., conversion=1.)
BOUNDS = dict(skewMm=LIMITS["maxSkewMm"], phaseSkewPs=.25)


def _constraints(saved, reopened, far):
    """Isolate the two writable lines and independently check all other conductors."""
    snap = json.loads(reopened)
    data, _, order, fills, proof = geometry.extract(saved.decode(), snap)
    disk = geometry.documents(saved.decode(), pcb_only=True)[1][proof["pcb"]]
    config, state = snap["rules"]["config"], snap["state"]
    legs = [p["lines"] for p in far]
    lead, end = legs[1][-2:]
    layer = end["layer"]
    meta = geometry.keyed(disk, "LAYER")[layer]
    active = order[::2]
    i = active.index(layer)
    adjacent = channel.REFERENCES[layer]
    require(active[i-1:i+2] == [adjacent[0], layer, adjacent[1]] and meta["use"] is True
            and meta["locked"] is False and all(p["Layer"] in (1, 2, 12) for p in state["Pad"])
            and not any(state[k] for k in ("Arc", "Fill", "Region"))
            and not any(k == layer for n in data.values() for _, k in n["pours"]), "unsupported inner copper")
    rules = {"RULE": {key: row for (kind, key), row in disk.items() if kind == "RULE"}}
    _, safe, source = _default(config, rules, "Spacing", "Safe Spacing", "SAFE")
    spacing, _ = _spacing(safe, source, layer)
    index = geometry.index(state, "Line")
    for row in (lead, end):
        raw = disk["LINE", row["id"]]
        _check_width(config, rules, raw)
        require(not raw["partitionId"] and not raw["groupId"] and raw["zIndex"] == -1
                and index[row["id"]]["PrimitiveLock"] is False
                and row["xyMil"] == [(raw["startX"], raw["startY"]), (raw["endX"], raw["endY"])],
                "unexpected terminal attachment or orientation")
        row["locked"] = raw["locked"]
    via = far[1]["vias"][-1]
    centre = Point(via["X"], via["Y"])
    board = _outline(state, disk)
    trace = LineString([lead["xyMil"][0], *end["xyMil"]])
    require(board.contains(trace), "terminal outside outline")
    # Keep every obstacle that could reach the folded path plus the board edge.
    reach = LIMITS["maxOffsetMil"] + LIMITS["maxOvershootMil"] + via["Diameter"] + lead["widthMil"]
    window = box(*trace.bounds).buffer(reach).envelope
    keep, terminals = [], []
    for shape, gap, *kind in obstacles(data, state, layer, board, spacing, channel.FAR[1], end, transition=channel.FAR):
        if kind:
            terminals.append(shape)
        elif shape.equals(board.boundary) or window.distance(shape) <= gap:
            keep.append((shape, gap))
    require(len(terminals) == 1 and terminals[0].equals(centre), "ambiguous terminal via")
    refs = {}
    for ref in adjacent:
        keys = [k for k, lid in data["GND"]["pours"] if lid == ref]
        copper = geometry.native.filled_copper(fills[k] for k in keys)
        # The same pad-connected island was proved by channel.references.
        local = max(get_parts(copper), key=lambda p: p.area).intersection(window)
        refs[ref], = [p for p in get_parts(local) if p.contains(Point(lead["xyMil"][0]))]
    limits = dict(LIMITS, clearanceMil=spacing["Track"])
    scope = dict(nets=channel.FAR, signalVia=via["PrimitiveId"], limits=limits)
    constraints = dict(nets=channel.FAR, line=lead["id"], end_line=end["id"], via_xy=centre.coords[0],
                       via_diameter=via["Diameter"], spacing=limits["clearanceMil"],
                       min_arm_gap=limits["minArmGapMil"], min_segment=limits["minSegmentMil"],
                       max_reserve=limits["maxReserveMil"], max_offset=limits["maxOffsetMil"],
                       max_overshoot=limits["maxOvershootMil"], max_skew_mm=limits["maxSkewMm"],
                       references=refs, obstacles=keep, margin=channel.returns.FILL_ERROR, **PITCH)
    return scope, legs, constraints


def _proposal(source, shape):
    return dict(**source, changes=dict(removeLines=shape["removeLines"], removeVias=[], drills={}, moves={}),
                plan=dict(unit="mil", lines=shape["lines"], vias=[]))


def _screen(shape):
    return dict(lostCouplingMm=max(0., shape["coupledBeforeMm"]-shape["coupledAfterMm"]),
                armRatio=shape["opposedOverlapMil"]/shape["minArmGapMil"],
                skewMm=shape["skewAfterMm"])


def _shortlist(candidates):
    # Compare the extreme and minimax solutions on the same physical scales.
    weights = dict(lostCouplingMm=1., armRatio=1., inverseMargin=1.)
    costs = {key: dict(_screen(s), inverseMargin=1/(1+min(s["referenceMarginMil"], s["obstacleMarginMil"])))
             for key, s in candidates.items()}
    rank = optimize(costs, weights=weights)
    chosen = {min(rank["frontier"], key=lambda k: (costs[k][metric], k)) for metric in weights}
    return sorted(chosen | {rank["winner"]}), rank


def _virtual(data, shape):
    name = channel.FAR[1]
    kept = [line for line in data[name]["lines"] if line["id"] not in shape["removeLines"]]
    require(len(kept)+2 == len(data[name]["lines"]), "missing terminal source")
    for i, r in enumerate(shape["lines"]):
        xy = [(r["x1"], r["y1"]), (r["x2"], r["y2"])]
        kept.append(dict(id="terminal/"+str(i), layer=r["layer"], widthMil=r["width"],
                         xyMil=xy, lengthMm=math.dist(*xy)*channel.MIL))
    return data | {name: dict(data[name], lines=kept)}


def _costs(shape, cases):
    return dict(_screen(shape),
                phaseSkewPs=max(abs(v) for row in cases.values() for v in row["channel"]["phasePMinusNPs"]),
                conversion=max(max(row["channel"]["scd21Abs"]) for row in cases.values()))


def plan(root, verified, verified_sha256, archive, out):
    report = json.loads(channel.device.source.frozen(verified, verified_sha256))
    require(report["replanRequired"] is False and not report["limitFailures"],
            "resolve the transition before planning terminal compensation")
    source, _, data, _, profiles, _, near, far = channel._board(root, verified, verified_sha256)
    saved, raw, check = channel.supply.stage(root, verified, verified_sha256)
    require(source == check, "changed input")
    scope, legs, constraints = _constraints(saved, raw, far)
    candidates = {sha(encode(_proposal(source, s))): s for s in terminal_candidates(legs, **GRID, **constraints)}
    chosen, screening = _shortlist(candidates)
    print(len(candidates), "feasible,", len(chosen), "selected for channel solves", flush=True)
    model = channel.device.vendor(archive)
    costs, results = {}, {}
    for key in chosen:
        shape = candidates[key]
        changed = _virtual(data, shape)
        paths = [channel.downstream(changed[n], i) for i, n in enumerate(channel.FAR)]
        cases = channel.cases(changed, profiles, near, paths, model, FREQ)
        results[key] = dict(geometry=shape, cases=cases)
        costs[key] = _costs(shape, cases)
        print(key, costs[key], flush=True)
    rank = optimize(costs, weights=WEIGHTS, limits=BOUNDS)
    selection = dict(source=source, verified=verified_sha256, terminal=scope, screening=screening, grid=GRID,
                     pitch=PITCH, frequenciesHz=FREQ.tolist(), archive=channel.device.ARCHIVE,
                     optimization=rank, applied=False, productAcceptance=None)
    proposal = _proposal(source, candidates[rank["winner"]])
    frozen = encode(selection)
    request = encode(dict(proposal, selectionSha256=sha(frozen)))
    require(read(root) == (saved, raw), "changed native source")
    out.mkdir(parents=True, exist_ok=False)
    (out/"results.json").write_bytes(encode(results))
    (out/"selection.json").write_bytes(frozen)
    (out/"request.json").write_bytes(request)
    return sha(request)


def _bound(folder, expected, source, verified_sha256):
    raw, decision = [(folder/(name+".json")).read_bytes() for name in ("request", "selection")]
    q, selection = json.loads(raw), json.loads(decision)
    require(sha(raw) == expected and sha(decision) == q["selectionSha256"] and selection["source"] == source
            and all(q[k] == v for k, v in source.items()) and selection["verified"] == verified_sha256
            and selection["archive"] == channel.device.ARCHIVE and selection["applied"] is False
            and selection["productAcceptance"] is None and selection["grid"] == GRID and selection["pitch"] == PITCH
            and selection["frequenciesHz"] == FREQ.tolist(), "changed source or selection")
    rank = selection["optimization"]
    digest = sha(encode({k: v for k, v in q.items() if k != "selectionSha256"}))
    require(rank["winner"] == digest and encode(rank) == encode(optimize(rank["costs"], weights=WEIGHTS, limits=BOUNDS))
            and q["plan"]["unit"] == "mil" and q["plan"]["vias"] == [], "unexpected terminal winner")
    return q, selection


def _written(disk, ids, expected):
    """Require the complete eight-line chain at one precision. No per-line snapping."""
    actual = []
    for key in ids:
        r = disk["LINE", key]
        actual.append(dict(net=r["netName"], layer=r["layerId"], width=r["width"], x1=r["startX"], y1=r["startY"],
                           x2=r["endX"], y2=r["endY"]))
    require(len(actual) == len(expected) == 8, "missing terminal LINE")
    grid = editor_lines(expected)
    for rows, projected in ((grid, True), (expected, False)):
        if sorted(rows, key=encode) == sorted(actual, key=encode):
            return rows, projected
    raise ValueError("unexpected terminal copper")


def verify(root, verified, verified_sha256, archive, out, *, final, decision, request_sha256, repour=None):
    import skrf

    scripts = [Path(__file__), *(Path(m.__file__) for m in (feedback, terminal, transition))]
    programs = channel.program_hashes(*scripts)
    parent, prior_repour, original, _, _, _, _, far = channel._board(root, verified, verified_sha256)
    saved, raw, source = channel.supply.stage(root, verified, verified_sha256)
    require(parent == source, "changed baseline")
    q, selection = _bound(decision, request_sha256, source, verified_sha256)
    scope, legs, constraints = _constraints(saved, raw, far)
    require(scope == selection["terminal"], "changed routing limits")
    candidates = {sha(encode(_proposal(source, s))): s for s in terminal_candidates(legs, **GRID, **constraints)}
    shortlist, screening = _shortlist(candidates)
    rank = selection["optimization"]
    require(encode(screening) == encode(selection["screening"]) and sorted(rank["costs"]) == shortlist
            and rank["winner"] in shortlist, "changed terminal search")

    text, reopened = read(final)
    pcb = source["pcb"]
    ids = feedback._verified_lines(final, q, request_sha256, text, source)
    after = geometry.documents(text.decode())[1]
    feedback._protected(geometry.documents(saved.decode())[1], after, q, ids)
    lines, grid = _written(after[pcb], ids, q["plan"]["lines"])
    del after
    measured = measure_terminal(legs, lines, editor_grid=grid, **constraints)
    inputs = dict(board=sha(text), snapshot=sha(reopened), pcb=pcb)
    terminal_board = text, reopened
    if repour:
        folder, original_sha, receipt_sha, snapshot_sha = repour
        terminal_inputs = inputs
        repour_args = Path(folder), *terminal_board, pcb, original_sha, receipt_sha, snapshot_sha
        text, reopened, inputs = repour_only(*repour_args)
    _, _, data, order, profiles, refs, near, far = channel._inspect(text, reopened, inputs, prior_repour)
    require({r["id"] for r in far[1]["lines"][-8:]} == ids and all(not r["enclosed"] for r in far[1]["lines"][-8:]),
            "unexpected receiver path")
    before = channel.lengths(original, refs["vias"])
    lengths = channel.lengths(data, refs["vias"])
    require(all(math.isclose(lengths["far"]["diskMm"][i], measured["afterMm"][i], abs_tol=1e-10) for i in (0, 1))
            and before["near"] == lengths["near"] and abs(lengths["total"]["pMinusNMm"]) < abs(before["total"]["pMinusNMm"]),
            "end-to-end skew did not improve")
    model = channel.device.vendor(archive)
    freq = np.union1d(model[0], FREQ)
    responses = channel.cases(data, profiles, near, far, model, freq)
    samples = np.searchsorted(freq, FREQ)
    costs = _costs(measured, {k: dict(channel={m: np.array(r["channel"][m])[samples].tolist() for m in
                                              ("phasePMinusNPs", "scd21Abs")}) for k, r in responses.items()})
    new_rank = optimize(rank["costs"] | {rank["winner"]: costs}, weights=WEIGHTS, limits=BOUNDS)
    result = dict(inputs=inputs, parent=source, verified=verified_sha256, request=request_sha256,
                  programs=programs, scikitRF=skrf.__version__, nativeSamples=len(model[0]),
                  mixedOrder=["d1", "d2", "c1", "c2"], mixedOhm=channel.device.MIXED_OHM,
                  projected=grid, geometry=measured, previousLengths=before, lengths=lengths,
                  lineIds=[r["id"] for r in far[1]["lines"][-8:]], references=refs, profiles=profiles,
                  pins=[[p["ports"] for p in group] for group in (near, far)], layerOrder=order,
                  part=channel.device.PART, archive=channel.device.ARCHIVE, frequenciesHz=freq.tolist(),
                  **responses, costs=costs, optimization=new_rank, replanRequired=rank["winner"] != new_rank["winner"],
                  productAcceptance=None, viaDelayPs=None, deviceDelayPs=None, electricalBudgets=None,
                  assumptions=["Planar line delay, matched ports and equal series capacitor models.",
                               "No connector, receiver, bend or folded-arm coupling in the cascade.",
                               "Continuous ideal planes. Actual GND gaps are reported separately."])
    if repour:
        result["repour"] = dict(original=terminal_inputs, receiptSha256=receipt_sha)
        require(repour_only(*repour_args) == (text, reopened, inputs), "changed repour evidence")
    require(read(final) == terminal_board and read(root) == (saved, raw)
            and channel.program_hashes(*scripts) == programs and channel.digest(archive) == channel.device.ARCHIVE
            and channel.digest(verified) == verified_sha256, "changed terminal evidence")
    out.mkdir(parents=True, exist_ok=False)
    content = encode(result)
    (out/"channel.json").write_bytes(content)
    return sha(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("plan", "verify"):
        cmd = sub.add_parser(mode)
        for flag in ["root", "verified", "archive", "out"] + (["final", "decision"] if mode == "verify" else []):
            cmd.add_argument("--"+flag, type=Path, required=True)
        cmd.add_argument("--verified-sha256", required=True)
        if mode == "verify":
            cmd.add_argument("--request-sha256", required=True)
            cmd.add_argument("--repour", nargs=4, metavar=("DIR", "SOURCE_SNAPSHOT_SHA", "RECEIPT_SHA", "SNAPSHOT_SHA"),
                             help="Recompute on a subsequent fill-only copy with independently pinned evidence")
    args = vars(parser.parse_args())
    run = plan if args.pop("mode") == "plan" else verify
    print(run(**args))


if __name__ == "__main__":
    main()
