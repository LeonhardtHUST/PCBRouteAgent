"""Single CC0201KRX5R5BB105 bypass impedance for the RFSoC GTR sweep.

Use the benchmark environment with scikit-rf. The published two-port has
no fixture description. Keep its shunt-through interpretation diagnostic.
"""

import io
import json
import zipfile

import numpy as np

from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import require
from .lceda_transition_load import sample

PART = "CC0201KRX5R5BB105"
ARCHIVE = "df0a98e473df1cfedbd13fb6dc7fcb604e865aa2ff28d6d13698597882c6d922"
PLOT_HASH = "440104d4911389cddc417c7705147af05fc43ecc878e0adeb45d78f715e1668f"
BAND = (1e4, 8e7)


def _network(archive, ports, instrument, low, high):
    from skrf.network import Network

    name = f"{PART}.S{ports}P"
    raw = archive.read(name)
    stream = io.StringIO(raw.decode("ascii"))
    stream.name = name
    require(raw.startswith(f"!Keysight Technologies,{instrument},".encode())
            and b"# Hz S RI R 50" in raw.splitlines()[:5], "unexpected Touchstone instrument or format")
    net = Network(stream)
    require(net.nports == ports and np.all(net.z0 == 50) and len(net.f) == 401
            and net.f[0] == low and net.f[-1] == high and np.all(np.diff(net.f) > 0)
            and np.isfinite(net.s).all(), f"invalid S{ports}P samples")
    return net


def _two_port(net, f, z):
    """Compare both directions on the native in-band S2P samples."""
    inside = (net.f >= BAND[0]) & (net.f <= BAND[1])
    grid, s = net.f[inside], net.s[inside]
    s11, s12, s21, s22 = s.reshape(-1, 4).T
    require(np.all(s21 != 1) and np.all(s12 != 1), "singular shunt-through conversion")
    forward, reverse = (25*t/(1-t) for t in (s21, s12))
    control = sample(f, z, grid)
    error = abs(forward/control-1)
    sigma = np.linalg.svd(s, compute_uv=False)[:, 0]
    residual = np.maximum(abs(1+s11-s21), abs(1+s22-s12))
    return dict(instrument="E5061B", modelHz=[net.f[0], net.f[-1]], samples=len(net.f),
                comparedHz=[grid[0], grid[-1]], comparedSamples=len(grid), maxSingular=float(sigma.max()),
                aboveUnity=int((sigma > 1).sum()), maxReciprocity=float(abs(s21-s12).max()),
                maxShuntResidual=float(residual.max()), maxDirectionDeltaOhm=float(abs(forward-reverse).max()),
                maxRelativeS1pZ=float(error.max()), worstHz=grid[error.argmax()], used=False,
                assumption="Ideal 50 ohm shunt-through Z = 25 S21/(1-S21). Fixture and de-embedding unknown.")


def _plot(chart, f, z):
    """Check the samples bracketing the sweep, including the inductive side of resonance."""
    require(chart["part_number"] == PART and chart["ambient_temp_c"] == "25", "wrong Y-SIM part or temperature")
    rows = chart["frequency_values"]
    grid = np.array([r["frequency"] for r in rows], dtype=float)
    require(len(grid) == len(f) and np.isfinite(grid).all() and np.all(np.diff(grid) > 0)
            and grid[0] <= BAND[0] and BAND[1] <= grid[-1], "invalid Y-SIM frequency coverage")
    start = grid.searchsorted(BAND[0], side="right") - 1
    stop = grid.searchsorted(BAND[1]) + 1
    grid = grid[start:stop]
    fields = ("esr", "capacitance", "impedance", "inductance")
    data = np.array([[r.get(k) for k in fields] for r in rows[start:stop]], dtype=float)
    r, c, mag, inductance = data.T
    require(chart["freq_min"] <= grid[0] and grid[-1] <= chart["freq_max"] and np.isfinite(data).all()
            and np.all((r > 0) & (c != 0) & (mag > 0)), "invalid Y-SIM columns")
    curve = r + 1/(2j*np.pi*grid*c)
    # Signed equivalent L and C describe the same reactance. Do not add them.
    columns = float(max(abs(abs(curve)/mag-1).max(), abs(2*np.pi*grid*inductance/curve.imag-1).max()))
    error = float(abs(curve/sample(f, z, grid)-1).max())
    # Consistency limits for the rounded chart and Touchstone columns only.
    require(columns < 1e-5 and error < 2e-4, "Y-SIM columns or S1P disagree")
    v, change = np.array([[r["vbias"], r["capacitance_change_percent"]] for r in chart["vbias_values"]], dtype=float).T
    require(v[0] == change[0] == 0 and v[-1] == 6.3 and np.all(np.diff(v) > 0)
            and np.isfinite(change).all() and np.all(change > -100), "invalid Y-SIM bias")
    return dict(sha256=PLOT_HASH, url="https://search.kemet.com/sim/plot/"+PART,
                declaredHz=[chart["freq_min"], chart["freq_max"]], sampledHz=[rows[0]["frequency"], rows[-1]["frequency"]],
                ambientC=25, usedHz=[grid[0], grid[-1]], samplesUsed=len(grid),
                maxRelativeColumns=columns, maxRelativeS1pZ=error, biasV=v.tolist(), changePercent=change.tolist(),
                sweepBiasV=None, biasApplied=False)


def load(folder, freq):
    """Return one passive S1P impedance per requested frequency in Hz and provenance."""
    freq = np.asarray(freq)
    require(freq.ndim == 1 and freq.dtype.kind in "iuf" and len(freq) and np.all(freq[1:] > freq[:-1])
            and BAND[0] <= freq[0] and freq[-1] <= BAND[1], "unsorted or out-of-band frequency")
    raw = (folder/(PART+".zip")).read_bytes()
    require(source.digest(raw) == ARCHIVE, "unverified YAGEO archive")
    chart = json.loads(source.frozen(folder/(PART+".json"), PLOT_HASH))
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        require(sorted(archive.namelist()) == [PART+".S1P", PART+".S2P"], "different MPN or port count")
        one = _network(archive, 1, "E4990A", 20, 120e6)
        two = _network(archive, 2, "E5061B", 1e4, 500e6)
    f, reflection = one.f, one.s[:, 0, 0]
    require(np.all(abs(reflection) < 1), "nonpassive S1P")
    z = 50*(1+reflection)/(1-reflection)
    error = float(abs(one.z[:, 0, 0]/z-1).max())
    require(error < 1e-10, "inconsistent S1P conversion")
    import skrf

    info = dict(partNumber=PART, nominalF=1e-6, package="0201", sha256=ARCHIVE, referenceOhm=50, bandHz=list(BAND),
                url="https://yageogroup.com/search/query/spice/"+PART,
                modelHz=[f[0], f[-1]], samples=len(f), usedHz=[float(freq[0]), float(freq[-1])],
                instrument="E4990A", scikitRF=skrf.__version__, maxRelativeS1pZ=error,
                plot=_plot(chart, f, z), s2p=_two_port(two, f, z),
                model="Linear interpolation of complex S1P Z. Bias, temperature and fixture removal unknown.")
    return sample(f, z, freq), info
