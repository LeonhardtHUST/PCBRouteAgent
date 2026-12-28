"""Local quasistatic partial-element model. All solver coordinates are SI."""

import math
from functools import lru_cache

import numpy as np
from scipy import linalg
from scipy.constants import epsilon_0, mu_0
from scipy.integrate import quad
from scipy.sparse import csc_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from scipy.spatial.distance import cdist
from scipy.special import erf

if __package__:
    from .lceda_coupon_sim import require
else:
    from lceda_coupon_sim import require


MIXED = np.array([[1, 0, -1, 0], [0, 1, 0, -1], [1, 0, 1, 0], [0, 1, 0, 1]])/np.sqrt(2)


class Mesh:
    """Nodes carry Gaussian charges, edges carry constant filament currents."""

    def __init__(self):
        self.xyz = []
        self.sigma = []
        self.edges = []
        self.width = []
        self.thickness = []
        self.spread = []
        self.vias = {}
        self.ports = []

    def node(self, position, sigma):
        self.xyz.append(position)
        self.sigma.append(sigma)
        return len(self.xyz) - 1

    def edge(self, a, b, width, thickness, gmd=None):
        self.edges.append((a, b))
        self.width.append(width)
        self.thickness.append(thickness)
        # Approximate rectangular geometric mean distance. For transverse
        # Gaussian filaments E(log r) = log(2 sigma) - EulerGamma/2.
        self.spread.append((gmd or .2235*(width + thickness)) * np.exp(np.euler_gamma/2)/2)

    def wire(self, a, b, pitch, width, thickness, via=None):
        """A barrel is an axial current sheet unrolled to its mean circumference."""
        start, end = np.array(self.xyz[a]), np.array(self.xyz[b])
        length = np.linalg.norm(end-start)
        count = math.ceil(length / pitch)
        require(0 < count <= 1000, "degenerate or oversized conductor")
        if via is not None:
            require(via not in self.vias, "duplicate via")
            self.vias[via] = list(range(len(self.edges), len(self.edges)+count))
        radius = width/(2*np.pi) if via is not None else .2235*(width+thickness)
        # Match the Gaussian self potential to a uniform line segment with
        # a finite radius. At shared nodes retain the larger charge basis.
        h = length / count
        sigma = h / (2*np.sqrt(np.pi)*(np.arcsinh(h/radius) - h/(np.hypot(h, radius)+radius)))
        for i in range(1, count+1):
            self.sigma[a] = max(self.sigma[a], sigma)
            other = b if i == count else self.node(start + (end-start)*(i/count), sigma)
            self.edge(a, other, width, thickness, radius)
            a = other
        self.sigma[b] = max(self.sigma[b], sigma)

    def topology(self):
        n, m = len(self.xyz), len(self.edges)
        require(0 < n <= 1900 and 0 < m <= 3400, "outside dense solver mesh limits")
        require(len(self.ports) == 4, "expected four ports")
        incidence = csc_matrix((np.tile([1., -1.], m), (np.ravel(self.edges), np.repeat(np.arange(m), 2))), shape=(n, m))
        drive = np.zeros((n, 4))
        _, labels = connected_components(incidence @ incidence.T, directed=False)
        for k, (signal, reference) in enumerate(self.ports):
            drive[signal, k], drive[reference, k] = 1, -1
        signals, returns = labels[np.array(self.ports)].T
        require(len(set(returns)) == 1 and signals[0] == signals[1] and signals[2] == signals[3]
                and len({returns[0], signals[0], signals[2]}) == 3, "open or shorted port or return")
        return incidence, drive


def green(x, y, scale):
    """Coulomb interaction of unit Gaussian charges, including coincident centres."""
    distance = cdist(x, y)
    return np.divide(erf(distance/scale), distance, where=distance > 0, out=(2/np.sqrt(np.pi))/scale)


@lru_cache(maxsize=4096)
def self_term(length, sigma):
    """Reduce the diagonal double integral by grouping equal separations."""
    ratio = length/(2*sigma)
    value, error = quad(lambda x: (1-x)*math.erf(x*ratio)/x, 0., 1., epsrel=1e-11, epsabs=1e-12)
    require(error < 1e-9*value, "self integral unresolved")
    return 2*length*value


def refine_neighbours(inductance, centre, delta, spread):
    """Double the order for close non-orthogonal pairs until successive rules agree."""
    length = np.linalg.norm(delta, axis=1)
    np.fill_diagonal(inductance, [self_term(h, s) for h, s in zip(length, spread)])
    a, b = cKDTree(centre).query_pairs(2*length.max(), output_type="ndarray").T
    near = np.linalg.norm(centre[a]-centre[b], axis=1) <= 2*np.maximum(length[a], length[b])
    dot = np.einsum("ij,ij->i", delta[a], delta[b])
    active = np.flatnonzero(near & (dot != 0))
    for n in (8, 16, 32, 64, 128):
        if not len(active):
            return
        knots, weights = np.polynomial.legendre.leggauss(n)
        u = knots[None, :, None, None]/2
        weights = np.outer(weights, weights)/4
        # A block holds at most 65536 pairs of quadrature points.
        converged = np.empty(len(active), dtype=bool)
        block = 65536//(n*n)
        for i in range(0, len(active), block):
            which = active[i:i+block]
            j, k = a[which], b[which]
            offset = (centre[j]-centre[k])[:, None, None, :]
            dr = offset + u*delta[j, None, None] - u.transpose(0, 2, 1, 3)*delta[k, None, None]
            dist = np.linalg.norm(dr, axis=-1)
            scale = np.sqrt(2*(spread[j]**2+spread[k]**2))[:, None, None]
            kernel = np.divide(erf(dist/scale), dist, where=dist > 0, out=np.broadcast_to((2/np.sqrt(np.pi))/scale, dist.shape).copy())
            value = dot[which]*np.einsum("ijk,jk->i", kernel, weights)
            converged[i:i+block] = abs(value-inductance[j, k]) <= 1e-8*abs(value)
            inductance[j, k] = inductance[k, j] = value
        active = active[~converged]
    require(not len(active), "near-field integral unresolved")


def partial(mesh, dk):
    """Neumann line integrals and Coulomb potential in a homogeneous dielectric."""
    require(1 <= dk < math.inf, "missing or invalid dielectric")
    xyz = np.asarray(mesh.xyz)
    sigma = np.asarray(mesh.sigma)
    require(np.all(sigma > 0), "missing charge basis")
    potential = green(xyz, xyz, np.sqrt(2*np.add.outer(sigma**2, sigma**2))) / (4*np.pi*epsilon_0*dk)
    start, end = xyz[np.array(mesh.edges)].transpose(1, 0, 2)
    delta = end-start
    spread = np.asarray(mesh.spread)
    require(np.all(np.linalg.norm(delta, axis=1) > 0) and np.all(spread > 0), "empty filament")
    # Split by Cartesian component to skip orthogonal filaments. Block the
    # quadrature to bound temporary arrays on larger local meshes.
    inductance = np.zeros((len(delta), len(delta)))
    t, weights = np.polynomial.legendre.leggauss(4)
    for direction in delta.T:
        cols = np.flatnonzero(direction)
        if not len(cols):
            continue
        points = [(start[cols]+((q+1)/2)*delta[cols], w/2) for q, w in zip(t, weights)]
        for i in range(0, len(cols), 256):
            rows = cols[i:i+256]
            scale = np.sqrt(2*np.add.outer(spread[rows]**2, spread[cols]**2))
            integral = sum(u*v*green(a[i:i+256], b, scale) for a, u in points for b, v in points)
            inductance[np.ix_(rows, cols)] += integral * np.outer(direction[rows], direction[cols])
    refine_neighbours(inductance, (start+end)/2, delta, spread)
    return potential, inductance * (mu_0/(4*np.pi))


def resistance(mesh, hz, rho=1.724e-8):
    start, end = np.asarray(mesh.xyz)[np.array(mesh.edges)].transpose(1, 0, 2)
    length = np.linalg.norm(end-start, axis=1)
    thickness = np.array(mesh.thickness)
    dc = rho*length/(np.array(mesh.width)*thickness)
    if not hz:
        return dc
    # Real part of the two-sided slab surface impedance. No proximity loss.
    u = np.sqrt(2j*np.pi*hz*mu_0/rho) * thickness/2
    return dc * (u/np.tanh(u)).real


def solve(mesh, dk, frequencies, z0=50.):
    """Compare nodal admittance against current-only equations with explicit loads."""
    incidence, drive = mesh.topology()
    potential, inductance = partial(mesh, dk)
    # Cholesky enforces positive field energy for every nodal charge.
    capacitance = linalg.solve(potential, np.eye(len(potential)), assume_a="pos")
    # Port resistors are extra branches in the second formulation. Eliminate
    # voltage and charge via v=Pq, s*q=-E*i. No inverse capacitance is needed.
    extended = csc_matrix(np.column_stack((incidence.toarray(), drive)))
    electric = (extended.T @ potential) @ extended
    source = np.zeros((extended.shape[1], 4))
    source[-4:] = -2*np.eye(4)
    for hz in frequencies:
        require(0 < hz < math.inf and 0 < z0 < math.inf, "invalid port conditions")
        s = 2j*np.pi*hz
        z = inductance*s
        z[np.diag_indices(len(z))] += resistance(mesh, hz)
        # KCL with Norton drives corresponding to 1 V incident waves.
        branch = linalg.solve(z, incidence.T.toarray(), assume_a="gen")
        y = incidence @ branch + s*capacitance + drive @ drive.T/z0
        volts = linalg.solve(y, 2*drive/z0, assume_a="sym")
        current = branch @ volts
        response = drive.T @ volts - np.eye(4)
        residual = incidence @ current + s*capacitance @ volts + drive @ (response - np.eye(4))/z0
        del branch, y
        system = np.array(electric/s, order="F")
        system[:-4, :-4] += z
        system[-4:, -4:] += z0*np.eye(4)
        other = linalg.solve(system, source, assume_a="sym", overwrite_a=True)
        check = np.eye(4) + z0*other[-4:]
        require(np.isfinite(response).all() and np.isfinite(other).all(), "nonfinite response")
        yield response, current, dict(
            hz=hz, maxAbsS=float(np.max(abs(response-check))),
            maxAbsCoupling=float(np.max(abs((response-check)[2:, :2]))),
            maxAbsMixedS=float(np.max(abs(MIXED @ (response-check) @ MIXED.T))),
            maxAbsCurrentA=float(np.max(abs(current-other[:-4]))),
            maxKclA=float(np.max(abs(residual))),
            maxReciprocity=float(np.max(abs(response-response.T))),
            maxSingular=float(linalg.svdvals(response)[0]),
        )
