"""Choose and verify a native transition using fixed-cutout SI and plane DC solves."""
from __future__ import annotations

import argparse
import json
import math
from functools import lru_cache
from pathlib import Path

from shapely import Point

from route_agent.integrations.lceda import feedback, transition
from route_agent.integrations.lceda.feedback import optimize

from . import lceda_native_transition as native
from . import lceda_return as peec
from . import lceda_transition_pdn as pdn
from . import lceda_transition_si as traces
from . import lceda_via_feedback as via
from .lceda_coupon_sim import digest, require
from .lceda_native_transition import Transition, encode, read, saved_write, sha, updated


def _rank_sites(costs, limits):
    """Retain the two feasible extremes and their balanced compromise."""
    weights = dict(resistanceMicroOhm=1, distanceMm=1)
    rank = optimize(costs, weights=weights, limits={k: limits[k] for k in weights if k in limits})
    front = rank["frontier"]
    keys = {min(front, key=lambda k: (costs[k][m], k)) for m in weights}
    return rank, sorted(keys | {rank["winner"]})


def _sites(root, saved, snap, config):
    """Screen all common points before the more expensive 3D solves."""
    settings = config["return"]
    reviews = via._reviews(saved, snap, config["route"]["pair"], settings["maxMm"], settings["sizeMil"],
                           lambda points: points)
    first = reviews[0]
    centre, window = via._window(settings["windowMil"])
    # The independent readback uses smaller fixed windows as well. Every
    # candidate must fit those electrodes, even if the planning window is wider.
    for review in reviews:
        v = review["candidate"]
        via.dc._window_center(Point(v["xMil"], v["yMil"]), v["diameterMil"], centre)
    docs, info, local = via.dc._read(root, first, True, centre)
    radii = pdn.calibration(docs[first["pcb"]], json.loads(snap)["rules"]["config"], first, settings["calibrationVia"])
    solve = lru_cache(maxsize=16)(via._solve)
    baseline = via._pdn(local, window, solve)
    costs, index = {}, {}
    for review in reviews:
        require(set(review["affectedPours"]) == local.keys(), "incomparable supply pours")
        v = review["candidate"]
        point = Point(v["xMil"] - centre[0], v["yMil"] - centre[1])
        power = via._pdn(local, window, solve, cut=(point, radii), baseline=baseline)
        metrics = dict(resistanceMicroOhm=max(max(p["deltaMicroOhm"].values()) for p in power),
                       distanceMm=max(v["distanceMm"], review["mate"]["distanceMm"]))
        key = sha(encode(review))
        costs[key], index[key] = metrics, (review, power)
    rank, keys = _rank_sites(costs, config["limits"])
    return dict(source=info, baseline=baseline, radiiMil=radii, screen=rank), {k: index[k] for k in keys}


def _routes(ctx, data):
    paths = [peec.route(data[name]) for name in ctx.pair]
    result = traces.analyze(paths, ctx.stack, ctx.order, pad_regions=traces.regions(data, ctx.pair))
    require(result["numericalAgreement"], "unresolved trace solve")
    return result


def _si(ctx, data, model, anchors, candidate=None):
    return [via._si(data, ctx.stack, ctx.order, ctx.pair, ctx.planes, model["wallUm"], margin,
                    candidate, envelope_mil=model["envelopeMil"], anchors=anchors)
            for margin in (model["marginMm"], model["checkMarginMm"])]


def _matched(bare, added):
    """Compare a fixed pair with and without one barrel on identical reference meshes."""
    require(len(bare) == len(added) == 2 and bare[0]["marginMm"] != bare[1]["marginMm"], "need two windows")
    require(all(bare[0][k] == bare[1][k] for k in ("pair", "paths", "referenceAnchorsMil", "dk")),
            "different pair or anchors between PEEC windows")
    peak = rise = 0.
    barrels = []
    for old, new in zip(bare, added, strict=True):
        require(all(old[key] == new[key] for key in ("marginMm", "pair", "paths", "referenceAnchorsMil",
                                                     "referenceContactsMil", "referenceCopper", "dk"))
                and old["referenceAnchorsMil"] and len(new["returnVias"]) == len(old["returnVias"])+1
                and all(v in new["returnVias"] for v in old["returnVias"]), "unmatched PEEC comparison")
        extra, = [v for v in new["returnVias"] if v not in old["returnVias"]]
        require((extra["X"], extra["Y"]) in map(tuple, old["referenceAnchorsMil"]), "unanchored barrel")
        barrels.append(extra)
        for report in (old, new):
            require([m["pitchMm"] for m in report["meshes"]] == peec.PITCH_MM
                    and all([c["hz"] for c in m["checks"]] == peec.FREQUENCIES for m in report["meshes"])
                    and len(report["meshScd21Abs"]) == len(peec.PITCH_MM)
                    and all(len(row) == len(peec.FREQUENCIES) and all(0 <= x < math.inf for x in row)
                            for row in report["meshScd21Abs"]), "missing matched grid response")
        for a, b in zip(old["meshScd21Abs"][-2:], new["meshScd21Abs"][-2:], strict=True):
            peak = max(peak, *b)
            rise = max(rise, *(y-x for x, y in zip(a, b, strict=True)))
    require(barrels[0] == barrels[1], "different return via between PEEC windows")
    return dict(conversion=peak, conversionRise=rise)


def _costs(plan, line, transition, power, review, target):
    pitch = plan["lines"][0]["width"] + plan["gapMil"]
    trunk = [s for s in line["sections"] if s["layer"] == plan["layer"] and s["pitchMil"] is not None
             and abs(s["pitchMil"] - pitch) < .0002 and s["lengthMm"] >= plan["projectedOverlapMil"]*.0254 - 1e-7]
    require(len(trunk) == 1, "missing coupled section in field solve")
    return dict(conversion=max(transition["scd21Abs"]), skewMm=plan["skewAfterMm"],
                skewPs=line["skewPs"], reflection=max(line["sdd11Abs"]),
                impedanceErrorOhm=abs(trunk[0]["zDiffOhm"] - target),
                uncoupledMm=max(plan["uncoupledMm"]),
                resistanceMicroOhm=max(max(p["deltaMicroOhm"].values()) for p in power),
                distanceMm=max(review["candidate"]["distanceMm"], review["mate"]["distanceMm"]))


def plan(root, config, out):
    """Generate the pair and via evidence together, without modifying any project."""
    out.mkdir(parents=True, exist_ok=False)
    saved, snap = read(root)
    pdn_report, sites = _sites(root, saved, snap, config)
    via._write(out / "screen.json", pdn_report)
    ctx = Transition(saved, snap, **config["route"])
    shapes, dropped = ctx.candidates(config["grid"])
    model = config["model"]
    require(0 < model["marginMm"] != model["checkMarginMm"] > 0, "need distinct PEEC margins")
    anchors = sorted((v["xMil"], v["yMil"]) for v in (r["candidate"] for r, _ in sites.values()))
    baseline = dict(line=_routes(ctx, ctx.data), transition=_si(ctx, ctx.data, model, anchors))
    via._write(out / "baseline.json", baseline)
    requests, costs, results, rejected = {}, {}, {}, {}
    for shape in shapes:
        req = ctx.request(shape)
        data = updated(ctx.data, ctx.pair, shape)
        ctx.measure(data, req, shape["gapMil"])
        geometry = sha(encode(req))
        line = _routes(ctx, data)
        requests[geometry] = req
        bare = _si(ctx, data, model, anchors)
        for key, (review, power) in sites.items():
            name = geometry + "/" + key
            if not ctx.compatible(data, review):
                rejected[name] = "incompatible via and tracks"
                continue
            response = _si(ctx, data, model, anchors, review["candidate"])
            costs[name] = _costs(shape, line, response[0], power, review, model["targetOhm"]) | _matched(bare, response)
            results[name] = dict(geometry=shape, line=line, bare=bare, transition=response, power=power)
            print(name, costs[name], flush=True)
    rank = optimize(costs, weights=config["weights"], limits=config["limits"])
    winner = rank["winner"]
    geometry, key = winner.split("/")
    gap = results[winner]["geometry"]["gapMil"]
    selection = dict(source=ctx.source, transition=ctx.limits, gapMil=gap, config=config, referenceAnchorsMil=anchors,
                     selected=dict(pairSha256=geometry, reviewSha256=key), optimization=rank,
                     excluded=rejected, shapeScreen=dropped, applied=False, productAcceptance=None)
    via._write(out / "results.json", results)
    require(read(root) == (saved, snap), "native baseline changed")
    (out / "review.json").write_bytes(encode(sites[key][0]))
    frozen = encode(selection)
    (out / "selection.json").write_bytes(frozen)
    request = encode(dict(requests[geometry], selectionSha256=sha(frozen)))
    (out / "request.json").write_bytes(request)
    return sha(request)


def _bound(folder, expected):
    raw = (folder / "request.json").read_bytes()
    selection = (folder / "selection.json").read_bytes()
    review = (folder / "review.json").read_bytes()
    request, decision, spec = map(json.loads, (raw, selection, review))
    require(sha(raw) == expected and request["selectionSha256"] == sha(selection), "unbound route decision")
    proposal = {k: v for k, v in request.items() if k != "selectionSha256"}
    a, b = sha(encode(proposal)), sha(review)
    rank = decision["optimization"]
    config = decision["config"]
    matched = "referenceAnchorsMil" in decision
    require(matched == bool(decision.get("referenceAnchorsMil")) == ("checkMarginMm" in config.get("model", {}))
            and all(("conversionRise" in v) == matched for v in rank["costs"].values()), "mixed PEEC grid versions")
    check = optimize(rank["costs"], weights=config["weights"], limits=config["limits"])
    require(encode(check) == encode(rank) and rank["winner"] == a + "/" + b
            and decision["selected"] == dict(pairSha256=a, reviewSha256=b)
            and decision["productAcceptance"] is None and decision["applied"] is False
            and decision["source"] == {k: request[k] for k in ("pcb", "board", "snapshot")}
            == dict(board=spec["savedSha256"], snapshot=spec["reopenedSha256"], pcb=spec["pcb"])
            and config["route"]["pair"] == [spec["net"], spec["mate"]["net"]], "wrong selected transition")
    return request, decision, spec


def _verified_lines(root, request, expected, saved, spec):
    evidence = root / "evidence"
    receipt = json.loads((evidence / "repair-verified.json").read_bytes())
    intent = json.loads((root/"repair-intent.json").read_bytes())
    prepared = json.loads((evidence/"request.json").read_bytes())
    require(receipt["request"] == expected and receipt["baseline"] == request["board"]
            and intent == dict(request=expected, original=request["board"], prepared=receipt["original"])
            and prepared == dict(pcb=spec["pcb"], board=receipt["original"], plan=request["plan"])
            and receipt["added"] == len(request["plan"]["lines"]), "unverified line save")
    return set(saved_write(root, dict(pcb=spec["pcb"], board=sha(saved)), receipt)["ids"])


def _protected(before, after, request, added):
    # Check every original record. Transition.measure separately orders and
    # checks every replacement segment against the frozen plan and geometry.
    pcb = request["pcb"]
    old, new = before[pcb], after[pcb]
    removed = request["changes"]["removeLines"]
    require(before.keys() == after.keys() and all(before[k] == after[k] for k in before if k != pcb)
            and request["changes"] == dict(removeLines=removed, removeVias=[], drills={}, moves={})
            and len(removed) == len(set(removed)) == 2
            and old.keys() - new.keys() == {("LINE", k) for k in removed}
            and new.keys() - old.keys() == {("LINE", k) for k in added}
            and len(added) == len(request["plan"]["lines"])
            and all(old[k] == new[k] for k in old.keys() & new.keys())
            and all(new["LINE", k]["locked"] is False for k in added), "unexpected protected copper change")


def _updated_review(saved, snap, spec, sections):
    """The routes changed. Only the checked projection, inventory and source hashes may follow."""
    v = spec["candidate"]
    bound, = via._reviews(saved, snap, [spec["net"], spec["mate"]["net"]], spec["trialMaxMm"],
                          (v["diameterMil"], v["drillMil"]), lambda sites: [(v["xMil"], v["yMil"])])
    moving = {"savedSha256", "reopenedSha256", "protected", "rejectedSites", "referenceSections"}
    require(bound.keys() == spec.keys() and all(spec[k] == bound[k] for k in spec.keys() - moving)
            and bound["referenceSections"] == sections[spec["net"]], "changed return site or reference")
    return bound


def rebind(before, routed, folder, expected):
    """Re-run the return review after a separate, authenticated pair-only save."""
    request, decision, spec = _bound(folder, expected)
    config = decision["config"]
    original, snapshot = read(before)
    ctx = Transition(original, snapshot, **config["route"])
    require(ctx.source == decision["source"] and ctx.limits == decision["transition"], "stale baseline or rules")
    saved, snap = read(routed)
    ids = _verified_lines(routed, request, expected, saved, spec)
    _protected(peec.geometry.documents(original.decode())[1], peec.geometry.documents(saved.decode())[1], request, ids)
    data, stack, order, _, proof = peec.geometry.extract(saved.decode(), json.loads(snap))
    require(ctx.order == order and ctx.stack == stack and ctx.data.keys() == data.keys()
            and not proof["ratlines"] and not proof["drcCategories"] and ctx.compatible(data, spec), "changed stack or DRC")
    measured = ctx.measure(data, request, decision["gapMil"])
    projection = ctx.projection(data)
    rebound = _updated_review(saved, snap, spec, projection)
    return rebound, dict(request=expected, board=sha(saved), snapshot=sha(snap), measured=measured,
                         projection=projection, reviewSha256=sha(encode(rebound)), productAcceptance=None)


def _rescore(rank, measured):
    """Share the reopened DC result by site and the planar solution by route.

    Only PEEC conversion depends on both. Assigning a slightly different DC
    value to just one route at a shared site can break a tie on mesh noise.
    """
    route, site = rank["winner"].split("/")
    costs = {}
    for name, forecast in rank["costs"].items():
        path, hole = name.split("/")
        row = costs[name] = forecast.copy()
        if hole == site:
            for key in ("resistanceMicroOhm", "distanceMm"):
                row[key] = measured[key]
        if path == route:
            for key in ("skewMm", "skewPs", "reflection", "impedanceErrorOhm", "uncoupledMm"):
                row[key] = measured[key]
        if name == rank["winner"]:
            row["conversion"] = measured["conversion"]
            if "conversionRise" in row:
                row["conversionRise"] = measured["conversionRise"]
    failures = [k for k, v in rank["limits"].items() if measured[k] > v]
    return failures, None if failures else optimize(costs, weights=rank["weights"], limits=rank["limits"])


def _readback_anchors(anchors, candidate, via_id, vias):
    """Use the reopened barrel coordinate in every mesh, never move physical copper."""
    planned = [candidate["xMil"], candidate["yMil"]]
    matches = [v for v in vias if v["PrimitiveId"] == via_id]
    require(anchors.count(planned) == 1 and len(matches) == 1 and matches[0]["Net"] == "GND",
            "missing or ambiguous return anchor")
    actual = [matches[0]["X"], matches[0]["Y"]]
    # The editor can serialize a decimal coordinate as the adjacent binary64.
    # Keeping both would insert a zero-width cell at the same physical site.
    require(all(math.isfinite(a) and math.isfinite(b) and math.nextafter(a, b) == b
                for a, b in zip(planned, actual)), "return anchor moved")
    return [actual if xy == planned else xy for xy in anchors]


def verify(before, routed, final, folder, expected, review, out, *, check_margin_mm):
    """Compare original, pair-only and repoured copper under common physical assumptions."""
    modules = (feedback, transition, native, native.geometry, native.returns, pdn, pdn.dc,
               peec, peec.peec, traces, traces.microstrip, traces.lceda_pair_field, via)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    request, decision, _ = _bound(folder, expected)
    rebound, receipt = rebind(before, routed, folder, expected)
    require(review.read_bytes() == encode(rebound), "return review differs from selected pair")
    cfg = decision["config"]
    model = cfg["model"]
    require(0 < check_margin_mm != model["marginMm"], "need distinct PEEC margins")
    # Older RF24 decisions have only independent meshes. Replay their original
    # scoring without treating their via deltas as matched-grid evidence.
    anchors = decision.get("referenceAnchorsMil", ())
    require(not anchors or check_margin_mm == model["checkMarginMm"], "changed PEEC margin")
    power = pdn.compare(routed, review, cfg["return"]["calibrationVia"], cfg["return"]["windowMil"], final)
    if anchors:
        _, snapshot = read(final)
        require(sha(snapshot) == power["after"]["snapshot"], "changed return snapshot")
        anchors = _readback_anchors(anchors, rebound["candidate"], power["binding"]["viaId"],
                                    json.loads(snapshot)["state"]["Via"])
    out.mkdir(parents=True, exist_ok=False)
    via._write(out / "pdn.json", power)
    stages = {}
    for label, root in (("original", before), ("lines", routed), ("repoured", final)):
        board, snapshot = read(root)
        data, stack, order, pours, proof = peec.geometry.extract(board.decode(), json.loads(snapshot))
        info = dict(board=sha(board), snapshot=sha(snapshot), pcb=proof["pcb"])
        binding = dict(original=decision["source"], lines=receipt, repoured=power["after"])[label]
        require(all(info[k] == binding[k] for k in ("board", "snapshot"))
                and info["pcb"] == request["pcb"] and not proof["drcCategories"] and not proof["ratlines"],
                "changed stage or missing diagnostics")
        planes = peec.planes(data, order, pours, "GND")
        pair = cfg["route"]["pair"]
        paths = [peec.route(data[name]) for name in pair]
        line = traces.analyze(paths, stack, order, pad_regions=traces.regions(data, pair))
        require(line["numericalAgreement"], "trace solver discrepancy")
        responses = []
        for margin in (model["marginMm"], check_margin_mm):
            report, arrays = peec.analyze(data, stack, order, pair, "GND", planes, model["wallUm"], margin,
                                          envelope_mil=model["envelopeMil"], reference_anchors_mil=anchors,
                                          all_pitches=bool(anchors))
            if anchors:
                via.record_grid(report, arrays, data, pair, planes, margin, model["envelopeMil"])
            require(report["algebraAgreement"] and report["refinementAgreement"], "return current discrepancy")
            if label == "repoured":
                require(power["binding"]["viaId"] in arrays["viaIds"], "return missing from solved network")
            responses.append(report)
            if margin == model["marginMm"]:
                # Ports are P input, P output, N input, N output. Keep the
                # complex matrix and mesh for independent network checks.
                import numpy as np
                np.savez_compressed(out / f"{label}.npz", **arrays, hz=peec.FREQUENCIES)
        stages[label] = dict(source=info, nets=len(data), lines=proof["diskLines"], vias=proof["sourceCounts"]["VIA"],
                             ports=[p["ports"] for p in paths], line=line, transition=responses,
                             conversionSensitivity=dict(
                                 lastMeshDelta=[r["meshes"][-1]["maxDeltaScd21"] for r in responses],
                                 maxMarginDelta=max(abs(a-b) for a, b in zip(
                                     responses[0]["scd21Abs"], responses[1]["scd21Abs"], strict=True))))
        require(all(traces.same_ports(a, b, cfg["route"]["layer"]) for a, b in
                    zip(stages["original"]["ports"], stages[label]["ports"], strict=True))
                and (label != "repoured" or stages["lines"]["ports"] == stages[label]["ports"]),
                "changed port order or position")
        print(label, line["skewPs"], responses[0]["scd21Abs"], flush=True)
    shape = dict(receipt["measured"], lines=request["plan"]["lines"])
    result = stages["repoured"]
    metrics = _costs(shape, result["line"], result["transition"][0], power["linear"][-1]["reopened"],
                     rebound, model["targetOhm"])
    if anchors:
        metrics.update(_matched(stages["lines"]["transition"], result["transition"]))
    rank = decision["optimization"]
    forecast = rank["costs"][rank["winner"]]
    limit_failures, revised = _rescore(rank, metrics)
    if revised:
        via._write(out / "rescored.json", revised)
    for label, root in (("original", before), ("lines", routed), ("repoured", final)):
        source = stages[label]["source"]
        require(tuple(map(sha, read(root))) == (source["board"], source["snapshot"]), "changed board during solve")
    require(hashes == {p.name: digest(p) for p in programs} and digest(review) == power["reviewSha256"]
            and _bound(folder, expected)[:2] == (request, decision), "changed solver or transition inputs")
    summary = dict(stages=stages, routed=receipt, binding=power["binding"], pdn=power["summary"], model=model,
                   programs=hashes, request=expected, outputs={p.name: digest(p) for p in sorted(out.iterdir())},
                   peecHz=peec.FREQUENCIES, forecast=forecast, measuredGeometryCosts=metrics,
                   limitFailures=limit_failures, predictedWinner=rank["winner"],
                   rescoredWinner=revised and revised["winner"],
                   replanRequired=bool(limit_failures or revised["winner"] != rank["winner"]),
                   productAcceptance=None)
    via._write(out / "verified.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("plan", "rebind", "verify"):
        p = sub.add_parser(mode)
        for k in ("before", "out"):
            p.add_argument("--" + k, type=Path, required=True)
        if mode == "plan":
            p.add_argument("--config", type=Path, required=True)
        else:
            p.add_argument("--decision", type=Path, required=True)
            p.add_argument("--routed", type=Path, required=True)
            p.add_argument("--request-sha256", required=True)
        if mode == "verify":
            p.add_argument("--final", type=Path, required=True)
            p.add_argument("--review", type=Path, required=True)
            p.add_argument("--check-margin-mm", type=float, required=True)
    args = parser.parse_args()
    if args.mode == "plan":
        print(plan(args.before, json.loads(args.config.read_bytes()), args.out))
    elif args.mode == "rebind":
        rebound, receipt = rebind(args.before, args.routed, args.decision, args.request_sha256)
        args.out.mkdir(parents=True, exist_ok=False)
        via._write(args.out / "readback.json", receipt)
        (args.out / "review.json").write_bytes(encode(rebound))
        print(receipt["reviewSha256"])
    else:
        report = verify(args.before, args.routed, args.final, args.decision, args.request_sha256, args.review, args.out,
                        check_margin_mm=args.check_margin_mm)
        print("replanRequired", report["replanRequired"])


if __name__ == "__main__":
    main()
