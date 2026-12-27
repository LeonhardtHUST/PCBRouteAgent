"""Quasi-TEM extraction for an isolated rectangular trace over a ground plane.

Both solvers use the symmetry plane through the trace centre. Coordinates are
in units of substrate height. A square-cornered coating of constant thickness
covers the exposed substrate and the trace sides and top.
"""

import math

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve


def _fem(b, t, m, dk, mask_dk, fine):
    """Quadratic triangular elements, insulating top and far side."""
    import skfem as fem
    import triangle
    from skfem.helpers import dot, grad

    right, top = b + m + 128, t + m + 128
    # The outline excludes the copper. Internal segments follow each interface.
    points = [(0, -1), (right, -1), (right, top), (0, top), (0, t), (b, t), (b, 0), (0, 0), (right, 0)]
    edges = [(i, (i + 1) % 8) for i in range(8)] + [(6, 8)]
    if m:
        points += [(0, t + m), (b + m, t + m), (b + m, m), (right, m)]
        edges += [(9, 10), (10, 11), (11, 12)]
    # Resolve the field singularities at both outer copper corners.
    for d in min(b, t) * np.geomspace(1e-5, 0.4, 10):
        points.extend([(b - d, 0), (b - d, t), (b, d), (b, t - d)])
    data = triangle.triangulate(dict(vertices=points, segments=edges), "pq29Q")
    mesh = fem.MeshTri(data["vertices"].T.copy(), data["triangles"].T.copy()).refined(int(fine))
    basis = fem.Basis(mesh, fem.ElementTriP2())
    x, y = basis.doflocs
    metal = (x <= b) & (y >= 0) & (y <= t)
    fixed = np.flatnonzero(metal | (y == -1))

    @fem.BilinearForm
    def stiffness(u, v, w):
        return w.eps * dot(grad(u), grad(v))

    def energy(eps):
        matrix = stiffness.assemble(basis, eps=eps)
        v = fem.solve(*fem.condense(matrix, basis.zeros(), D=fixed, x=metal.astype(float)))
        return eps * np.sum(basis.interpolate(v).grad ** 2, axis=0) * basis.dx

    x, y = basis.global_coordinates()
    substrate = y < 0
    mask = (y > 0) & ((y < m) | ((x < b + m) & (y < t + m)))
    vacuum = energy(1.0).sum()
    loaded = energy(np.where(substrate, dk, np.where(mask, mask_dk, 1.0)))
    return vacuum, loaded.sum(), loaded[substrate].sum(), loaded[mask].sum(), mesh.nelements


def _axis(interfaces, fine):
    """Cluster grid lines at each interface and stretch out to the far wall."""
    n = 40 if fine else 20
    limits = sorted(set(interfaces))
    fraction = (1 - np.cos(np.pi * np.arange(n) / n)) / 2
    parts = [a + (b - a) * fraction for a, b in zip(limits, limits[1:])]
    parts.append(limits[-1] + 128 * (np.geomspace(1, 1e5, 6 * n + 1) - 1) / (1e5 - 1))
    return np.concatenate(parts)


def _fd(b, t, m, dk, mask_dk, fine):
    """Conservative five-point differences, grounded top and far side."""
    x, y = _axis([0, b, b + m], fine), _axis([-1, 0, t, m, t + m], fine)
    dx, dy = np.diff(x), np.diff(y)[:, None]
    # Each cell contributes half its transverse width to each parallel edge.
    nodes = np.arange(x.size * y.size).reshape(y.size, x.size)
    low, high = nodes[:-1, :-1], nodes[1:, 1:]
    a = np.array([low, low + x.size, low, low + 1])
    z = np.array([low + 1, high, low + x.size, high])
    ratio = dy / dx
    weights = np.array([ratio, ratio, 1 / ratio, 1 / ratio]) / 2
    metal = (x <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    free = nodes[~(metal | (y[:, None] == -1) | (y[:, None] == y[-1]) | (x == x[-1]))]

    def energy(eps):
        w = weights * eps
        i, j = a.ravel(), z.ravel()
        values = np.concatenate([w, w, -w, -w]).ravel()
        matrix = coo_matrix((values, (np.r_[i, j, i, j], np.r_[i, j, j, i])), shape=(nodes.size, nodes.size)).tocsr()
        v = metal.astype(float).ravel()
        v[free] = spsolve(matrix[free][:, free], -(matrix @ v)[free])
        return np.sum(w * (v[a] - v[z]) ** 2, axis=0)

    xc = x[:-1] + dx / 2
    yc = y[:-1, None] + dy / 2
    substrate = yc < 0
    coating_height = np.where(xc < b + m, t + m, m)
    mask = (yc >= 0) & (yc < coating_height) & ~((xc < b) & (yc < t))
    vacuum = energy(1.0).sum()
    loaded = energy(np.where(substrate, dk, np.where(mask, mask_dk, 1.0)))
    return vacuum, loaded.sum(), loaded[substrate[:, 0]].sum(), loaded[mask].sum(), low.size


def solve(width_mm, thickness_mm, height_mm, dk, *, method, fine, mask_mm=0, mask_dk=1):
    """Solve at 1 V in vacuum and with the specified materials.

    L is external inductance. The electric energy fractions 'filling' (substrate)
    and 'mask_filling' multiply the respective loss tangents in G/(omega C).
    The FEM method additionally requires triangle and scikit-fem.
    """
    values = (width_mm, thickness_mm, height_mm, dk, mask_mm, mask_dk)
    if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
        raise ValueError("microstrip inputs must be finite numbers")
    if min(width_mm, thickness_mm, height_mm) <= 0 or mask_mm < 0 or min(dk, mask_dk) < 1:
        raise ValueError("invalid microstrip dimensions or permittivity")
    if method not in ("fd", "fem") or not isinstance(fine, bool):
        raise ValueError("expected method 'fd' or 'fem' and boolean fine")
    solver = _fd if method == "fd" else _fem
    vacuum, loaded, substrate, mask, count = solver(width_mm / (2 * height_mm), thickness_mm / height_mm, mask_mm / height_mm, dk, mask_dk, fine)
    # The half-domain integrals of eps_r |grad V|^2 give C / (2 epsilon_0).
    c0 = 2 * epsilon_0 * float(vacuum)
    capacitance = 2 * epsilon_0 * float(loaded)
    inductance = 1 / (c**2 * c0)
    return dict(
        C_F_m=capacitance,
        C_vacuum_F_m=c0,
        L_H_m=inductance,
        delay_ps_mm=1e9 * math.sqrt(inductance * capacitance),
        Z_ohm=math.sqrt(inductance / capacitance),
        filling=float(substrate / loaded),
        mask_filling=float(mask / loaded),
        elements=int(count),
    )
