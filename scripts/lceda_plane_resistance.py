"""Two-direction DC resistance of local poured copper around one reviewed return via."""

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.sparse.linalg import cg, spsolve
from shapely import LineString, Point, Polygon, box, normalize, set_precision
from shapely.affinity import translate

from . import lceda_board_sweep_geometry as geometry
from . import lceda_shared_geometry as native
from .lceda_coupon_sim import require
from .lceda_pair_field_native import repoured

# Window half widths and maximum triangle areas in mil and square mil.
WINDOWS = (50, 100, 155)
AREAS = (8, 2, .5)
RHO = 1.724e-8  # Assumed bulk copper at 20 C, ohm m.


def _mesh(sheet, area):
    import triangle

    require(sheet.geom_type == "Polygon" and sheet.is_valid and not sheet.is_empty
            and sheet.covers(box(*sheet.bounds).boundary) and 0 < area < math.inf,
            "need one continuous sheet and four complete electrode edges")
    vertices, segments, holes = [], [], []
    for ring in [sheet.exterior, *sheet.interiors]:
        start = len(vertices)
        vertices.extend(ring.coords[:-1])
        segments.extend((i, i+1) for i in range(start, len(vertices)-1))
        segments.append((len(vertices)-1, start))
        if start:
            holes.append(Polygon(ring).representative_point().coords[0])
    args = dict(vertices=vertices, segments=segments)
    if holes:
        args["holes"] = holes
    mesh = triangle.triangulate(args, f"pq25a{area:f}Q")
    xy, cells = mesh["vertices"], mesh["triangles"]
    a, b, c = xy[cells].transpose(1, 0, 2)
    double = np.linalg.det(np.stack([b-a, c-a], axis=1))
    require(np.all(double > 0) and math.isclose(double.sum()/2, sheet.area, rel_tol=1e-10),
            "triangulation changed copper area")
    return xy, cells, double


def _linear(xy, cells, double):
    """Assemble the dimensionless sheet Laplacian from P1 shape gradients."""
    a, b, c = xy[cells].transpose(1, 0, 2)
    sides = np.stack([b-c, c-a, a-b], axis=1)
    element = (sides @ sides.transpose(0, 2, 1)) / (2*double[:, None, None])
    indices = np.repeat(cells, 3, axis=1).ravel(), np.tile(cells, (1, 3)).ravel()
    return xy, coo_matrix((element.ravel(), indices), shape=(len(xy), len(xy))).tocsr()


def _quadratic(xy, cells):
    """Separate quadratic assembly, including edge degrees of freedom."""
    import skfem
    from skfem.models.poisson import laplace

    basis = skfem.Basis(skfem.MeshTri(xy.T.copy(), cells.T.copy()), skfem.ElementTriP2())
    return basis.doflocs.T, skfem.asm(laplace, basis)


def solve(sheet, thickness_um, rho, area, *, quadratic=False):
    """Drive X and Y separately at 1 V, insulating every other boundary."""
    require(all(type(x) in (int, float) and 0 < x < math.inf for x in (thickness_um, rho)), "invalid copper")
    xy, cells, double = _mesh(sheet, area)
    points, matrix = _quadratic(xy, cells) if quadratic else _linear(xy, cells, double)
    square = rho*1e9/thickness_um  # milliohm per square
    result = dict(dofs=len(points), triangles=len(cells), areaMil2=sheet.area, maxCellMil2=area,
                  method="skfem-P2-CG" if quadratic else "P1-direct", sheetMohm=square)
    for i, axis in enumerate(("x", "y")):
        loc = points[:, i]
        high, low = loc == sheet.bounds[i], loc == sheet.bounds[i+2]
        free = ~(high | low)
        v = high.astype(float)
        block = matrix[free][:, free]
        rhs = -(matrix @ v)[free]
        if quadratic:
            v[free], status = cg(block, rhs, M=diags(1/block.diagonal()), rtol=1e-11, maxiter=12000)
            require(status == 0, "quadratic potential did not converge")
        else:
            v[free] = spsolve(block, rhs)
        flow = matrix @ v
        source, sink = flow[high].sum(), -flow[low].sum()
        error = max(abs(source-sink), abs(source-v@flow), np.linalg.norm(flow[free]))
        require(source > 0 and error < 1e-7*source, "current, power or residual mismatch")
        result[axis] = dict(resistanceMohm=float(square/source), relativeResidual=float(error/source))
    return result


def _window_center(site, diameter, center):
    origin = site if center is None else Point(center)
    require(max(abs(site.x - origin.x), abs(site.y - origin.y)) + diameter/2 < min(WINDOWS),
            "via outside measurement window")
    return origin


def _read(root, spec, baseline, center=None):
    evidence = root/"evidence"
    board, = (root/"project/pcb").glob("*.epcb2")
    saved = board.read_bytes()
    raw = (evidence/"reopened.json").read_bytes()
    info = dict(board=hashlib.sha256(saved).hexdigest(), snapshot=hashlib.sha256(raw).hexdigest())
    require(not baseline or (info["board"] == spec["savedSha256"] and info["snapshot"] == spec["reopenedSha256"]),
            "unbound baseline")
    receipt = json.loads((evidence/"disk.json").read_bytes())
    require(receipt["explicit"] is True and receipt["sha256"] == info["board"]
            and json.loads((evidence/"save.json").read_bytes()) is True, "stale or missing save")
    a, b = [json.loads((evidence/(name+"-intent.json")).read_bytes()) for name in ("save", "reopened")]
    require(a["binding"] == b["binding"] and a["binding"]["project"] and a["binding"]["pcb"] == spec["pcb"]
            and all(a[k] and b[k] and a[k] != b[k] for k in ("session", "renderer")), "missing independent reopen")
    data, stack, order, pours, proof = geometry.extract(saved.decode(), json.loads(raw))
    require(not proof["ratlines"] and not proof["drcCategories"] and proof["pcb"] == spec["pcb"]
            and order[::2] == spec["copperOrder"], "unverified PCB, DRC or stack")
    pcb, docs = native.documents(saved.decode())
    disk = docs[pcb]
    info.update(pcb=pcb, copper=order[::2], lines=proof["diskLines"], nets=len(data), independentReopen=True)
    p = spec["candidate"]
    site = Point(p["xMil"], p["yMil"])
    origin = _window_center(site, p["diameterMil"], center)
    window = box(origin.x-max(WINDOWS), origin.y-max(WINDOWS), origin.x+max(WINDOWS), origin.y+max(WINDOWS))
    local = {}
    for key in spec["affectedPours"]:
        owner = disk["POUR", key]
        layer, name = owner["layerId"], owner["netName"]
        require(name and name != spec["referenceNet"] and layer in order[2:-1:2]
                and [k for k, lid in data[name]["pours"] if lid == layer] == [key], "ambiguous supply pour")
        plane = native.filled_copper([pours[key]])
        require(plane.contains(site) == baseline and (baseline or plane.distance(site) > p["diameterMil"]/2),
                "unverified return via void")
        require(not any(window.distance(Point(v["X"], v["Y"])) <= v["Diameter"]/2 for v in data[name]["vias"]),
                "window intersects a supply via")
        require(not any(line["layer"] == layer and window.distance(LineString(line["xyMil"])) <= line["widthMil"]/2
                        for line in data[name]["lines"]), "window intersects a supply track")
        nearest = min((site.distance(Point(v["X"], v["Y"])) for v in data[name]["vias"]
                       if layer not in v["unused"]), default=None)
        local[key] = (name, layer, stack[layer]["thickness"]*native.MIL*1000, nearest,
                      translate(plane.intersection(window), -origin.x, -origin.y))
    require(local and len(local) == len(spec["affectedPours"]), "missing or duplicate proposed pour")
    return docs, info, local


def _delta(group):
    return {axis: (group["after"][axis]["resistanceMohm"]-group["before"][axis]["resistanceMohm"])*1000
            for axis in ("x", "y")}


def compare(before, after, review, center=None):
    raw = review.read_bytes()
    spec = json.loads(raw)
    old, origin, base = _read(before, spec, True, center)
    new, final, changed = _read(after, spec, False, center)
    binding = repoured(old, new, origin, final, raw, after/"evidence")
    del old, new
    # Quantize only serialization noise. Equal normalized polygons share a solve.
    solved = {}

    def run(sheet, t, area, quadratic=False):
        key = sheet.wkb, t, area, quadratic
        if key not in solved:
            solved[key] = solve(sheet, t, RHO, area, quadratic=quadratic)
        return solved[key]

    validation = [run(box(0, 0, 40, 20), 20, 2, q) for q in (False, True)]
    for case in validation:
        for axis, squares in (("x", 2), ("y", .5)):
            require(abs(case[axis]["resistanceMohm"]/(case["sheetMohm"]*squares)-1) < 1e-8,
                    "uniform sheet validation failed")
    planes = []
    for key, (name, layer, thickness, nearest, first) in base.items():
        require(changed[key][:-1] == (name, layer, thickness, nearest), "different plane conditions")
        second = changed[key][-1]
        cuts = {}
        for half in WINDOWS:
            window = box(-half, -half, half, half)
            sheets = [normalize(set_precision(shape.intersection(window), 1e-7)) for shape in (first, second)]
            require(all(shape.covers(window.boundary) for shape in sheets), "incomplete window electrodes")

            def sample(area, check=False):
                pair = dict(before=run(sheets[0], thickness, area, check), after=run(sheets[1], thickness, area, check))
                return dict(**pair, deltaMicroOhm=_delta(pair))

            grids = [sample(area) for area in AREAS]
            cross = sample(AREAS[1], True)
            fine = grids[-1]["deltaMicroOhm"]
            cuts[half] = dict(grids=grids, independent=cross,
                              removedMil2=sheets[0].difference(sheets[1]).area,
                              addedMil2=sheets[1].difference(sheets[0]).area,
                              meshChangeMicroOhm={k: abs(v-grids[-2]["deltaMicroOhm"][k]) for k, v in fine.items()},
                              crossDifferenceMicroOhm={k: abs(v-cross["deltaMicroOhm"][k]) for k, v in fine.items()})
        planes.append(dict(net=name, layer=layer, pour=key, thicknessUm=thickness,
                           nearestSameNetViaWithLandMil=nearest, windows=cuts))
    return dict(before=origin, after=final, repour=binding, centerMil=center or [spec["candidate"][k] for k in ("xMil", "yMil")],
                electrodes="Opposite full window edges at 1 V and 0 V. Other edges and holes insulated.",
                rhoAssumedOhmM=RHO, temperatureAssumedC=20, windowHalfWidthsMil=WINDOWS, rectangle=validation,
                planes=planes, loadCurrentA=None, productPorts=None, productAcceptance=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "review", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--center-mil", type=float, nargs=2, help="fix electrode positions across via alternatives")
    args = parser.parse_args()
    report = compare(args.before, args.after, args.review, args.center_mil)
    with args.out.open("x") as stream:
        json.dump(report, stream, sort_keys=True, allow_nan=False, indent=2)
