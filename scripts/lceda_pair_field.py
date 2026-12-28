"""Three-dimensional electrostatic capacitance of a pair over a finite poured reference."""

import hashlib
import math

import numpy as np
import shapely as sh
from scipy.constants import epsilon_0
from scipy.sparse import coo_matrix, diags, kron
from scipy.sparse.linalg import cg

from .lceda_coupon_sim import require
from .lceda_native_sim_geometry import MIL


def matrices(xy, triangles, z, eps_xy, eps_z):
    """Exact P1(triangle) × P1(interval) prism stiffness for separable permittivity."""
    a, b, c = xy[triangles].transpose(1, 0, 2)
    area = np.linalg.det(np.stack((b-a, c-a), axis=1))/2
    require(np.all(area > 0) and np.all(np.diff(z) > 0), "degenerate prism")
    sides = np.stack((b-c, c-a, a-b), axis=1)
    # Dot products of the rotated edge vectors are unchanged.
    stiffness = (sides @ sides.transpose(0, 2, 1)) / (4 * area[:, None, None])
    mass = area[:, None, None]*(1 + np.eye(3))/12
    rows = np.repeat(triangles, 3, axis=1).ravel()
    cols = np.tile(triangles, (1, 3)).ravel()

    def plane(local):
        vals = (local * np.asarray(eps_xy).reshape(-1, 1, 1)).ravel()
        return coo_matrix((vals, (rows, cols)), shape=(len(xy), len(xy))).tocsr()

    def band(main, off):
        return diags([off, np.r_[main, 0]+np.r_[0, main], off], [-1, 0, 1])

    h = np.diff(z)
    mz = band(eps_z*h/3, eps_z*h/6)
    kz = band(eps_z/h, -eps_z/h)
    return kron(mz, plane(stiffness), format="csr") + kron(kz, plane(mass), format="csr")


def capacitance(matrix, terminals):
    """Solve unit Dirichlet drives and collect conductor charges. Coordinates in mil."""
    ports = np.stack([a.ravel() for a in terminals])
    require(np.all(ports.any(axis=1)) and np.max(ports.sum(axis=0)) == 1, "missing or shorted conductor")
    free = np.flatnonzero(~ports.any(axis=0))
    sub = matrix[free][:, free]
    require(free.size and np.all(sub.diagonal() > 0), "empty dielectric")
    precondition = diags(1/sub.diagonal())
    drives = ports[:-1].astype(float).T
    residuals = []
    for v in drives.T:
        rhs = -(matrix @ v)[free]
        v[free], info = cg(sub, rhs, M=precondition, rtol=1e-10, maxiter=12000)
        require(info == 0, "unconverged potential")
        residuals.append(float(np.linalg.norm(sub@v[free]-rhs)/np.linalg.norm(rhs)))
    # epsilon_0 in F/m, one mil = MIL·1e-3 m, 1 F = 1e15 fF.
    charge = ports @ (matrix @ drives) * (epsilon_0 * MIL * 1e12)
    C = charge[:-1]
    check = max(abs(charge.sum(axis=0)).max(), abs(C-C.T).max()) / abs(C).max()
    require(check < 1e-6 and np.linalg.eigvalsh(C).min() > 0, "charge or reciprocity failure")
    return C, dict(residuals=residuals, chargeReciprocityError=float(check)), drives


def directional(data):
    """Integrate ε E_i² over each archived prism independently of the charge extraction, in fF at 1 V."""
    tri = data["triangles"]
    p = data["xyMil"][tri]
    jac = p[:, 1:]-p[:, :1]
    dz = np.diff(data["zMil"])[:, None]
    weights = data["dielectricDk"] * dz * np.linalg.det(jac)/2 * (epsilon_0 * MIL * 1e12)
    pos, neg = data["unitPotentialV"]
    result = {}
    for label, voltage in (("Cdd_fF", (pos-neg)/2), ("Ccc_fF", pos+neg)):
        v = voltage[:, tri]
        # In-plane gradients vary linearly through thickness. The normal gradient
        # is linear across the triangle, integrated exactly at the edge midpoints.
        grad = np.einsum("tij,ztj->zti", np.linalg.inv(jac), v[:, :, 1:]-v[:, :, :1])
        a, b = grad[:-1], grad[1:]
        xy = ((a*a+a*b+b*b)/3 * weights[:, :, None]).sum(axis=(0, 1))
        normal = np.diff(v, axis=0)/dz[:, :, None]
        z = (normal+np.roll(normal, 1, axis=2))/2
        result[label] = [*xy.tolist(), float((weights*(z*z).mean(axis=2)).sum())]
    return result


def triangulate(cuts):
    """Conform all layers to the projected contours, including intersecting void edges."""
    import triangle

    lines = sh.get_parts(sh.unary_union(cuts, grid_size=.0001))
    edges = np.concatenate([np.stack((a.coords[:-1], a.coords[1:]), axis=1) for a in lines])
    xy, indices = np.unique(edges.reshape(-1, 2), axis=0, return_inverse=True)
    # A repour may reorder edges without changing the copper. Keep Steiner point placement stable.
    segments = np.unique(np.sort(indices.reshape(-1, 2), axis=1), axis=0)
    mesh = triangle.triangulate(dict(vertices=xy, segments=segments), "pq22Q")
    return mesh["vertices"], mesh["triangles"]


def tetrahedra(xy, triangles, z, eps):
    """Independent scikit-fem P1 tetrahedral assembly with conforming face diagonals."""
    import skfem as fem
    from skfem.helpers import dot, grad

    n = len(xy)
    coords = np.column_stack((np.tile(xy, (len(z), 1)), np.repeat(z, n)))
    a, b, c = np.sort(triangles, axis=1).T
    cells = np.array([[a, b, c, c+n], [a, b, b+n, c+n], [a, a+n, b+n, c+n]])
    cells = cells.transpose(0, 2, 1).reshape(-1, 4)
    mesh = fem.MeshTet(coords.T.copy(), np.vstack([cells+n*i for i in range(len(z)-1)]).T.copy())
    basis = fem.Basis(mesh, fem.ElementTetP1())

    @fem.BilinearForm
    def form(u, v, w):
        return w.dk * dot(grad(u), grad(v))

    return form.assemble(basis, dk=np.tile(eps, (1, 3)).reshape(-1, 1))


def solve(profile, domain, paths, width, plane, vias=(), *, fine=False, wall=8., tetra=False, guides=(), capture=None):
    """Two traces and a grounded island in a common 3D volume. Paths and window in mil."""
    h, t, g, m = (profile[k]/MIL for k in ("height_mm", "thickness_mm", "ground_mm", "mask_mm"))
    dk, lower, mask = (profile[k] for k in ("dk", "lower_dk", "mask_dk"))
    require(all(0 < a < math.inf for a in (width, h, t, g)) and 0 <= m < t and 4 < wall < math.inf
            and all(1 <= v < math.inf for v in (dk, lower, mask)), "invalid profile")
    ground = domain.intersection(plane)
    require(ground.area > 0 and len(paths) == 2, "missing reference or pair")
    copper = [p.buffer(width/2, quad_segs=6) for p in paths]
    coat = sh.union_all([p.buffer(width/2+m, quad_segs=6) for p in paths])
    require(copper[0].disjoint(copper[1]) and all(p.intersects(domain) for p in copper), "missing or shorted pair")
    cuts = [domain.boundary, ground.boundary]
    lands, holes = [], []
    for x, y, outer, drill in vias:
        center = sh.Point(x, y)
        require(0 < drill < outer, "invalid ground drill")
        land, hole = (center.buffer(d/2, quad_segs=10) for d in (outer, drill))
        require(domain.contains(land) and ground.intersection(land-hole).area > 0
                and all(land.disjoint(p) for p in copper), "unverified ground via")
        lands.append(land)
        holes.append(hole)
        cuts.extend((land.boundary, hole.boundary))
    pads, bores = sh.union_all(lands), sh.union_all(holes)
    # Constrain both versions' projected edges to reduce remeshing noise in their difference.
    traces = sorted(set(paths).union(guides), key=lambda p: p.wkb)
    outlines = [p.buffer(r, quad_segs=6).boundary for p in traces for r in (width/2, width/2+m)]
    edges = domain.intersection(sh.union_all(outlines, grid_size=.0001))
    cuts.append(edges.segmentize(.35 if fine else .85))
    xy, triangles = triangulate(cuts)
    centers = xy[triangles].mean(axis=1)
    # Grade toward L1 and L2. Air, mask, both copper thicknesses and substrate have explicit interfaces.
    z = np.unique([-wall*h, -4*h, -2*h, -h-g, -h, -.9*h, -.7*h, -.4*h, -.2*h, -.08*h, 0,
                   m/2, m, (t+m)/2, t, t+m/2, t+m, t+2*m, t+4*m, t+h, t+2*h, t+4*h, t+wall*h])
    if fine:
        z = np.sort(np.r_[z, (z[1:]+z[:-1])/2])
    middle = (z[1:]+z[:-1])/2
    eps = np.select((middle < -h, middle < 0, middle < m), (lower, dk, mask), 1.)
    substrate = ~sh.contains_xy(bores, *centers.T)
    cover = sh.contains_xy(coat | pads, *centers.T) & substrate
    coating = ((middle > m) & (middle < t+m))*(mask-1)
    if tetra or capture is not None:
        materials = 1 + np.outer(eps-1, substrate) + np.outer(coating, cover)
    if tetra:
        matrix = tetrahedra(xy, triangles, z, materials)
    else:
        matrix = matrices(xy, triangles, z, 1., np.ones_like(eps))
        matrix += matrices(xy, triangles, z, substrate, eps-1)
        matrix += matrices(xy, triangles, z, cover, coating)

    def terminal(shape, bottom, top):
        active = triangles[sh.contains_xy(shape, *centers.T)]
        nodes = np.zeros(len(xy), dtype=bool)
        nodes[active] = True
        return nodes & ((bottom <= z) & (z <= top))[:, None]

    reference = terminal((ground | pads)-bores, -h-g, -h)
    if vias:
        # Equipotential wall at nominal drill diameter. Keep the bore air-filled.
        reference |= terminal(pads-bores, 0, t)
        reference |= terminal(bores, z[0], t) & terminal(domain-bores, z[0], t)
    terminals = [terminal(p, 0, t) for p in copper]+[reference]
    C, checks, drives = capacitance(matrix, terminals)
    if capture is not None:
        capture.update(xyMil=xy, zMil=z, triangles=triangles, dielectricDk=materials,
                       terminals=np.stack(terminals), unitPotentialV=drives.T.reshape(2, len(z), len(xy)))
    digest = hashlib.sha256(xy.tobytes()+triangles.tobytes()+z.tobytes()).hexdigest()
    T = np.array([[.5, 1], [-.5, 1]])
    modes = T.T @ C @ T
    return dict(C_fF=C.tolist(), Cdd_fF=float(modes[0, 0]), Ccc_fF=float(modes[1, 1]),
                Cdc_fF=float(modes[0, 1]), nodes=matrix.shape[0], elements=len(triangles)*(len(z)-1)*(3 if tetra else 1),
                meshSha256=digest, **checks)
