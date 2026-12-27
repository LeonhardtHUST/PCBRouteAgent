"""Odd-mode cross sections of the parallel parts of RFSoC PLL OUT0."""

import math
from collections import defaultdict

import numpy as np
from scipy.constants import c, epsilon_0
from scipy.sparse import diags
from scipy.sparse.linalg import spsolve

if __package__:
    from . import lceda_nova_si as fem
    from .lceda_coupon_sim import relative, require
    from .lceda_microstrip import _axis
    from .lceda_native_sim_geometry import MIL
else:
    import lceda_nova_si as fem
    from lceda_coupon_sim import relative, require
    from lceda_microstrip import _axis
    from lceda_native_sim_geometry import MIL


def odd_fd(profile, dk, fine):
    """Finite differences in the positive half space. The symmetry cut is grounded."""
    a = (profile.pitch - profile.width) / (2 * profile.near)
    b = a + profile.width / profile.near
    t, m = profile.thickness / profile.near, profile.mask / profile.near
    require(a > m > 0, "overlapping coatings")
    x = _axis([0, a - m, a, b, b + m], fine)
    y = _axis([-1, 0, t, m, t + m], fine)
    dx, dy = np.diff(x), np.diff(y)[:, None]
    metal = (x >= a) & (x <= b) & (y[:, None] >= 0) & (y[:, None] <= t)
    free = np.flatnonzero(~(metal | (x == 0) | (y[:, None] == -1)))
    xc, yc = x[:-1] + dx / 2, y[:-1, None] + dy / 2
    coating = (yc < m) | ((xc > a - m) & (xc < b + m) & (yc < t + m))

    def capacitance(eps):
        # Combine the two half-cell fluxes on each interior edge.
        h, v = eps * dy / dx / 2, eps * dx / dy / 2
        ex = np.pad(np.vstack([h[0], h[:-1] + h[1:], h[-1]]), ((0, 0), (0, 1))).ravel()[:-1]
        ey = np.column_stack([v[:, 0], v[:, :-1] + v[:, 1:], v[:, -1]]).ravel()
        g = diags([ex, ey], [1, len(x)], shape=(metal.size, metal.size))
        g = g + g.T
        k = (diags(np.asarray(g.sum(axis=1)).ravel()) - g).tocsr()
        voltage = metal.ravel().astype(float)
        voltage[free] = spsolve(k[free][:, free], -(k @ voltage)[free])
        return float(epsilon_0 * (voltage @ (k @ voltage)))

    return capacitance(1), capacitance(np.where(yc < 0, dk, np.where(coating, 3.5, 1)))


def parallel(route, mate):
    """Project closest parallel mate runs within 1.5 mm onto P, excluding fanout."""
    def tracks(net):
        pts = [complex(*xy) * MIL for xy in net["pointsMil"]]
        return [fem.Track(pts[i], pts[j], net["widthMm"], "F.Cu") for i, j, _ in net["edgesM"]]

    lengths = defaultdict(float)
    for track in tracks(route):
        for length, pitch in fem.sections(track, tracks(mate)):
            if pitch < 1.5:
                lengths[pitch] += length
    return lengths


def odd_sections(p, n, stack):
    require(p["widthMm"] == n["widthMm"] and stack["mask_dk"] == 3.5, "unsupported odd-mode stack")
    results = []
    for pitch, length in sorted(parallel(p, n).items()):
        profile = fem.Profile(p["widthMm"] * 1000, pitch * 1000, stack["thickness_mm"] * 1000,
                              stack["height_mm"] * 1000, 0, stack["mask_mm"] * 1000)
        require(profile.pitch > profile.width + 2 * profile.mask, "overlapping coatings")
        values = {}
        for name in ("fd", "fem"):
            series = []
            for level in (0, 1):
                vacuum, loaded = (odd_fd(profile, stack["dk"], level) if name == "fd"
                                  else fem.field(profile, stack["dk"], level)[:2])
                series.append(dict(zDiffOhm=2 / (c * math.sqrt(vacuum * loaded)),
                                   oddDelayPsMm=1e9 / c * math.sqrt(loaded / vacuum)))
            values[name] = series
        mesh = max(relative(a[k], b[k]) for a, b in values.values() for k in a)
        error = max(relative(values["fd"][1][k], values["fem"][1][k]) for k in values["fd"][1])
        results.append(dict(pitchMm=pitch, lengthMm=length, **values, meshChange=mesh,
                            relative=error, passed=mesh <= .03 and error <= .05))
    return results
