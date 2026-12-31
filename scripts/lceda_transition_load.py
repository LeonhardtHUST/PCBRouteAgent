"""Load RFSoC SATA_RX with the two YAGEO one-port impedances at C77 and C78.

Use the benchmark environment with scikit-rf. Recompute the planar channel
from the saved PCB and independent readback. The matching ports end at the
far capacitor terminals, before the separate traces to U9.
"""

import argparse
import io
import json
import zipfile
from pathlib import Path

import numpy as np

from . import lceda_load as load
from . import lceda_return as traces
from . import lceda_transition_si as si
from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import digest, read, require

PART = "CC0603KRX7R8BB104"
URL = "https://yageogroup.com/search/query/spice/" + PART
ARCHIVE = "716361143615ba9bf9d9563d05c9e04b1d73671d81cf379ea1c5fa69db4d85a1"
PAIR = ["/serial_port/sata_rx_p", "/serial_port/sata_rx_n"]
PINS = [["P10.41", "C77.2"], ["P10.43", "C78.2"]]
MIXED_OHM = [100, 100, 25, 25]


def vendor(archive):
    """The reviewed ZIP contains a 50 ohm, RI, Hz S1P, despite the URL."""
    raw = archive.read_bytes()
    require(source.digest(raw) == ARCHIVE, "unverified YAGEO archive")
    from skrf.network import Network

    name = PART + ".S1P"
    with zipfile.ZipFile(io.BytesIO(raw)) as data:
        content = data.read(name)
    f, real, imag = np.loadtxt(io.BytesIO(content), skiprows=5).T
    reflection = real + 1j*imag
    require(len(f) == 401 and f[0] == 20 and f[-1] == 120e6 and np.all(np.diff(f) > 0)
            and np.all(abs(reflection) < 1), "invalid S1P")
    z = 50*(1+reflection)/(1-reflection)
    stream = io.StringIO(content.decode("ascii"))
    stream.name = name
    check = Network(stream)
    error = float(abs(check.z[:, 0, 0]/z-1).max())
    require(check.nports == 1 and np.all(check.z0 == 50) and np.array_equal(check.f, f)
            and error < 1e-10, "inconsistent S1P conversion")
    return f, z, error


def sample(f, z, frequencies):
    """Linearly interpolate complex series impedance only within the published grid."""
    require(f.ndim == 1 and f.shape == z.shape and len(f) and np.isfinite(f).all() and f[0] > 0
            and np.all(np.diff(f) > 0) and np.isfinite(z).all() and np.all(z.real >= 0), "invalid device model")
    require(len(frequencies) and np.all(np.diff(frequencies) > 0) and f[0] <= frequencies[0]
            and frequencies[-1] <= f[-1], "unsorted or out-of-band frequency")
    return np.interp(frequencies, f, z)


def series(s, z):
    """Move d2/c2 across two identical series impedances, retaining all reflections."""
    require(z.ndim == 1 and s.shape == (len(z), 4, 4) and np.isfinite(s).all() and np.isfinite(z).all()
            and np.all(z.real >= 0), "invalid series impedance or channel")
    # Modal series terms 2Z and Z/2 have respective references 100 and 25 ohms.
    # For unit incident waves outside the capacitors, i = (I-S) (I-D i).
    current = np.eye(4)-s
    drop = z[:, None, None]/100 * np.diag([0, 1, 0, 1])
    return np.eye(4) - np.linalg.solve(np.eye(4) + current @ drop, current)


def _connected(frequencies, s, z):
    """Independently connect one ABCD two-port to each single-ended output."""
    from skrf.frequency import Frequency
    from skrf.network import Network, connect

    freq = Frequency.from_f(frequencies, unit="hz")
    # A length-four vector would be read as a frequency-dependent reference on a four-point grid.
    channel = Network(frequency=freq, s=s, z0=np.tile(MIXED_OHM, (len(z), 1)))
    channel.gmm2se(2)  # P1, N1, P2, N2
    abcd = np.tile(np.eye(2, dtype=complex), (len(z), 1, 1))
    abcd[:, 0, 1] = z
    capacitor = Network(frequency=freq, a=abcd, z0=50)
    for port in (2, 3):
        channel = connect(channel, port, capacitor, 0)
    channel.se2gmm(2)
    return channel.s


def analyze(line, model):
    """Use verified lceda_transition_si.analyze output. Explicitly list skipped samples."""
    f, z, conversion = model
    require(line["pins"] == PINS and line["portOhm"] == 50 and line["mixedOrder"] == ["d1", "d2", "c1", "c2"]
            and line["portLocation"] in ("pad and annulus edges", "nominal track endpoints including lands")
            and line["numericalAgreement"] is True, "unverified SATA_RX ports or SI solve")
    grid = np.asarray(line["frequenciesHz"])
    real, imag = (np.asarray(line[key]) for key in ("mixedReal", "mixedImag"))
    require(grid.ndim == 1 and np.all(np.isfinite(grid) & (grid > 0)) and np.all(np.diff(grid) > 0)
            and real.shape == imag.shape == (len(grid), 4, 4) and np.isfinite(real).all() and np.isfinite(imag).all(),
            "invalid mixed-mode response")
    require(len(f) and 0 <= conversion < 1e-10, "unverified S1P conversion")
    inside = (grid >= f[0]) & (grid <= f[-1])
    frequencies = grid[inside]
    impedance = sample(f, z, frequencies)
    bare = (real+1j*imag)[inside]
    loaded = series(bare, impedance)
    check = _connected(frequencies, bare, impedance)
    require(np.isfinite(loaded).all() and np.isfinite(check).all(), "nonfinite loaded channel")
    delta = float(abs(loaded-check).max())
    matrices = np.stack([bare, loaded])
    singular = float(np.linalg.svd(matrices, compute_uv=False).max())
    reciprocity = float(abs(matrices-matrices.swapaxes(-1, -2)).max())
    require(singular <= 1.000001 and reciprocity < 1e-8, "active or nonreciprocal channel")

    def response(s):
        return dict(sdd11Abs=abs(s[:, 0, 0]).tolist(), sdd21Abs=abs(s[:, 1, 0]).tolist(),
                    scd21Abs=abs(s[:, 3, 0]).tolist(), mixedReal=s.real.tolist(), mixedImag=s.imag.tolist())

    return dict(frequenciesHz=frequencies.tolist(), excludedHz=grid[~inside].tolist(),
                portLocation=line["portLocation"], pins=line["pins"], loadedPins=[["P10.41", "C77.1"], ["P10.43", "C78.1"]],
                mixedOrder=line["mixedOrder"], mixedOhm=MIXED_OHM, bare=response(bare), loaded=response(loaded),
                seriesRealOhm=impedance.real.tolist(), seriesImagOhm=impedance.imag.tolist(),
                checks=dict(maxDeltaMixedS=delta, maxRelativeS1pZ=conversion, maxSingular=singular,
                            maxReciprocity=reciprocity, planar=line["checks"]),
                numericalAgreement=delta < 1e-10, productAcceptance=None)


def bind(parts, paths):
    """Check polarity and the two terminals of each AC coupling part against the frozen BOM."""
    connector = parts["P10"]["properties"]
    require(connector["PART_NUMBER"] == "MDT420M03001" and connector["MFG.#1"] == "Amphenol"
            and connector["Value"] == "MDT-420-M-03-001" and parts["U9"]["properties"]["Value"] == "XCZU47",
            "unexpected connector or receiver")
    require([[p["pin"] for p in path["ports"]] for path in paths] == PINS, "wrong SATA_RX pins")
    for i, path in enumerate(paths):
        ref, side = ("C77", "p") if i == 0 else ("C78", "n")
        cap = parts[ref]
        props = cap["properties"]
        require(cap["footprint"] == "my-footprints:CC0603" and props["MFG.#1"] == "Yageo"
                and props["PART_NUMBER"] == PART and cap["nominalSI"] == 1e-7 and not cap["excluded"]
                and props["PART DESC"] == "CAP Ceramic 0.1µF 25V ±10% X7R Type 0603"
                and len(cap["pads"]) == 2, "unverified coupling capacitor")
        for layer, port in enumerate(path["ports"], 1):
            device, number = port["pin"].split(".")
            require([p["id"] for p in parts[device]["pads"] if p["number"] == number and p["net"] == PAIR[i]
                     and p["layer"] == layer] == [port["id"]], "different terminal pad")
        net = "gtr1_sata_rx_"+side
        require([p["number"] for p in cap["pads"] if p["net"] == net and p["layer"] == 2] == ["1"]
                and [p["number"] for p in parts["U9"]["pads"] if p["net"] == net] == [("AG38", "AG39")[i]],
                "wrong far terminal or receiver net")


def simulate(root, archive):
    """Recompute both land boundaries on all S1P samples and the planar solver's test grid."""
    import skrf

    model = vendor(archive)
    saved, = (root/"project/pcb").glob("*.epcb2")
    evidence = root/"evidence"
    snapshot = evidence/"reopened.json"
    text, raw = saved.read_bytes(), snapshot.read_bytes()
    disk = read(evidence/"disk.json")
    a, b = [read(evidence/(name+"-intent.json")) for name in ("save", "reopened")]
    require(disk["explicit"] is True and disk["sha256"] == source.digest(text) and read(evidence/"save.json") is True
            and a["binding"] == b["binding"] and a["binding"]["project"]
            and all(a[k] and b[k] and a[k] != b[k] for k in ("session", "renderer")), "missing independent reopen")
    board = text.decode()
    data, stack, order, _, proof = load.geometry.extract(board, json.loads(raw))
    require(proof["pcb"] == a["binding"]["pcb"] and not proof["ratlines"] and not proof["drcCategories"],
            "different or unverified PCB")
    parts = load.bind(source.source_board(), board, data, stack, order)
    paths = [traces.route(data[net]) for net in PAIR]
    bind(parts, paths)
    results = {}
    frequencies = np.union1d(model[0], si.FREQUENCIES)
    for name, regions in (("cut", si.regions(data, PAIR)), ("full", None)):
        line = si.analyze(paths, stack, order, frequencies=frequencies, pad_regions=regions)
        results[name] = analyze(line, model)
    require(saved.read_bytes() == text and snapshot.read_bytes() == raw, "changed PCB or snapshot")
    return dict(inputs=dict(saved=source.digest(text), reopened=source.digest(raw), kicad=source.PCB_HASH, archive=ARCHIVE),
                programs={p.name: digest(p) for p in (Path(__file__), Path(si.__file__), Path(load.__file__),
                                                      Path(source.__file__), Path(traces.__file__))},
                part=PART, modelUrl=URL, pair=PAIR, nativeSamples=len(model[0]), modelHz=[model[0][0], model[0][-1]],
                scikitRF=skrf.__version__, profiles=line["profiles"], maskAssumptions=line["maskAssumptions"],
                **results, numericalAgreement=all(r["numericalAgreement"] for r in results.values()), productAcceptance=None,
                assumptions=[line["model"], "Identical series Z from the published S1P. Linear complex Z interpolation.",
                             "Bias, temperature, fixture removal, assembly and device mismatch are unknown.",
                             "50 ohm single-ended matched test ports. Excludes connector, downstream routes and U9.",
                             "scikit-rf verifies the embedding calculation on the same channel, without board measurements."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "archive", "out"):
        parser.add_argument("--"+key, required=True, type=Path)
    args = parser.parse_args()
    result = simulate(args.root, args.archive)
    with args.out.open("x") as stream:
        json.dump(result, stream, allow_nan=False)
        stream.write("\n")
    print(json.dumps({k: result[k]["checks"] for k in ("cut", "full")}))
    raise SystemExit(0 if result["numericalAgreement"] else 1)
