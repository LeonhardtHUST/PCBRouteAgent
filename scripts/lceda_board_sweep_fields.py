"""Quasi-static single-ended sections with ideal adjacent reference planes."""

import math

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve

if __package__:
    from . import lceda_native_sim as native
    from .lceda_native_sim_geometry import MIL
else:
    import lceda_native_sim as native
    from lceda_native_sim_geometry import MIL


def strip_fd(b, t, upper, lower_dk, upper_dk, fine):
    """Five-point flux balance on a graded half-grid. Bottom plane at y=-1."""
    def axis(stops):
        f = .5 - .5*np.cos(np.linspace(0, np.pi, 41 if fine else 21)[:-1])
        return np.r_[np.concatenate([a + (b-a)*f for a, b in zip(stops, stops[1:])]), stops[-1]]

    x = axis([0, b, b+1, b+4, b+12])
    y = axis([-1, 0, t, t+upper])
    dx, dy = np.diff(x), np.diff(y)[:, None]
    metal = (x <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    free = np.flatnonzero(~(metal | (y[:, None] == y[0]) | (y[:, None] == y[-1]) | (x == x[-1])))

    def energy(eps):
        horizontal, vertical = eps*dy/dx/2, eps*dx/dy/2
        h = np.pad(horizontal, ((1, 1), (0, 1)))
        v = np.pad(vertical, ((0, 0), (1, 1)))
        links = diags([(h[1:] + h[:-1]).ravel()[:-1], (v[:, 1:] + v[:, :-1]).ravel()],
                      [1, len(x)], shape=(metal.size, metal.size))
        links += links.T
        laplace = (diags(np.asarray(links.sum(axis=1)).ravel()) - links).tocsr()
        voltage = metal.ravel().astype(float)
        voltage[free] = spsolve(laplace[free][:, free], -(laplace @ voltage)[free])
        return voltage @ (laplace @ voltage)

    return energy(1), energy(np.where(y[:-1, None] < 0, lower_dk, upper_dk)), dx.size*dy.size


def strip_fem(b, t, upper, lower_dk, upper_dk, fine):
    """Quadratic triangles with an insulating side wall and explicit material interface."""
    import skfem as fem
    import triangle
    from skfem.helpers import dot, grad

    wall = b+10
    pts = [(0, -1), (wall, -1), (wall, 0), (wall, t+upper), (0, t+upper), (0, t), (b, t), (b, 0), (0, 0)]
    edges = [(i, (i+1) % 9) for i in range(9)] + [(2, 7)]
    for d in min(b, t)*np.geomspace(1e-5, .4, 10):
        pts.extend([(b-d, 0), (b-d, t), (b, d), (b, t-d)])
    tri = triangle.triangulate(dict(vertices=pts, segments=edges), "pq29Q")
    mesh = fem.MeshTri(tri["vertices"].T.copy(), tri["triangles"].T.copy()).refined(int(fine))
    basis = fem.Basis(mesh, fem.ElementTriP2())
    x, y = basis.doflocs
    metal = (x <= b) & (y >= 0) & (y <= t)
    fixed = np.flatnonzero(metal | (y == -1) | (y == t+upper))

    @fem.BilinearForm
    def stiffness(u, v, w):
        return w.eps*dot(grad(u), grad(v))

    def energy(eps):
        matrix = stiffness.assemble(basis, eps=eps)
        v = fem.solve(*fem.condense(matrix, basis.zeros(), D=fixed, x=metal.astype(float)))
        return v @ (matrix @ v)

    return energy(1.), energy(np.where(basis.global_coordinates()[1] < 0, lower_dk, upper_dk)), mesh.nelements


def strip(stack, width, solver, fine):
    h = stack["height_mm"]
    vacuum, loaded, n = solver(width/(2*h), stack["thickness_mm"]/h, stack["upper_mm"]/h,
                               stack["dk"], stack["upper_dk"], fine)
    capacitance = 2*epsilon_0*loaded
    inductance = 1 / (2*epsilon_0*vacuum*c**2)
    return dict(C_F_m=capacitance, L_H_m=inductance, Z_ohm=math.sqrt(inductance/capacitance),
                delay_ps_mm=1e9*math.sqrt(inductance*capacitance), elements=n, filling=1., mask_filling=0.)


def section(stack, order, layer):
    i = order.index(layer)
    outer = i in (0, len(order)-1)
    side = -1 if i == len(order)-1 else 1
    substrate = stack[order[i+side]]
    dielectric = [substrate] if outer else [substrate, stack[order[i-1]]]
    if any(not a.get("permittivity") or a["permittivity"] < 1 or a.get("lossTangent") is None or a["lossTangent"] < 0
           for a in dielectric):
        return None
    profile = dict(height_mm=substrate["thickness"]*MIL, thickness_mm=stack[layer]["thickness"]*MIL,
                   dk=substrate["permittivity"], df=substrate["lossTangent"], mask_df=0.,
                   ground_mm=stack[order[i+2*side]]["thickness"]*MIL, rho=1.724e-8)
    if outer:
        mask = stack[5 if i == 0 else 6]
        profile.update(mask_mm=mask["thickness"]*MIL, mask_dk=mask.get("permittivity") or 3.5, mask_df=mask.get("lossTangent") or .02)
    else:
        other = dielectric[1]
        if other["lossTangent"] != profile["df"]:
            return None
        profile.update(upper_mm=other["thickness"]*MIL, upper_dk=other["permittivity"])
    return profile


def fields(job):
    profile, width = job
    if "upper_mm" not in profile:
        return native.fields(profile, width)
    grids = {name: [strip(profile, width, solver, fine) for fine in (False, True)]
             for name, solver in (("fem", strip_fem), ("fd", strip_fd))}
    metrics = ("Z_ohm", "delay_ps_mm", "C_F_m", "L_H_m")
    mesh = max(abs(a[k]/b[k]-1) for a, b in grids.values() for k in metrics)
    error = {k: abs(grids["fd"][1][k]/grids["fem"][1][k]-1) for k in metrics}
    return dict(widthMm=width, **grids, meshChange=mesh, relative=error, passed=bool(mesh <= .03 and max(error.values()) <= .05))
