"""DC spreading on the reopened RFSoC VCC_1.8V L9 island, with complementary energy checks."""

import hashlib
import math
from collections import Counter

import numpy as np
import shapely as sh
from scipy import sparse
from scipy.sparse.csgraph import breadth_first_order
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

from . import lceda_load_pdn as pdn
from . import lceda_plane_resistance as plane
from . import lceda_shared_geometry as native
from .lceda_coupon_sim import require

RAIL = "VCC_1.8V"
LAYER = 22


def _island(network, net, stack, fills):
    """Recheck geometry.extract records against the inner plane used for barrel attachment."""
    order = native.stackup(stack, stack)
    require(order[::2] == [1, *range(15, 33), 2] and not net["ratlines"]
            and len(net["vias"]) >= 2 and all(p["Layer"] in (1, 2) and p["Net"] == RAIL for p in net["pads"])
            and all(line["layer"] in (1, 2) for line in net["lines"]), "wrong RFSoC stack or open/unsupported rail")
    rows = net["pours"]
    require(sum(layer == LAYER for _, layer in rows) == 1 and len({key for key, _ in rows}) == len(rows)
            and all(key in fills and layer in (1, 2, LAYER) for key, layer in rows), "expected one L9 pour")
    layer, region, info = pdn.main_island(net, fills, False)
    require(layer == LAYER and all(network.info[k] == v for k, v in info.items()), "wrong main supply island")
    contacts = {}
    partial = []
    for via in sorted(net["vias"], key=lambda v: v["PrimitiveId"]):
        uid, drill, land = via["PrimitiveId"], via["diskDrillMil"], via["Diameter"]
        xy = via["X"], via["Y"]
        unused = via["unused"]
        require(uid and uid not in contacts and via["Net"] == RAIL and via["ViaType"] == 0
                and len(set(unused)) == len(unused) and set(unused) <= set(range(15, 33)) and LAYER not in unused
                and all(type(v) in (int, float) and math.isfinite(v) for v in (*xy, drill, land))
                and 0 < drill < land and all(math.dist(xy, c["xyMil"]) > (land+c["landMil"])/2
                                            for c in contacts.values()), "invalid, overlapping or unused via")
        # A hole centre may be outside the pour. Verify positive-area copper
        # contact inside the annulus before adding the electrically active land.
        point = sh.Point(xy)
        ring = point.buffer(land/2-.1).difference(point.buffer(drill/2+.1))
        require(not ring.is_empty and region.relate_pattern(ring, "2********"), "disconnected via "+uid)
        if not region.contains(point) or point.distance(region.boundary) <= land/2:
            partial.append(uid)
        contacts[uid] = dict(xyMil=xy, landMil=land, diskDrillMil=drill)
    feeds = [uid for a, b, r, kind, uid in network.edges if b == network.root and kind == "via"]
    require(Counter(feeds) == Counter({uid: 2 for uid in contacts}), "via electrodes disagree with supply graph")
    thickness = stack[layer]["thickness"]*pdn.MIL*1000
    info.update(net=RAIL, viaOrder=list(contacts), electrodes=contacts, partialLands=partial, boundsMil=region.bounds,
                fillHoles=len(region.interiors), fillSha256=hashlib.sha256(sh.normalize(region).wkb).hexdigest(),
                thicknessUm=thickness, rhoAssumedOhmM=plane.RHO, temperatureAssumedC=20,
                sheetOhm=plane.RHO*1e6/thickness, finishedThicknessUm=None, operatingTemperatureC=None)
    return region, contacts, info


def _mesh(region, contacts, area, sides, angle):
    """Constrain the original pour contours, active lands and individual disk drill rims."""
    import triangle

    centres = sh.points([p["xyMil"] for p in contacts.values()])
    lands = sh.buffer(centres, [p["landMil"]/2 for p in contacts.values()], quad_segs=sides//4)
    bores = sh.buffer(centres, [p["diskDrillMil"]/2 for p in contacts.values()], quad_segs=sides//4)
    copper = sh.union_all([region, *lands])
    sh.prepare(copper)
    require(copper.geom_type == "Polygon" and copper.is_valid and sh.contains_properly(copper, bores).all(),
            "invalid drilled copper")
    rings = sh.get_rings(copper)
    insulators = len(rings)
    rings = np.r_[rings, sh.get_exterior_ring(bores)]
    sizes = sh.get_num_coordinates(rings)-1
    ends = np.cumsum(sizes)
    xy = np.delete(sh.get_coordinates(rings), ends+np.arange(len(rings)), axis=0)
    nxt = np.arange(1, len(xy)+1)
    nxt[ends-1] = ends-sizes
    segments = np.column_stack((np.arange(len(xy)), nxt))
    markers = np.repeat(np.arange(1, len(rings)+1), sizes)
    holes = sh.get_coordinates(sh.point_on_surface(sh.polygons(rings[1:])))
    # A point contact has a steep near field. Grade the radial pitch with
    # distance from each bore, stopping at the nearest neighbour bisector.
    count = sides//4
    step = 2*math.pi/count
    radii = (1+step)**np.arange(1, math.ceil(math.log(16)/math.log1p(step)))
    theta = (np.arange(count)+.5*(np.arange(len(radii)) % 2)[:, None])*step
    unit = (radii[:, None]*np.exp(1j*theta)).ravel()
    sites = sh.get_coordinates(centres)
    radius = np.array([c["diskDrillMil"]/2 for c in contacts.values()])
    seeds = sites[:, None, :]+radius[:, None, None]*np.column_stack((unit.real, unit.imag))
    near, index = cKDTree(sites).query(seeds)
    keep = (index == np.arange(len(sites))[:, None]) & (cKDTree(xy).query(seeds)[0] > .4*step*near)
    seeds = seeds[keep]
    xy = np.vstack((xy, seeds[sh.contains_xy(copper, *seeds.T)]))
    mesh = triangle.triangulate(dict(vertices=xy, segments=segments, segment_markers=markers, holes=holes),
                                f"pnq{angle}a{area:f}Q")
    points, cells = mesh["vertices"], mesh["triangles"]
    labels = mesh["vertex_markers"].ravel()
    tags = mesh["segment_markers"].ravel()
    boundary = mesh["segments"]
    # Check every boundary separately, in addition to Euler characteristic and area.
    lengths = np.linalg.norm(points[boundary[:, 1]]-points[boundary[:, 0]], axis=1)
    require(len(points)*2-len(cells)-len(boundary) == 2-2*len(holes)
            and (labels[boundary] == tags[:, None]).all() and set(tags) == set(range(1, len(rings)+1))
            and np.allclose(np.bincount(tags, weights=lengths)[1:], sh.length(rings), rtol=1e-10, atol=1e-9),
            "lost or crossed pour or electrode boundary")
    a, b, c = points[cells].transpose(1, 0, 2)
    double = (b[:, 0]-a[:, 0])*(c[:, 1]-a[:, 1])-(c[:, 0]-a[:, 0])*(b[:, 1]-a[:, 1])
    expected = copper.area-sh.area(bores).sum()
    require((double > 0).all() and math.isclose(double.sum()/2, expected, rel_tol=1e-10), "changed copper area")
    run = dict(method="P1", maxCellMil2=area, boreSides=sides, minAngleTargetDeg=angle, copperMil2=float(expected),
               triangles=len(cells), dofs=len(points), boreDofs=np.bincount(labels)[insulators+1:].tolist())
    return plane._linear(points, cells, double)[1], cells, mesh["neighbors"], labels, insulators, run


def _schur(k, b, d):
    """Eliminate the free potentials or stream values in small blocks of drive columns."""
    lu = splu(k.tocsc(), permc_spec="MMD_AT_PLUS_A", panel_size=4, relax=2, diag_pivot_thresh=0.,
              options={"SymmetricMode": True})
    y = d.copy()
    residual = power = 0.
    for start in range(0, len(d), 4):
        cols = slice(start, start+4)
        rhs = -b[:, cols].toarray()
        x = lu.solve(rhs)
        y[:, cols] += b.T @ x
        error = k @ x-rhs
        scale = y.diagonal()[cols]
        require(np.isfinite(x).all() and (scale > 0).all(), "invalid sheet energy")
        residual = max(residual, float((np.linalg.norm(error, axis=0)/scale).max()))
        power = max(power, float(abs((x.T @ error)/scale).max()))
    errors = dict(residual=residual, power=power, symmetry=float(abs((y-y.T)/y.diagonal()).max()))
    require(np.isfinite(y).all() and max(errors.values()) < 1e-8, "sheet residual, power or reciprocity mismatch")
    return (y+y.T)/2, errors


def _voltage(matrix, tags, insulators):
    """One unit potential per bore. Other bores are grounded, edges and voids insulated."""
    free = tags <= insulators
    rows = np.flatnonzero(~free)
    attach = sparse.csr_matrix((np.ones(len(rows)), (rows, tags[rows]-insulators-1)),
                               shape=(len(tags), tags.max()-insulators))
    block = matrix @ attach
    y, errors = _schur(matrix[free][:, free], block[free], (attach.T @ block).toarray())
    errors["current"] = float(abs(y.sum(axis=0)/y.diagonal()).max())
    require(errors["current"] < 1e-8 and (y[np.triu_indices(len(y), 1)] < 0).all(),
            "leakage, nonpassive or disconnected sheet")
    np.fill_diagonal(y, 0.)
    np.fill_diagonal(y, -y.sum(axis=0))
    return y, errors


def _cuts(cells, neighbors, tags, insulators):
    """Unit currents along a tree of adjacent faces from bore 0 to each other bore."""
    # Each triangle is CCW. Neighbor i is opposite corner i. The boundary
    # tangent of a triangle has its outward normal on the right.
    face, edge = np.nonzero(neighbors < 0)
    marks = tags[cells[face, (edge+1) % 3]]
    terminals = {}
    for t, e, m in zip(face, edge, marks, strict=True):
        if m > insulators:
            terminals[m] = t, e
    require(set(terminals) == set(range(insulators+1, tags.max()+1)), "missing electrode rim")
    root, source = terminals[insulators+1]
    left, opposite = np.nonzero(neighbors >= 0)
    graph = sparse.csr_matrix((np.ones(len(left), dtype=np.int8), (left, neighbors[left, opposite])),
                              shape=(len(cells), len(cells)))
    order, parent = breadth_first_order(graph, root)
    require(len(order) == len(cells), "disconnected sheet mesh")
    # Flux enters the first triangle across its source bore. Record a
    # single orientation for each crossed edge shared by several drives.
    crossed, indices, columns = {}, [], []
    for i in range(len(terminals)-1):
        t, target = terminals[insulators+2+i]
        path = [(t, target, 1), (root, source, -1)]
        while t != root:
            e, = np.flatnonzero(neighbors[t] == parent[t])
            path.append((t, e, -1))
            t = parent[t]
        for t, e, sign in path:
            a, b = cells[t, (e+sign) % 3], cells[t, (e-sign) % 3]
            indices.append(crossed.setdefault((a, b), len(crossed)))
            columns.append(i)
    flux = sparse.csr_matrix((np.ones(len(indices)), (indices, columns)))
    return np.array(list(crossed)).T, flux


def _current(matrix, cells, neighbors, tags, insulators):
    """Complementary minimum dissipation for unit current drives relative to bore 0."""
    (a, b), flux = _cuts(cells, neighbors, tags, insulators)
    # A rotated P1 gradient contributes a normal flux equal to the stream
    # difference across each edge. A constant stream on each insulating
    # contour imposes zero flux there. Fix only the exterior stream datum.
    group = np.where((tags > 0) & (tags <= insulators), tags, np.arange(len(tags))+insulators+1)
    _, index = np.unique(group, return_inverse=True)
    project = sparse.csr_matrix((np.ones(len(tags)), (np.arange(len(tags)), index)))[:, 1:]
    # The P1 cotangent weights apply unchanged to the rotated gradient.
    # Add the path currents so each drive has the prescribed net bore flux.
    weight = -np.asarray(matrix[a, b]).ravel()
    weighted = flux.multiply(weight[:, None]).tocsr()
    k = (project.T @ matrix @ project).tocsc()
    rhs = (project[b]-project[a]).T @ weighted
    return _schur(k, rhs.tocsc(), (flux.T @ weighted).toarray())


def _sample(region, contacts, sheet, area, sides, angle):
    matrix, cells, neighbors, tags, insulators, run = _mesh(region, contacts, area, sides, angle)
    y, errors = _voltage(matrix, tags, insulators)
    upper, dual_errors = _current(matrix, cells, neighbors, tags, insulators)
    lower = np.linalg.inv(y[1:, 1:])
    require(np.linalg.eigvalsh(upper-lower).min() > 0 and np.linalg.eigvalsh(lower).min() > 0,
            "inconsistent complementary sheet energies")
    i, j = np.triu_indices(len(y), 1)
    drives = (np.eye(len(y))[i]-np.eye(len(y))[j])[:, 1:]
    low, high = [(drives*(drives @ r)).sum(axis=1)*sheet for r in (lower, upper)]
    run.update(relativeErrors=errors, dualRelativeErrors=dual_errors, admittanceS=(y/sheet).tolist(),
               lowerImpedanceOhm=(lower*sheet).tolist(), upperImpedanceOhm=(upper*sheet).tolist(),
               floatingPairOhm=low.tolist(), upperFloatingPairOhm=high.tolist(),
               maxPairGapMicroOhm=float((high-low).max()*1e6), maxPairGapRelative=float(((high-low)/low).max()))
    return run


def solve(network, net, stack, fills):
    """Return via-to-via branches for transition_supply.spread and numerical evidence."""
    region, contacts, info = _island(network, net, stack, fills)
    coarse = _sample(region, contacts, info["sheetOhm"], 6400, 96, 18)
    fine = _sample(region, contacts, info["sheetOhm"], 1600, 144, 18)
    ids = list(contacts)
    i, j = np.triu_indices(len(ids), 1)
    y = np.array(fine["admittanceS"])
    r = np.array(fine["floatingPairOhm"])
    change = coarse["floatingPairOhm"]-r
    coarse.update(maxBranchConductanceRelative=float(abs(np.array(coarse["admittanceS"])[i, j]/y[i, j]-1).max()),
                  maxFloatingPairRelative=float(abs(change/r).max()), maxFloatingPairMicroOhm=float(abs(change).max()*1e6))
    # Compare the energy intervals for all superpositions of current drives.
    # This checks consistency, without attributing significance to small deltas.
    for first, second in ((fine, coarse), (coarse, fine)):
        gap = np.array(first["upperImpedanceOhm"])-second["lowerImpedanceOhm"]
        require(np.linalg.eigvalsh(gap).min() > 0, "inconsistent sheet discretizations")
    edges = [(ids[a], ids[b], float(-1/y[a, b])) for a, b in zip(i, j, strict=True)]
    info.update(coarse=coarse, fine=fine, branchesOhm=edges, numericalAgreement=True,
                boundary="Equipotential disk drill rims. Active via lands unioned with the pour. Insulating edges and voids.",
                model="Uniform DC sheet only. No barrels, fanouts, other islands or other layers.",
                bounds="P1 voltage and conserved flux energies for each polygonized sheet. Geometry error is separate.",
                consistency="Coarse and fine energy intervals overlap for every drive. Retain their full widths.",
                reference="Impedance matrices use viaOrder[0] as datum. Floating pair tests follow branch order.",
                loadCurrentA=None, productAcceptance=None)
    return edges, info
