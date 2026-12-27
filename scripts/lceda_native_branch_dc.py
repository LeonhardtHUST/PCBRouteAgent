"""Cross-check the bottom VCC_PSM_3.3V branch on the reopened RFSoC DFE.

The input plan locates five segments. Both solvers use saved copper matched to
the independent export and editor getters. Only the controller can attest the
reopen session. Run with the benchmark environment for scikit-fem and Triangle.
"""

import argparse
import json
import math
from pathlib import Path

import numpy as np
from shapely import LineString, Point, Polygon
from shapely.geometry.polygon import orient

if __package__:
    from .lceda_coupon_sim import digest, read, require
    from .lceda_native_short_routes import pad as pad_geometry
    from .lceda_native_sim_geometry import MIL, checked_tracks, records, stackup
else:
    from lceda_coupon_sim import digest, read, require
    from lceda_native_short_routes import pad as pad_geometry
    from lceda_native_sim_geometry import MIL, checked_tracks, records, stackup

NET = "VCC_PSM_3.3V"
RHO = 1.724e-8
VIA = "3c1109a660d3d116"
PIN = "22897a17e7fc04ede5"


def exact_pin(rows, text):
    """The exported board omits footprint definitions. Use disk dimensions and verify live pad getters."""
    footprint, = [a["value"] for a in rows["ATTR"].values() if a.get("key") == "Footprint" and a["parentId"] == PIN[:16]]
    component = rows["COMPONENT"][PIN[:16]]
    active = False
    for line in text.splitlines():
        if not active and "DOCHEAD" not in line:
            continue
        h, data = line.removesuffix("|").split("||", 1)
        tag = json.loads(h)
        if tag["type"] == "DOCHEAD":
            doc = json.loads(data)
            active = doc["docType"] == "FOOTPRINT" and doc["uuid"] == footprint
        elif active and tag["type"] == "PAD" and tag["id"] == PIN[16:]:
            pad = json.loads(data)
            require(pad["plated"] and pad["layerId"] == 12 and pad["num"] == "5"
                    and pad["hole"] == dict(holeType="ROUND", width=37, height=37)
                    and pad["defaultPad"] == dict(padType="ELLIPSE", width=60, height=60)
                    and pad["padOffsetX"] == pad["padOffsetY"] == 0 and not pad["specialPad"], "unexpected J1.5 pad")
            return component["x"] + pad["centerX"], component["y"] + pad["centerY"]
    raise ValueError("J1.5 missing on disk")


def contacts(disk, live, state, text):
    pin, = [p for p in state["Pad"] if p["PrimitiveId"] == PIN]
    via, = [v for v in state["Via"] if v["PrimitiveId"] == VIA]
    require(pin["Layer"] == 12 and pin["PadNumber"] == "5" and pin["Net"] == via["Net"] == NET
            and pin["Metallization"] and not pin["SpecialPad"] and pin["Pad"] == ["ELLIPSE", 60, 60]
            and pin["Hole"] == ["ROUND", 37] and pin["HoleOffsetX"] == pin["HoleOffsetY"] == 0
            and via["ViaType"] == 0, "unsupported terminal")
    start, end = (via["X"], via["Y"]), exact_pin(disk, text)
    require(math.dist(end, (pin["X"], pin["Y"])) <= .072, "J1.5 getter mismatch")
    pin_key = json.dumps(["PAD_NET", PIN[:16], "5", PIN[16:]], separators=(",", ":"))
    for rows, tol in ((disk, 1e-8), (live, .00008)):
        ref, = [r["value"] for r in rows["ATTR"].values() if r.get("key") == "Designator" and r["parentId"] == PIN[:16]]
        j1 = rows["COMPONENT"][PIN[:16]]
        require(ref == "J1" and rows["PAD_NET"][pin_key]["padNet"] == NET
                and j1["angle"] == 0 and j1["layerId"] == 1, "mismatched J1.5")
        v = rows["VIA"][VIA]
        require(v["netName"] == NET and math.dist(start, (v["centerX"], v["centerY"])) <= tol
                and v["viaDiameter"] == via["Diameter"] == 28 and v["holeDiameter"] == via["HoleDiameter"] == 15, "changed via")
    return [dict(id=VIA, center=start, radius=via["Diameter"]/2, hole=via["HoleDiameter"]/2),
            dict(id=PIN, center=end, radius=pin["Pad"][1]/2, hole=pin["Hole"][1]/2)]


def branch(copper, plan):
    """Follow the ordered plan through actual bottom tracks. The editor can reverse a segment."""
    target = [r for r in plan["lines"] if r["net"] == NET]
    require(plan["unit"] == "mil" and not plan["vias"] and len(target) == 5
            and all(r["layer"] == 2 and r["width"] == 10 for r in target), "wrong branch plan")
    ids, points = [], []
    for r in target:
        a, b = (r["x1"], r["y1"]), (r["x2"], r["y2"])
        matches = [(key, c[3:5], c[5:7]) for key, c in copper.items()
                   if c[2] == r["width"] and {a, b} == {c[3:5], c[5:7]}]
        require(len(matches) == 1, "planned segment absent or ambiguous on reopened board")
        key, u, w = matches[0]
        require(key not in ids and u != w, "repeated or empty branch segment")
        ids.append(key)
        start, end = (u, w) if u == a else (w, u)
        if not points:
            points.append(start)
        require(points[-1] == start, "path discontinuity")
        points.append(end)
    return ids, points, copper[ids[0]][2]


def extract(text, snap, plan):
    state = snap["state"]
    disk, live = records(text), records(snap["source"])
    require(disk["PCB"] == live["PCB"] == {"uuid": "efc25ad5bd24151c"}, "wrong board")
    stackup(disk["LAYER_PHYS"], live["LAYER_PHYS"])
    require(not state["Arc"] and not state["Fill"] and not state["Region"], "unsupported shapes")
    for rows in (disk, live):
        require(abs(rows["LAYER_PHYS"][2]["thickness"] - 1.68) < 1e-6, "unexpected bottom thickness")
        require(not any(p.get("netName") == NET and p["layerId"] == 2 for kind in ("ARC", "POUR")
                        for p in rows[kind].values()), "additional same-net bottom copper")
    ports = contacts(disk, live, state, text)

    def tracks(rows):
        return {i: (NET, 2, r["width"], r["startX"], r["startY"], r["endX"], r["endY"])
                for i, r in rows["LINE"].items() if r.get("netName") == NET and r["layerId"] == 2}

    observed = {r["PrimitiveId"]: (NET, 2, r["LineWidth"], r["StartX"], r["StartY"], r["EndX"], r["EndY"])
                for r in state["Line"] if r["Layer"] == 2 and r["Net"] == NET}
    require(len(state["Line"]) == len({r["PrimitiveId"] for r in state["Line"]}), "duplicate line getter")
    ids, points, width = branch(checked_tracks(tracks(disk), tracks(live), observed), plan)
    path = LineString(points)
    require(path.is_simple and math.dist(ports[0]["center"], points[0]) < .1
            and math.dist(ports[1]["center"], points[-1]) < 1, "bad attachment")
    # The two-port sheet is valid only if no other bottom copper joins the trace or either land.
    copper_shape = path.buffer(width/2)
    for port in ports:
        copper_shape = copper_shape.union(Point(port["center"]).buffer(port["radius"]))
    for key, r in disk["LINE"].items():
        if key not in ids and r["layerId"] == 2:
            axis = LineString([(r["startX"], r["startY"]), (r["endX"], r["endY"])])
            require(copper_shape.distance(axis) > r["width"]/2 + .2, "branched bottom trace")
    for v in state["Via"]:
        if v["PrimitiveId"] != VIA:
            require(copper_shape.distance(Point(v["X"], v["Y"])) > v["Diameter"]/2 + .2, "unexpected via")
    for p in state["Pad"]:
        if p["Layer"] in (2, 12) and p["PrimitiveId"] != PIN:
            shape, radius, extra = pad_geometry(p)
            require(copper_shape.distance(shape) > radius + extra + .2, "unexpected pad")
    return dict(net=NET, lineIds=ids, pointsMil=points, portsMil=ports, thicknessMm=disk["LAYER_PHYS"][2]["thickness"]*MIL,
                widthMil=width, lengthMm=path.length*MIL)


def surface(geom, q):
    """Actual uniform-width track and annular lands. Boundaries are polygons in mil."""
    line = LineString(geom["pointsMil"])
    area = line.buffer(geom["widthMil"] / 2, quad_segs=q)
    holes = []
    for port in geom["portsMil"]:
        circle = Point(port["center"])
        area = area.union(circle.buffer(port["radius"], quad_segs=q))
        holes.append(circle.buffer(port["hole"], quad_segs=q).exterior)
    require(area.geom_type == "Polygon" and not area.interiors, "non-simple sheet")
    shape = orient(Polygon(area.exterior, holes), sign=1)
    require(shape.is_valid and len(shape.interiors) == 2, "invalid sheet")
    return shape


def field(shape, ports, maxarea):
    """Conforming quadratic FEM at 1 V. Obtain current independently via the Dirichlet energy."""
    import skfem as fem
    import triangle
    from skfem.models.poisson import laplace

    rings = [np.asarray(loop.coords)[:-1] for loop in [shape.exterior, *shape.interiors]]
    nodes = np.vstack(rings)
    segments, offset = [], 0
    for pts in rings:
        ix = np.arange(len(pts)) + offset
        segments.extend(zip(ix, np.roll(ix, -1)))
        offset += len(pts)
    mesh = triangle.triangulate(
        dict(vertices=nodes, segments=np.array(segments), holes=[p["center"] for p in ports]), f"pq28a{maxarea}Q"
    )
    tri = fem.MeshTri(mesh["vertices"].T.copy(), mesh["triangles"].T.copy())
    basis = fem.Basis(tri, fem.ElementTriP2())
    matrix = laplace.assemble(basis)
    contacts = []
    for p in ports:
        xy = np.array(p["center"])[:, None]
        facets = tri.facets_satisfying(
            lambda x: np.linalg.norm(x - xy, axis=0) < p["hole"] + 0.02, boundaries_only=True
        )
        contacts.append(basis.get_dofs(facets=facets).all())
    require(all(len(i) > 0 for i in contacts), "missing FEM boundary")
    v = basis.zeros()
    v[contacts[0]] = 1
    v = fem.solve(*fem.condense(matrix, basis.zeros(), D=np.concatenate(contacts), x=v))
    currents = matrix @ v
    return dict(
        elements=int(tri.nelements),
        dofs=int(basis.N),
        squares=float(1 / (v @ currents)),
        fluxImbalance=float(abs(sum(currents[i].sum() for i in contacts)) / abs(currents[contacts[0]].sum())),
    )


def integral(shape, step):
    """Constant-panel 2D Laplace BEM, collocation at midpoints. Integrate normal flux on both holes."""
    rings = [np.asarray(loop.segmentize(step).coords) for loop in [shape.exterior, *shape.interiors]]
    starts = np.vstack([r[:-1] for r in rings])
    ends = np.vstack([r[1:] for r in rings])
    centers = (starts + ends) / 2
    length = np.linalg.norm(ends - starts, axis=1)
    half = length / 2
    tx, ty = ((ends - starts) / length[:, None]).T
    n = len(length)
    n0, n1 = len(rings[0]) - 1, len(rings[1]) - 1
    matrix = np.empty((n, n))
    rhs = np.empty(n)
    residual = 0
    for low in range(0, n, 128):
        sl = slice(low, min(n, low + 128))
        x = centers[sl, 0, None] - centers[:, 0]
        y = centers[sl, 1, None] - centers[:, 1]
        # CCW exterior and CW holes put the outward normal on the right.
        p = x * tx + y * ty
        z = x * ty - y * tx
        H = np.arctan2(z * length, p * p + z * z - half * half) / (2 * np.pi)
        diag = np.arange(len(H))
        H[diag, low + diag] = 0.5
        residual = max(residual, float(abs(H.sum(axis=1)).max()))
        # Exact integral of -ln(r/1000)/(2 pi) on straight elements.
        p, z, h = p[:, n0:], abs(z[:, n0:]), half[n0:]

        def primitive(t):
            return t * (np.log(np.hypot(t, z) / 1000) - 1) + z * np.arctan2(t, z)

        G = (primitive(-h - p) - primitive(h - p)) / (2 * np.pi)
        # H u = G q. The exterior has zero normal flux. The two rims are at 1 V and 0 V.
        matrix[sl, :n0] = H[:, :n0]
        matrix[sl, n0:] = -G
        rhs[sl] = -H[:, n0 : n0 + n1].sum(axis=1)
    unknown = np.linalg.solve(matrix, rhs)
    flux = unknown[n0:] * length[n0:]
    incoming, outgoing = flux[:n1].sum(), -flux[n1:].sum()
    require(incoming > 0 and outgoing > 0 and residual < 1e-7, "BEM flux orientation")
    return dict(
        panels=n,
        squares=float(2 / (incoming + outgoing)),
        fluxImbalance=float(abs(incoming - outgoing) / incoming),
        constantPotentialResidual=residual,
    )


def solve(geom):
    sheet = RHO / (geom["thicknessMm"] * 0.001)
    meshes = []
    for q, maxarea, step in [(20, 8, 1.6), (40, 2, 0.8)]:
        shape = surface(geom, q)
        a, b = field(shape, geom["portsMil"], maxarea), integral(shape, step)
        for result in (a, b):
            result["ohm"] = result["squares"] * sheet
        meshes.append(
            dict(
                circleChords=4 * q,
                maxElementMil2=maxarea,
                maxPanelMil=step,
                areaMil2=shape.area,
                fem=a,
                bem=b,
                relativeDifference=abs(a["ohm"] / b["ohm"] - 1),
            )
        )
    refinement = {k: abs(meshes[0][k]["ohm"] / meshes[1][k]["ohm"] - 1) for k in ("fem", "bem")}
    agreement = (
        max(refinement.values()) < 0.005
        and meshes[1]["relativeDifference"] < 0.005
        and all(meshes[1][k]["fluxImbalance"] < 0.002 for k in refinement)
    )
    return dict(
        ambientC=20,
        resistivityOhmM=RHO,
        sheetOhm=sheet,
        geometry=geom,
        meshes=meshes,
        refinement=refinement,
        numericalAgreement=agreement,
        centerlineOnlyOhm=sheet * geom["lengthMm"] / (geom["widthMil"] * MIL),
        scope="Bottom copper between equipotential hole rims, including spreading in both lands. Uniform bulk copper. "
              "Excludes barrels, connectors, other layers, etch tolerance and self-heating. No whole-board PDN or current rating.",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "plan", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    paths = dict(saved=args.saved, reopened=args.reopened, plan=args.plan)
    hashes = {key: digest(path) for key, path in paths.items()}
    geometry = extract(args.saved.read_text(), read(args.reopened), read(args.plan))
    report = solve(geometry)
    require(hashes == {key: digest(path) for key, path in paths.items()}, "input changed during solve")
    report.update(evidence=hashes, scriptSha256=digest(Path(__file__)))
    data = json.dumps(report, indent=2, allow_nan=False)
    with args.out.open("x") as stream:
        stream.write(data + "\n")
    print(data)
    return 0 if report["numericalAgreement"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
