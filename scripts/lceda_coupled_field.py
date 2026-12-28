"""Evaluate constant-gap pair candidates in a common finite 3-D electrostatic window."""
import argparse
import hashlib
import json
from pathlib import Path

from shapely import LineString, box

from . import lceda_pair_field_native as native
from .lceda_coupon_sim import require


def signature(q):
    return hashlib.sha256(json.dumps(q, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _project(rows, path, domain, width):
    """Only the variable middle of the replacement may lie inside the comparison window."""
    trace = LineString([(r["x1"], r["y1"]) for r in rows] + [(rows[-1]["x2"], rows[-1]["y2"])])
    chord = LineString([trace.coords[0], trace.coords[-1]])
    require(chord.intersection(domain).equals(path.intersection(domain)) and
            domain.contains(LineString(trace.coords[1:-1]).buffer(width/2)) and
            trace.intersection(domain).geom_type == "LineString", "edit not contained in field window")
    return trace, (trace.length-chord.length)*native.MIL


def fields(model, routes, window, *, fine):
    inputs = {k: v for k, v in model.items() if k != "paths"}
    results = [native.solve(**inputs, domain=window, paths=paths, guides=model["paths"] + routes,
                            fine=fine, wall=10.) for paths in (model["paths"], routes)]
    before, after = results
    require(before["meshSha256"] == after["meshSha256"], "different electric field meshes")
    return dict(before=before, after=after, deltaCddFf=after["Cdd_fF"]-before["Cdd_fF"],
                imbalance=abs(after["Cdc_fF"])/after["Cdd_fF"])


def evaluate(root, requests, gap_mil, window_mil, *, reopened=None, repour=None):
    from pcb_world.lceda.detour import validate_coupled

    require(requests and (not reopened or len(requests) == 1), "expected pair candidates")
    require(not repour or reopened, "missing pair-only reopen")
    first = requests[0]
    names = [r["net"] for r in first["plan"]["lines"][::5]]
    domain = box(*window_mil)
    docs, [(model, geometry)], source = native.load(root, first, names, [domain], True, covered_pair=True)
    saved, = (root/"project/pcb").glob("*.epcb2")
    raw = saved.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == source["board"], "changed field source")
    out = []
    for q in requests:
        require(all(q[k] == first[k] for k in ("board", "snapshot", "pcb", "changes")), "different candidate scope")
        plan = q["plan"]
        originals = validate_coupled(raw, q["pcb"], q["changes"], plan, gap_mil=gap_mil)
        require([r["netName"] for r in originals] == names, "different candidate nets")
        routes, lengths = [], []
        for i, path in enumerate(model["paths"]):
            route, extra = _project(plan["lines"][5*i:5*i+5], path, domain, model["width"])
            require(model["plane"].covers(route.buffer(model["width"]/2).intersection(domain)),
                    "missing candidate reference")
            routes.append(route)
            lengths.append(source["lengthsMm"][i]+extra)
        if reopened:
            final, [(actual, _)], evidence = native.load(reopened, q, names, [domain], False, covered_pair=True)
            native.protected(docs, final, q, names)
            if repour:
                board, review = repour
                intermediate, origin = final, evidence
                final, [(actual, _)], evidence = native.load(board, q, names, [domain], False, covered_pair=True)
                evidence["repour"] = native.repoured(intermediate, final, origin, evidence,
                                                      review.read_bytes(), board/"evidence")
            require(all(evidence[k] == source[k] for k in ("referencePin", "pins", "copper", "nets"))
                    and all(abs(u-v) < 1e-10 for u, v in zip(lengths, evidence["lengthsMm"], strict=True))
                    and all(actual[k] == model[k] for k in ("vias", "profile", "width"))
                    and actual["plane"].equals(model["plane"])
                    and all(p.intersection(domain).equals(t.intersection(domain))
                            for p, t in zip(actual["paths"], routes, strict=True)), "changed field geometry")
            model = dict(actual, paths=model["paths"])
        cases = {level: fields(model, routes, domain, fine=level=="fine") for level in ("coarse", "fine")}
        out.append(dict(pairSha256=signature(q), lengthsMm=lengths, skewMm=abs(lengths[0]-lengths[1]),
                        extraMm=sum(lengths)-sum(source["lengthsMm"]), **cases))
    return dict(source=source, windowMil=window_mil, gapMil=gap_mil, nets=names, baseline=geometry,
                reopened=evidence if reopened else None, candidates=out, productAcceptance=None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--before", required=True, type=Path)
    p.add_argument("--reopened", type=Path)
    p.add_argument("--repour", type=Path, nargs=2, metavar=("FINAL", "REBOUND_REVIEW"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--window-mil", type=float, nargs=4, required=True)
    p.add_argument("--gap-mil", type=float, required=True)
    p.add_argument("requests", nargs="+", type=Path)
    args = p.parse_args()
    result = evaluate(args.before, [json.loads(f.read_bytes()) for f in args.requests],
                      args.gap_mil, args.window_mil, reopened=args.reopened, repour=args.repour)
    with args.out.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
