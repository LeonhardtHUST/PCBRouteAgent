"""Compare 3D capacitance in a fixed window of two saved and independently reopened L1 pairs."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import numpy as np
from shapely import LineString, Point, box

from . import lceda_board_sweep_geometry as geometry
from .lceda_board_sweep_fields import section
from .lceda_coupon_sim import require
from .lceda_native_repair import chain
from .lceda_native_sim_geometry import MIL
from .lceda_pair_field import solve
from .lceda_reference_repair import pad, pad_library, reference_island, track_segments


def protected(before, after, request, nets):
    """Bind the first save to the reviewed pair replacement."""
    pcb = request["pcb"]
    require(before.keys() == after.keys() and all(before[k] == after[k] for k in before if k != pcb),
            "changed documents or footprints")
    a, b = before[pcb], after[pcb]
    removed = request["changes"]["removeLines"]
    added = b.keys()-a.keys()
    require(len(removed) == len(set(removed)) == 2
            and request["changes"] == dict(removeLines=removed, removeVias=[], drills={}, moves={})
            and request["plan"]["unit"] == "mil" and not request["plan"]["vias"]
            and a.keys()-b.keys() == {("LINE", i) for i in removed} and all(k == "LINE" for k, _ in added)
            and all(a[k] == b[k] for k in a.keys() & b.keys()), "changed protected records")
    old, new = [a["LINE", i] for i in removed], [b[k] for k in added]
    require(all(r["locked"] is False and r["layerId"] == 1 and r["netName"] in nets for r in old+new)
            and {r["netName"] for r in old} == {r["netName"] for r in new} == set(nets), "wrong pair replacement")

    def group(rows):
        return Counter(tuple(sorted(r.items())) for r in rows)

    actual = [dict(layer=r["layerId"], width=r["width"], net=r["netName"], x1=r["startX"], y1=r["startY"],
                   x2=r["endX"], y2=r["endY"]) for r in new]
    require(group(actual) == group(request["plan"]["lines"]), "different replacement geometry")


def repoured(before, after, origin, final, review, evidence):
    """Allow one reviewed return via in a separate full repour after the pair edit."""
    pcb = origin["pcb"]
    digest = hashlib.sha256(review).hexdigest()
    spec = json.loads(review)
    receipt = json.loads((evidence/"repour.json").read_bytes())
    binding = dict(board=origin["board"], snapshot=origin["snapshot"], pcb=pcb, returnVia=digest)
    via = receipt["returnVia"]
    require(binding == json.loads((evidence/"request.json").read_bytes())
            and receipt["clean"] is True and receipt["saved"] == final["board"]
            and receipt["original"] == spec["savedSha256"] == origin["board"] and via["review"] == digest
            and spec["reopenedSha256"] == origin["snapshot"] and spec["pcb"] == pcb
            and spec["referenceNet"] == "GND" and spec["copperOrder"] == origin["copper"], "unbound repour")
    a, b = before[pcb], after[pcb]
    key = "VIA", via["id"]
    require(before.keys() == after.keys() and all(before[k] == after[k] for k in before if k != pcb)
            and b.keys()-a.keys() == {key} and a.keys() <= b.keys()
            and all(k[0] == "POURED" or a[k] == b[k] for k in a)
            and receipt["rebuilt"] == sum(kind == "POUR" for kind, _ in b), "changed protected records in repour")
    v, plan = b[key], spec["candidate"]
    require(v["netName"] == "GND" and v["viaType"] == "NORMAL" and v["locked"] is False
            and v["unusedInnerLayers"] == plan["unusedInnerLayers"] == [] and plan["layers"] == [1, 2]
            and all(v[field] == via[name] == plan[name+"Mil"] for field, name in (
                ("centerX", "x"), ("centerY", "y"), ("holeDiameter", "drill"), ("viaDiameter", "diameter"))),
            "unverified repour via")
    return dict(**binding, viaId=via["id"], rebuilt=receipt["rebuilt"])


def load(root, request, nets, domains, baseline, *, covered_pair=False):
    board, = (root/"project/pcb").glob("*.epcb2")
    saved = board.read_bytes()
    raw = (root/"evidence/reopened.json").read_bytes()
    hashes = dict(board=hashlib.sha256(saved).hexdigest(), snapshot=hashlib.sha256(raw).hexdigest())
    require(not baseline or all(request[k] == v for k, v in hashes.items()), "unbound baseline")
    receipt = json.loads((root/"evidence/disk.json").read_bytes())
    require(receipt["explicit"] is True and receipt["sha256"] == hashes["board"], "missing or stale save")
    saved_at, reopened_at = [json.loads((root/"evidence"/(name+"-intent.json")).read_bytes())
                             for name in ("save", "reopened")]
    require(json.loads((root/"evidence/save.json").read_bytes()) is True
            and saved_at["binding"] == reopened_at["binding"] and saved_at["binding"]["pcb"] == request["pcb"]
            and saved_at["binding"]["project"]
            and all(saved_at[k] and reopened_at[k] and saved_at[k] != reopened_at[k] for k in ("session", "renderer")),
            "missing independent reopen")
    snapshot = json.loads(raw)
    data, stack, order, pours, proof = geometry.extract(saved.decode(), snapshot)
    require(proof["pcb"] == request["pcb"] and not proof["ratlines"] and not proof["drcCategories"]
            and len(order) >= 5 and set(nets) | {"GND"} <= data.keys(), "invalid board or pair")
    profile = section(stack, order, 1)
    require(profile and stack[order[3]].get("permittivity"), "unknown substrate")
    profile = {k: profile[k] for k in ("height_mm", "thickness_mm", "ground_mm", "mask_mm", "mask_dk", "dk")}
    profile["lower_dk"] = stack[order[3]]["permittivity"]
    pcb, docs = geometry.documents(saved.decode())
    paths, pins = [], []
    for name in nets:
        leg = data[name]
        require(len(leg["pads"]) == 2 and not leg["vias"] and not leg["pours"]
                and all(r["layer"] == 1 for r in leg["lines"])
                and all(p["Layer"] == 1 and not p["diskHole"] for p in leg["pads"])
                and {r["id"] for r in leg["lines"]} ==
                {r["PrimitiveId"] for r in snapshot["state"]["Line"] if r["Net"] == name}, "incomplete top pair")
        trace = chain(track_segments(leg))
        lands = [shape.buffer(radius-error) for shape, radius, error in map(pad, leg["pads"])]
        require(lands[0].disjoint(lands[1]) and all(any(land.contains(Point(trace.coords[i])) for i in (0, -1))
                and all(domain.disjoint(land) for domain in domains) for land in lands),
                "invalid terminations or launch in window")
        paths.append(trace)
        pins.append(sorted(p["pin"] for p in leg["pads"]))
    width, = {r["widthMil"] for n in nets for r in data[n]["lines"]}
    vertices = LineString([p for path in paths for p in path.coords])
    plane, pin = reference_island(data["GND"], order[2], pours, vertices, pad_library(docs, pcb))
    require(all(plane.covers(p) for p in paths), "missing centre reference")
    evidence = dict(**hashes, pcb=pcb, independentReopen=True, copper=order[::2], lines=proof["diskLines"], nets=len(data),
                    referencePin=pin, pins=pins, maskDkKnown=bool(stack[5].get("permittivity")),
                    ratlines=proof["ratlines"], drc=proof["drcCategories"], lengthsMm=[p.length*MIL for p in paths])
    ground = [r for (k, _), r in docs[pcb].items() if k == "VIA" and r["netName"] == "GND"]
    models = []
    for domain in domains:
        local = [p.intersection(domain) for p in paths]
        axes = (0, 1) if covered_pair else (1,)
        require(any(all(isinstance(p, LineString) and not p.is_empty and p.bounds[i::2] == domain.bounds[i::2]
                        for p in local) for i in axes), "pair does not cross the full window")
        margins = [(plane.boundary.distance(p)-width/2)*MIL for p in local]
        require(min(margins) < 0 if baseline and not covered_pair else min(margins) >= 0, "unexpected reference coverage")
        vias = []
        for via in ground:
            x, y, d = via["centerX"], via["centerY"], via["viaDiameter"]
            if domain.distance(Point(x, y)) <= d/2:
                require(order[2] not in via["unusedInnerLayers"], "no reference land")
                vias.append((x, y, d, via["holeDiameter"]))
        clip = domain.intersection(plane)
        model = dict(paths=paths, plane=clip, profile=profile, width=width, vias=sorted(vias))
        details = dict(tracesMil=[list(p.coords) for p in local], edgeMarginsMm=margins, planeAreaMm2=clip.area*MIL**2)
        models.append((model, details))
    return docs, models, evidence


def compare(before, after, request, bounds_mil, out, repour=None):
    """Verify the board pair once. Solve one independent volume at a time."""
    require(len(out) == len(bounds_mil) and len(set(out)) == len(out), "one output per window")
    require(all(x+30 < u and y < v for x, y, u, v in bounds_mil), "invalid bounds")
    domains = [box(*b) for b in bounds_mil]
    raw = request.read_bytes()
    request = json.loads(raw)
    nets = sorted({r["net"] for r in request["plan"]["lines"]}, reverse=True)
    require(len(nets) == 2 and nets[0].endswith("_P") and nets[1] == nets[0][:-1]+"N", "expected _P and _N")
    old, left, base = load(before, request, nets, domains, True)
    new, right, candidate = load(repour[0] if repour else after, request, nets, domains, False)
    protected(old, new, request, nets)
    del old
    if repour:
        intermediate, origin = new, candidate
        new, right, candidate = load(after, request, nets, domains, False)
        candidate["repour"] = repoured(intermediate, new, origin, candidate, repour[1].read_bytes(), after/"evidence")
        del intermediate
    del new
    require(all(base[k] == candidate[k] for k in ("referencePin", "pins", "copper", "nets")),
            "changed pair terminals or stack")
    for domain, (a, first), (b, last), path in zip(domains, left, right, out, strict=True):
        require(all(a[k] == b[k] for k in ("vias", "profile", "width")), "changed pair conditions")
        fields = {}
        cases = evaluate(a, b, domain, fields)
        report = dict(request=hashlib.sha256(raw).hexdigest(), before=base | first, after=candidate | last, nets=nets,
                      profile=a["profile"], widthMil=a["width"], groundViasMil=a["vias"], cases=cases,
                      productAcceptance=None, assumptions=[
                          "Static P,N unit drives with grounded adjacent island and verified vias. Insulating box.",
                          "Air-filled bores with PEC walls. Mask Dk 3.5 when unknown. Lower dielectric extends below L2.",
                          "No unrelated copper, deeper layers, losses, wave ports, material tolerances or product limits."])
        save(path, report, fields)


def evaluate(a, b, domain, fields):
    x, y, u, v = domain.bounds
    cases = {}
    guides = a["paths"] + b["paths"]
    for name, fine, wall, tetra in (("coarse", False, 10, False), ("fine", True, 10, False),
                                    ("narrow", True, 6, False), ("tetra", False, 10, True)):
        window = box(x+15, y, u-15, v) if name == "narrow" else domain
        p, q = [solve(domain=window, fine=fine, wall=wall, tetra=tetra, guides=guides,
                      capture=fields.setdefault(key, {}) if name == "fine" else None, **model)
                for key, model in (("before", a), ("after", b))]
        cases[name] = dict(boundsMil=window.bounds, wallHeights=wall, before=p, after=q,
                           delta={k: q[k]-p[k] for k in ("Cdd_fF", "Ccc_fF", "Cdc_fF")})
    return cases


def save(out, result, fields):
    result["fields"] = {}
    for label, data in fields.items():
        path = out.with_suffix("."+label+".npz")
        with path.open("xb") as stream:
            np.savez_compressed(stream, **data)
        result["fields"][label] = dict(file=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with out.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "request"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--bounds-mil", type=float, nargs=4, required=True, action="append",
                        metavar=("X0", "Y0", "X1", "Y1"))
    parser.add_argument("--out", type=Path, required=True, action="append")
    parser.add_argument("--repour", type=Path, nargs=2, metavar=("PAIR_COPY", "VIA_REVIEW"))
    compare(**vars(parser.parse_args()))
