"""DC spreading resistance of the reopened PS-GTR L10 copper islands."""

import hashlib
import math

import numpy as np
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree
from shapely import Point, Polygon, normalize

from . import lceda_gtr_pins as pins
from . import lceda_load_pdn as pdn
from . import lceda_plane_resistance as plane
from . import lceda_shared_geometry as native
from .lceda_coupon_sim import require


def _island(net, stack, pours):
    # geometry.extract has matched the disk and export. Reuse its physical
    # ordering checks on the single matched stack retained by the caller.
    order = native.stackup(stack, stack)
    require(order[::2] == [1, *range(15, 33), 2] and len(net["pours"]) == 1
            and net["pours"][0][1] == 23 and net["pours"][0][0] in pours, "expected one RFSoC L10 pour")
    require(not net["ratlines"] and len(net["vias"]) >= 2, "open or incomplete rail")
    name = net["vias"][0]["Net"]
    require(name in (pins.AVCC, pins.AVTT) and all(v["Net"] == name for v in net["vias"])
            and all(p["Net"] == name and p["Layer"] in (1, 2) for p in net["pads"])
            and all(line["layer"] in (1, 2) for line in net["lines"]), "unexpected rail or inner copper")
    layer, region, info = pdn.main_island(net, pours, False)
    contacts = {}
    for v in sorted(net["vias"], key=lambda v: v["PrimitiveId"]):
        uid, drill, land = v["PrimitiveId"], v["diskDrillMil"], v["Diameter"]
        xy = v["X"], v["Y"]
        require(uid and uid not in contacts and v["ViaType"] == 0 and layer not in v["unused"]
                and all(type(d) in (int, float) and math.isfinite(d) for d in (*xy, drill, land))
                and 0 < drill < land, "invalid or unused via land")
        # A complete land guarantees that punching out just the bore preserves
        # the actual annulus. Reject thermals and clipped or disconnected lands.
        point = Point(xy)
        require(region.contains(point) and point.distance(region.boundary) > land/2+.02
                and all(math.dist(xy, c["xyMil"]) > (land+c["landMil"])/2 for c in contacts.values()),
                "incomplete or overlapping via land "+uid)
        contacts[uid] = dict(xyMil=xy, landMil=land, diskDrillMil=drill)
    thickness = stack[layer]["thickness"]*pdn.MIL*1000
    info.update(net=name, electrodes=contacts, viaOrder=list(contacts), boundsMil=region.bounds,
                fillHoles=len(region.interiors), fillSha256=hashlib.sha256(normalize(region).wkb).hexdigest(),
                thicknessUm=thickness, rhoAssumedOhmM=plane.RHO, temperatureAssumedC=20,
                sheetOhm=plane.RHO*1e6/thickness, finishedThicknessUm=None, operatingTemperatureC=None)
    return region, contacts, info


def _system(region, contacts, area, sides, quadratic):
    """Constrain every pour contour. Tag each bore separately through mesh refinement."""
    import triangle

    bores = [Point(c["xyMil"]).buffer(c["diskDrillMil"]/2, quad_segs=sides//4) for c in contacts.values()]
    rings = [(1, region.exterior), *((1, ring) for ring in region.interiors)]
    rings.extend((i, b.exterior) for i, b in enumerate(bores, 2))
    vertices, segments, markers, holes = [], [], [], []
    for marker, ring in rings:
        start = len(vertices)
        vertices.extend(ring.coords[:-1])
        ids = range(start, len(vertices))
        segments.extend(zip(ids, [*ids[1:], start], strict=True))
        # Marker 1 is insulating. Electrode numbers start at 2.
        markers.extend([marker]*len(ids))
        if start:
            holes.append(Polygon(ring).representative_point().coords[0])
    mesh = triangle.triangulate(dict(vertices=vertices, segments=segments, segment_markers=markers, holes=holes),
                                f"pq25a{area:f}Q")
    xy, cells = mesh["vertices"], mesh["triangles"]
    a, b, c = xy[cells].transpose(1, 0, 2)
    double = np.linalg.det(np.stack([b-a, c-a], axis=1))
    copper = region.area-sum(b.area for b in bores)
    require(np.all(double > 0) and math.isclose(double.sum()/2, copper, rel_tol=1e-10), "changed meshed copper")
    points, matrix = plane._quadratic(xy, cells) if quadratic else plane._linear(xy, cells, double)
    boundary = np.zeros(len(points), dtype=int)
    boundary[:len(xy)] = mesh["vertex_markers"].ravel()
    if quadratic:
        # P2 adds one degree of freedom at each edge midpoint. Include split
        # edges of the polygonal bore even when the midpoint lies inside its circle.
        midpoints = xy[mesh["segments"]].mean(axis=1)
        distance, ids = cKDTree(points).query(midpoints)
        require(distance.max() < 1e-9 and len(set(ids)) == len(ids), "missing P2 boundary")
        boundary[ids] = mesh["segment_markers"].ravel()
    counts = np.bincount(boundary)[2:]
    require(len(counts) == len(contacts) and min(counts) >= sides*(2 if quadratic else 1), "missing bore electrode")
    return matrix, boundary, dict(method="skfem-P2" if quadratic else "P1", maxCellMil2=area, boreSides=sides,
                                  triangles=len(cells), dofs=len(points), boreDofs=counts.tolist(), copperMil2=copper)


def _reduce(matrix, boundary):
    """Each column drives one bore at 1 V and grounds all other bores."""
    voltage = (boundary[:, None] == np.arange(2, boundary.max()+1)).astype(float)
    free = boundary < 2
    block = matrix[free][:, free].tocsc()
    voltage[free] = splu(block).solve(-(matrix @ voltage)[free])
    flow = matrix @ voltage
    y = voltage[~free].T @ flow[~free]
    scale = y.diagonal()
    require(np.all(np.isfinite(y)) and np.all(scale > 0), "invalid electrode currents")
    # Verify the raw response before removing roundoff. V.T K V compares
    # all cross terms as well as dissipated power for each individual drive.
    errors = dict(current=float(abs(y.sum(axis=0)/scale).max()),
                  symmetry=float(abs((y-y.T)/scale).max()),
                  power=float(abs((voltage.T @ flow-y)/scale).max()),
                  residual=float((np.linalg.norm(flow[free], axis=0)/scale).max()))
    require(all(e < 1e-8 for e in errors.values()), "sheet current, reciprocity, power or residual mismatch")
    y = (y+y.T)/2
    require(np.all(y[np.triu_indices(len(y), 1)] < 0), "nonpassive or disconnected sheet")
    np.fill_diagonal(y, 0)
    np.fill_diagonal(y, -y.sum(axis=0))
    return y, errors


def solve(net, stack, pours):
    """Return (VIA ID, VIA ID, ohms) branches and checks for geometry.extract inputs."""
    region, contacts, info = _island(net, stack, pours)
    ids = list(contacts)
    i, j = np.triu_indices(len(ids), 1)
    # Differential current tests with the remaining electrodes floating.
    # Ground the first node as a potential datum only.
    injection = (np.eye(len(ids))[i]-np.eye(len(ids))[j]).T[1:]

    def sample(area, sides, quadratic):
        matrix, boundary, run = _system(region, contacts, area, sides, quadratic)
        y, errors = _reduce(matrix, boundary)
        y /= info["sheetOhm"]
        r = (injection*np.linalg.solve(y[1:, 1:], injection)).sum(axis=0)
        require(np.all(np.isfinite(r)) and np.all(r > 0), "invalid floating pair resistance")
        run.update(relativeErrors=errors, admittanceS=y.tolist(), floatingPairOhm=r.tolist())
        return run

    linear = sample(2, 96, False)
    coarse = sample(24, 96, True)
    circle = sample(6, 48, True)
    fine = sample(6, 96, True)
    y = np.array(fine["admittanceS"])
    r = np.array(fine["floatingPairOhm"])
    # Relative numerical consistency screens on this sheet model only.
    for check, tolerance in ((linear, .02), (coarse, .01), (circle, .01)):
        test = np.array(check["admittanceS"])
        change = check["floatingPairOhm"]-r
        check.update(relativeTolerance=tolerance, maxBranchConductanceRelative=float(abs(test[i, j]/y[i, j]-1).max()),
                     maxFloatingPairRelative=float(abs(change/r).max()),
                     maxFloatingPairMicroOhm=float(abs(change).max()*1e6))
        require(max(check["maxBranchConductanceRelative"], check["maxFloatingPairRelative"]) <= tolerance,
                "unresolved sheet discretization")
    # Only the off-diagonal Dirichlet-to-Neumann entries stamp branches.
    edges = [(ids[a], ids[b], float(-1/y[a, b])) for a, b in zip(i, j, strict=True)]
    info.update(linear=linear, coarse=coarse, coarseBore=circle, fine=fine, branchesOhm=edges, numericalAgreement=True,
                boundary="Equipotential disk drill rims. Insulated pour edges and voids. POURED arc sagitta <= 0.02 mil.",
                model="Uniform DC copper sheet. Floating pair tests follow branch order. Barrels and fanouts excluded.",
                loadCurrentA=None, productAcceptance=None)
    return edges, info
