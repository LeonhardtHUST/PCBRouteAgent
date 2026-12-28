"""Compare local single-ended sections across a repaired outer-layer reference gap."""

import argparse
import hashlib
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve
from shapely import LineString, Point, get_parts
from shapely.ops import nearest_points

from . import lceda_board_sweep_fields as fields
from . import lceda_board_sweep_geometry as geometry
from .lceda_coupon_sim import require
from .lceda_native_repair import chain
from .lceda_native_sim_geometry import MIL
from .lceda_reference_repair import pad_library, reference_island, track_segments


def grid(stops, density):
    """Grade towards both ends of each span, in units of dielectric height."""
    stops = sorted(set(stops))
    parts = []
    for a, b in pairwise(stops):
        limit = np.arccosh(1 + 10 * (b-a))
        count = max(2, math.ceil(density * limit))
        d = (np.cosh(np.linspace(0, limit, count+1))-1) / 20
        parts.extend((a + d[:-1], b - d[:0:-1]))
    return np.concatenate([*parts, stops[-1:]])


def solve(profile, width_mm, strips_mm, extent, density):
    """Flux balance on the full section. All external boundaries have zero flux."""
    h = profile["height_mm"]
    b, t, m, g = (v/h for v in (width_mm/2, profile["thickness_mm"], profile["mask_mm"], profile["ground_mm"]))
    dk, lower, coating = (profile[k] for k in ("dk", "lower_dk", "mask_dk"))
    require(min(b, t, g) > 0 and m >= 0 and min(dk, lower, coating) >= 1
            and all(math.isfinite(v) for v in (b, t, m, g, dk, lower, coating)), "invalid dielectric or copper")
    # Clip and snap roundoff at the window edges before grading the grid.
    strips = [(-extent if a/h <= -extent + 1e-10 else a/h, extent if z/h >= extent - 1e-10 else z/h)
              for a, z in strips_mm if z/h > -extent + 1e-10 and a/h < extent - 1e-10]
    require(strips and all(a < z for a, z in strips), "no valid reference in section")
    x = grid([-extent, -b-m, -b, b, b+m, extent, *(v for strip in strips for v in strip)], density)
    y = grid([-extent, -1-g, -1, 0, t, m, t+m, extent], density)
    dx, dy = np.diff(x), np.diff(y)[:, None]
    require(np.min(dx) > 0 and np.min(dy) > 0, "unresolvable section")
    signal = (abs(x) <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    ground = np.logical_or.reduce([(a <= x) & (x <= z) for a, z in strips])
    ground = ground & (y[:, None] >= -1-g) & (y[:, None] <= -1)
    free = np.flatnonzero(~(signal | ground))

    def capacitance(eps):
        # Each rectangular cell contributes half its flux weight to each parallel edge.
        horizontal = np.pad(eps*dy/dx/2, ((1, 1), (0, 1)))
        vertical = np.pad(eps*dx/dy/2, ((0, 0), (1, 1)))
        links = diags([(horizontal[1:] + horizontal[:-1]).ravel()[:-1],
                       (vertical[:, 1:] + vertical[:, :-1]).ravel()],
                      [1, len(x)], shape=(signal.size, signal.size))
        links += links.T
        matrix = (diags(np.asarray(links.sum(axis=1)).ravel()) - links).tocsr()
        v = signal.ravel().astype(float)
        v[free] = spsolve(matrix[free][:, free], -(matrix @ v)[free], permc_spec="MMD_AT_PLUS_A")
        return float(epsilon_0 * (v @ (matrix @ v)))

    xc, yc = x[:-1] + dx/2, y[:-1, None] + dy/2
    air = np.where(yc < np.where(abs(xc) < b+m, t+m, m), coating, 1.)
    vacuum = capacitance(1.)
    loaded = capacitance(np.where(yc < -1, lower, np.where(yc < 0, dk, air)))
    require(0 < vacuum <= loaded < math.inf, "invalid capacitance")
    return dict(Z_ohm=1/(c*math.sqrt(vacuum*loaded)), C_F_m=loaded, L_H_m=1/(c*c*vacuum), cells=dx.size*dy.size)


def convergence(profile, width, strips):
    rows = [solve(profile, width, strips, extent, density) for extent, density in ((96, 4), (96, 8), (48, 8))]
    coarse, fine, small = (r["Z_ohm"] for r in rows)
    return dict(stripsMm=strips, coarse=rows[0], fine=rows[1], smallWindow=rows[2],
                meshChangeOhm=abs(fine-coarse), windowChangeOhm=abs(fine-small))


def protected(before, after, request, plan):
    """Only the requested replacement and recomputed POURED bodies may change."""
    key, = request["changes"]["removeLines"]
    old = before["LINE", key]
    require(request["changes"] == dict(removeLines=[key], removeVias=[], moves={}, drills={})
            and not old["locked"] and old["netName"] == plan["net"] and old["layerId"] == 1
            and request["plan"]["unit"] == "mil" and not request["plan"]["vias"], "unsupported repair")
    added = after.keys() - before.keys()
    require(before.keys() - after.keys() == {("LINE", key)} and all(k == "LINE" for k, _ in added)
            and all(k[0] == "POURED" or before[k] == after[k] for k in before.keys() & after.keys()),
            "changed protected records")
    lines = [after[k] for k in added]
    actual = [dict(layer=r["layerId"], width=r["width"], net=r["netName"], x1=r["startX"], y1=r["startY"],
                   x2=r["endX"], y2=r["endY"]) for r in lines]

    def group(rows):
        return Counter(tuple(sorted(r.items())) for r in rows)

    require(lines and all(not r["locked"] and r["netName"] == plan["net"] and r["width"] == old["width"]
                          and r["layerId"] == 1 for r in lines)
            and group(actual) == group(request["plan"]["lines"]), "wrong replacement")
    return old


def load(root, request, plan, baseline):
    board, = (root/"project/pcb").glob("*.epcb2")
    saved = board.read_bytes()
    raw = (root/"evidence/reopened.json").read_bytes()
    hashes = dict(board=hashlib.sha256(saved).hexdigest(), snapshot=hashlib.sha256(raw).hexdigest())
    require(not baseline or all(request[k] == v for k, v in hashes.items()), "unbound baseline")
    receipt = json.loads((root/"evidence/disk.json").read_bytes())
    require(receipt["explicit"] is True and receipt["sha256"] == hashes["board"], "missing or stale save")
    snapshot = json.loads(raw)
    data, stack, order, pours, proof = geometry.extract(saved.decode(), snapshot)
    require(proof["pcb"] == request["pcb"] and not proof["ratlines"] and not proof["drcCategories"]
            and order[2] == plan["referenceLayer"] and plan["reference"] != plan["net"], "invalid board or reference")
    signal = data[plan["net"]]
    path = chain(track_segments(signal))
    require(len(signal["pads"]) == 2 and not signal["vias"] and not signal["pours"]
            and len(signal["lines"]) == len(path.coords)-1 and all(r["layer"] == 1 for r in signal["lines"])
            and len({r["widthMil"] for r in signal["lines"]}) == 1,
            "expected complete top-layer signal")
    _, docs = geometry.documents(saved.decode())
    library = pad_library(docs, proof["pcb"])
    island, pin = reference_island(data[plan["reference"]], order[2], pours, path, library)
    require(pin == plan["referencePin"], "ground terminal changed")
    profile = fields.section(stack, order, 1)
    require(profile and len(order) >= 5 and stack[order[3]].get("permittivity"), "unknown substrate")
    profile = {k: profile[k] for k in ("height_mm", "thickness_mm", "ground_mm", "mask_mm", "mask_dk", "dk")}
    profile["lower_dk"] = stack[order[3]]["permittivity"]
    hashes.update(pcb=proof["pcb"], layers=order[::2], nets=len(data), lines=proof["diskLines"],
                  pins=sorted(p["pin"] for p in signal["pads"]), maskDkKnown=bool(stack[5].get("permittivity")),
                  lengthMm=path.length*MIL, ratlines=proof["ratlines"], drc=proof["drcCategories"])
    return docs[proof["pcb"]], path, island, profile, hashes


def sections(old, before, after, window):
    """Cut at the nearest copper edge of each full-width gap on the original vertical track."""
    x = old["startX"]
    radius = old["width"]/2
    axis = LineString([(x, old["startY"]), (x, old["endY"])])
    require(x == old["endX"] and before[1].covers(axis), "expected a vertical line over the reference")
    gaps = axis.difference(before[1].intersection(axis.buffer(3*radius)).buffer(-radius))
    require(not gaps.is_empty, "no full-width gaps")
    rows = []
    for part in get_parts(gaps):
        boundary = before[1].boundary
        point, edge = nearest_points(part, boundary)
        # For a parallel slot the endpoints can coincide with a transverse edge.
        middle = part.interpolate(.5, normalized=True)
        y = middle.y if middle.distance(boundary) == point.distance(edge) else point.y
        row = dict(yMil=y, gapLengthMm=part.length*MIL)
        for name, (path, plane) in (("before", before), ("after", after)):
            hits = [a for (a, u), (b, v) in pairwise(path.coords) if a == b and min(u, v) < y < max(u, v)]
            require(len(hits) == 1 and plane.contains(Point(hits[0], y)), "ambiguous cut or missing centre reference")
            center, = hits
            cut = LineString([(center-window, y), (center+window, y)])
            strips = sorted(((s.bounds[0]-center)*MIL, (s.bounds[2]-center)*MIL)
                            for s in get_parts(cut.intersection(plane)) if s.length > 0)
            left, right = next((a, b) for a, b in strips if a < 0 < b)
            row[name] = dict(xMil=center, stripsMm=strips, edgeMarginMm=min(-left, right)-radius*MIL)
        rows.append(row)
    return rows


def compare(before, after, request, plan):
    raw = request.read_bytes()
    request, plan = json.loads(raw), json.loads(plan.read_bytes())
    require(plan["request"] == hashlib.sha256(raw).hexdigest(), "wrong request digest")
    base, path, plane, profile, a = load(before, request, plan, True)
    changed, final, copper, other, b = load(after, request, plan, False)
    old = protected(base, changed, request, plan)
    require(profile == other and a["pins"] == b["pins"], "different profile or pins")
    width = old["width"] * MIL
    window = 96 * profile["height_mm"]
    rows = sections(old, (path, plane), (final, copper), window/MIL)
    require(len(rows) == plan["gapCount"] and copper.covers(final)
            and copper.boundary.distance(final) >= old["width"]/2, "missing gap or uncovered result")
    ideal = convergence(profile, width, [(-window, window)])
    reference = fields.fields((profile, width))
    require(reference["passed"], "ideal reference failed cross-check")
    ideal["independentFemOhm"] = reference["fem"][-1]["Z_ohm"]
    ideal["differenceOhm"] = abs(ideal["fine"]["Z_ohm"] - ideal["independentFemOhm"])
    for row in rows:
        for name in ("before", "after"):
            model = row[name]
            model.update(convergence(profile, width, model["stripsMm"]))
            model["aboveIdealOhm"] = model["fine"]["Z_ohm"] - ideal["fine"]["Z_ohm"]
        row["deltaOhm"] = row["after"]["fine"]["Z_ohm"] - row["before"]["fine"]["Z_ohm"]
    return dict(before=a, after=b, request=plan["request"], net=plan["net"], reference=plan["reference"],
                referencePin=plan["referencePin"], profile=profile, widthMm=width, ideal=ideal, sections=rows,
                productAcceptance=None, assumptions=[
                    "Lossless single-ended 2D quasi-TEM. Each cut is extruded uniformly along the trace.",
                    "Only the grounded adjacent island is included. Voids and lower half-space use next dielectric Dk.",
                    "Square mask coating, Dk 3.5 when unknown. Arc sagitta up to 0.02 mil.",
                    "Insulated walls at 96 and 48 dielectric heights. Grid density 4 and 8.",
                    "No pair, pads, vias, deeper copper, 3D transitions, device ports, manufacturing data or budgets."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "request", "plan", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = vars(parser.parse_args())
    out = args.pop("out")
    result = compare(**args)
    with out.open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
