"""Drive RFSoC U9 supply pads into the verified subset of YAGEO bypasses.

Run in the benchmark environment with scikit-rf and ngspice. For a changed
copy, supply the reviewed verified.json from lceda_transition_feedback verify
and its SHA-256. The network omits plane spreading and unmodelled devices.
Use --plots for the separate C79-C84 frequency response and DC bias trials.
"""

import argparse
import io
import json
import math
import subprocess
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.sparse.linalg import splu

from . import lceda_load as load
from . import lceda_load_pdn as pdn
from . import lceda_native_transition as native
from . import lceda_transition_load as device
from . import prepare_lceda_rfsoc as source
from .lceda_coupon_sim import digest, read, require

RF24 = dict(board="aefdfeecc2733fb7a268572985d5d86004d21b2f9606ccc85afea3abb20d1c7a",
            snapshot="a89301512f1146066da41f86628f9f952bccd78336e876b80a172549649836b7",
            pcb=source.uid(source.PCB_HASH))
RAILS = {"VCC_3.3V": 20, "VCC_1.8V": 22}
VOLTAGES = {"VCC_3.3V": 3.3, "VCC_1.8V": 1.8}
BULK = "GRM21BC80G107ME15L"
PLOT_PART = "CC0603KRX7R7BB105"
PLOT_REFS = {f"C{i}" for i in range(79, 85)}
PLOT_HASHES = {
    PLOT_PART: "06a6c76a32773a87d7618397e6f00a8a9ffc0220aa80bedbb553b7c8c440eefc",
    device.PART: "205f1ef502493903d1622c521adb3e5483d991c43ce8dc0e2d7da326a0001781",
    "CC0402KRX5R5BB105": "c3e45363f89e8d995ec3412f7e697a6a53f4d82936e058250f918919925b040b",
    "CC0402MRX5R5BB106": "20a342931149f832a44d2f8d754187360a3fe84874965437ac8434b694158520",
    "CC0402MRX5R6BB104": "2901b75e1b0a81ffe9e4a41bbbc9a9adfafd21fa9109bbef441dcc388750af1e",
    "CC0603KRX5R5BB106": "ea9409b2c2de5c52bc8fded6a7d2aa017bb42b271fa2e953fb54ce0f8e29ce5b",
}
SPICE_TOLERANCE = 1e-6
MODELS = {
    device.PART: (device.ARCHIVE, 1e-7, "0.1µF 25V ±10% X7R"),
    "CC0402KRX5R5BB105": ("9401bb3b8a4aa009e471587fc0b823cad5ca428496d99b04fb88165e8d1b3d3c",
                           1e-6, "1uF 6.3V ±10% X5R"),
    "CC0402MRX5R5BB106": ("cc5376a1e70108a34c348e3c72a7c3b51e4ef7531c3b9ab79970b7e73c8747a6",
                           10e-6, "10uF 6.3V ±20% X5R"),
    "CC0402MRX5R6BB104": ("9e12821e50ada08b5381b41af7fb3e4dee6161213e26c261016e3d4c24a4c677",
                           1e-7, "0.1uF 10V ±20% X5R"),
    "CC0603KRX5R5BB106": ("59d38524c94e52127908df927ee912e692000c0ebcb8ee0adc9d280a422bed91",
                           10e-6, "10uF 6.3V ±10% X5R"),
}


def vendor(path, number):
    """Verify the raw manufacturer's ZIP before reading the exact one-port member."""
    if number == device.PART:
        return device.vendor(path)
    raw = path.read_bytes()
    require(number in MODELS and source.digest(raw) == MODELS[number][0], "unverified YAGEO archive")
    from skrf.network import Network

    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        name = number + ".S1P"
        require(archive.namelist() == [name], "different MPN or port count")
        content = archive.read(name)
    stream = io.StringIO(content.decode("ascii"))
    stream.name = name
    parsed = Network(stream)
    f, real, imag = np.loadtxt(io.BytesIO(content), skiprows=5).T
    s = real + 1j*imag
    require(parsed.nports == 1 and np.all(parsed.z0 == 50) and np.array_equal(parsed.f, f)
            and len(f) == 401 and f[0] == 20 and f[-1] == 120e6 and np.all(np.diff(f) > 0)
            and np.all(abs(s) < 1), "invalid S1P")
    z = 50*(1+s)/(1-s)
    error = float(abs(parsed.z[:, 0, 0]/z-1).max())
    require(error < 1e-10, "inconsistent S1P conversion")
    return f, z, error


def plot_model(path, number, control):
    """Check Y-SIM typical curves on the samples bracketing the 1–100 kHz sweep."""
    sha = PLOT_HASHES[number]
    raw = json.loads(source.frozen(path, sha))
    require(raw["part_number"] == number and raw["ambient_temp_c"] == "25", "wrong Y-SIM part or temperature")
    rows = raw["frequency_values"]
    grid = np.array([r["frequency"] for r in rows], dtype=float)
    require(len(grid) and np.isfinite(grid).all() and np.all(np.diff(grid) > 0)
            and max(raw["freq_min"], grid[0]) <= pdn.FREQ[0] < pdn.FREQ[-1] <= min(raw["freq_max"], grid[-1]),
            "invalid Y-SIM frequency coverage")
    start = np.searchsorted(grid, pdn.FREQ[0], side="right") - 1
    stop = np.searchsorted(grid, pdn.FREQ[-1]) + 1
    f = grid[start:stop]
    # C is the series equivalent. The signed inductance column represents
    # the same reactance. The S columns have no declared port convention.
    fields = ("esr", "capacitance", "impedance", "inductance")
    data = np.array([[r.get(k) for k in fields] for r in rows[start:stop]], dtype=float)
    r, c, mag, inductance = data.T
    require(raw["freq_min"] <= f[0] and f[-1] <= raw["freq_max"] and np.isfinite(data).all()
            and np.all((r > 0) & (c > 0) & (mag > 0) & (inductance < 0)), "invalid Y-SIM capacitive data")
    z = r + 1/(2j*np.pi*f*c)
    z_error = float(abs(abs(z)/mag-1).max())
    x_error = float(abs(2*np.pi*f*inductance/z.imag-1).max())
    require(max(z_error, x_error) < .01, "inconsistent Y-SIM columns")
    sampled = device.sample(f, z, pdn.FREQ)
    info = dict(sha256=sha, url="https://search.kemet.com/sim/plot/"+number, ambientC=25, sweepBiasV=None,
                sampledHz=[grid[0], grid[-1]], declaredHz=[raw["freq_min"], raw["freq_max"]],
                usedHz=[f[0], f[-1]], samplesUsed=len(f), maxRelativeZ=z_error, maxRelativeX=x_error)
    if number != PLOT_PART:
        error = float(abs(sampled/control[number]-1).max())
        require(error < 1e-5, "Y-SIM and matching S1P disagree")
        info["maxRelativeS1pZ"] = error
    v, change = np.array([[r["vbias"], r["capacitance_change_percent"]] for r in raw["vbias_values"]], dtype=float).T
    # CC0402MRX5R5BB106 has two identical copies of every voltage point.
    require(np.isfinite(v).all() and np.isfinite(change).all() and np.all(change > -100) and v[0] == change[0] == 0
            and np.all(np.diff(v) >= 0) and np.all((np.diff(v) != 0) | (np.diff(change) == 0)), "invalid Y-SIM bias")
    keep = np.r_[True, np.diff(v) > 0]
    info.update(biasRangeV=[v[0], v[-1]], duplicateBiasRows=int((~keep).sum()))
    return sampled, (v[keep], change[keep]), info


def bias_trial(caps, curves, voltage):
    """Scale only ideal nameplate C. The bias applied in the frequency data is unknown."""
    samples, change, total = {}, {}, 0.
    for cap in caps.values():
        number = cap["partNumber"]
        v, percent = curves[number]
        require(v[0] <= voltage <= v[-1], "voltage outside Y-SIM curve")
        change[number] = float(np.interp(voltage, v, percent))
        value = cap["nominalF"]*(1+change[number]/100)
        samples[number] = 1/(2j*np.pi*pdn.FREQ*value)
        total += value
    return samples, dict(voltageV=voltage, changePercent=change, trialF=total)


def capacitors(parts, rail, planes, *, include_plot=False):
    """Orient each two-terminal branch by net, including reversed pin numbers."""
    accepted, bulk, excluded = {}, {}, {}
    for ref, part in sorted(parts.items()):
        pads = part["pads"]
        if not ref.startswith("C") or {p["net"] for p in pads} != {rail, "GND"}:
            continue
        props = part["properties"]
        number = props["PART_NUMBER"]
        reason = part["excluded"]
        if len(pads) != 2 or {p["number"] for p in pads} != {"1", "2"}:
            reason = "ambiguous capacitor terminals"
        elif not all(p["id"] in planes[p["net"]].contacts for p in pads):
            reason = "unconfirmed supply or return contact"
        elif number == PLOT_PART and not include_plot:
            reason = "vendor ZIP contains CC0603KPX7R6BB105.S2P, a different part and port count"
        elif number not in MODELS and number not in (BULK, PLOT_PART):
            reason = reason or "no reviewed S1P"
        if reason:
            excluded[ref] = dict(partNumber=number, nominalF=part["nominalSI"], reason=reason)
            continue
        if number == BULK:
            maker, package, value, spec = "Murata", "CC0805", 100e-6, "100uF 4V ±20% X6S"
            excluded[ref] = dict(partNumber=number, nominalF=value, reason="nameplate trial only, no reviewed S1P")
        elif number == PLOT_PART:
            require(rail == "VCC_3.3V" and ref in PLOT_REFS, "wrong C79-C84 binding")
            maker, package, value, spec = "Yageo", "CC0603", 1e-6, "1uF 16V ±10% X7R"
        else:
            maker, package = "Yageo", number[:6]
            _, value, spec = MODELS[number]
        require(props["MFG.#1"] == maker and props["Value"] == package
                and part["footprint"] == "my-footprints:" + package
                and props["PART DESC"] == f"CAP Ceramic {spec} Type {package[2:]}"
                and math.isclose(part["nominalSI"], value, rel_tol=1e-12), "conflicting capacitor " + ref)
        terminals = sorted(pads, key=lambda p: p["net"] == "GND")
        group = bulk if number == BULK else accepted
        group[ref] = dict(partNumber=number, nominalF=value, pins=[ref+"."+p["number"] for p in terminals],
                          ids=[p["id"] for p in terminals])
    require(accepted, "no verified bypasses on " + rail)
    return accepted, bulk, excluded


def ports(u9, rail, planes):
    """Use only explicit U9 supply functions and nearest connected U9 ground functions."""
    part = u9["properties"]["Value"]
    require(part == "XCZU47" and u9["footprint"] == "my-footprints:FFVG1517", "wrong RFSoC")
    pads = [dict(p, pin="U9."+p["number"]) for p in u9["pads"]]
    returns = [p for p in pads if p["net"] == "GND" and p["id"] in planes["GND"].contacts
               and pdn.pin_role(p, part) == "ground"]
    require(returns, "no verified U9 ground")
    rows, excluded = [], []
    for p in sorted(pads, key=lambda pin: pin["pin"]):
        if p["net"] != rail:
            continue
        if p["id"] not in planes[rail].contacts or pdn.pin_role(p, part) != "supply":
            excluded.append(p["pin"])
            continue
        negative = min(returns, key=lambda q: (math.dist(p["xyMil"], q["xyMil"]), q["id"]))
        rows.append(dict(pdn.port_info(p, negative, part), ids=[p["id"], negative["id"]]))
    require(rows and len({tuple(row["ids"]) for row in rows}) == len(rows), "missing or duplicate U9 supply port")
    return rows, excluded


def driving_point(copper, branches, pairs, size, impedance, *, frequencies=None):
    """Stamp 1/Z(f) directly. Each unit-current RHS drives just one physical pin pair."""
    if frequencies is None:
        require((impedance.imag < 0).all(), "invalid capacitive samples")
    grid = pdn.FREQ if frequencies is None else pdn.frequency_grid(frequencies)
    require(impedance.shape == (len(branches), len(grid)) and np.isfinite(impedance).all()
            and (impedance.real >= 0).all() and (abs(impedance) > 0).all(), "invalid capacitive or RLC samples")

    def incidence(edges):
        nodes = np.asarray(edges).ravel()
        matrix = coo_matrix((np.tile([1., -1.], len(edges)), (nodes, np.repeat(np.arange(len(edges)), 2))),
                            shape=(size, len(edges)))
        return matrix.tocsc()[1:]  # node 0 is the reference island

    stamp = incidence([(a, b) for a, b, *_ in copper] + branches)
    excitation = incidence(pairs).toarray().astype(complex)
    conductance = [1/r for _, _, r, *_ in copper]
    result = []
    for z in impedance.T:
        admittance = stamp @ diags(np.r_[conductance, 1/z]) @ stamp.T
        voltages = splu(admittance.tocsc()).solve(excitation)
        result.append(np.sum(excitation * voltages, axis=0))
    values = np.array(result).T
    require(np.isfinite(values).all() and (values.real > 0).all()
            and (frequencies is not None or (values.imag < 0).all()), "invalid response")
    return values


def spice(copper, branches, pairs, impedance, out, *, frequencies=None):
    """Use independent 1 V circuits. Each series branch matches its S1P at one frequency only."""
    out.mkdir()
    rows = []
    for i, hz in enumerate(pdn.FREQ if frequencies is None else pdn.frequency_grid(frequencies)):
        deck = ["* U9 bypass subset at one frequency"]
        currents = []
        for j, (positive, negative) in enumerate(pairs):
            def node(k):
                return f"p{j}n{k}" if k else "0"

            deck.append(f"V{j} {node(positive)} {node(negative)} DC 0 AC 1")
            currents.append(f"i(v{j})")
            for k, (a, b, resistance, *_) in enumerate(copper):
                deck.append(f"Rwire{j}_{k} {node(a)} {node(b)} {resistance}")
            for k, ((a, b), z) in enumerate(zip(branches, impedance[:, i], strict=True)):
                mid = node(a)
                if not z.imag:
                    require(z.real > 0, "invalid resistive sample")
                    deck.append(f"Rpart{j}_{k} {mid} {node(b)} {z.real}")
                    continue
                if z.real:
                    mid = f"x{j}_{k}"
                    deck.append(f"R{mid} {node(a)} {mid} {z.real}")
                if z.imag < 0:
                    deck.append(f"C{j}_{k} {mid} {node(b)} {-1/(math.tau*hz*z.imag)}")
                else:
                    deck.append(f"L{j}_{k} {mid} {node(b)} {z.imag/(math.tau*hz)}")
        deck.extend([".control", "set numdgt=16", "set wr_singlescale", f"ac lin 1 {hz} {hz}",
                     f"wrdata {i}.dat " + " ".join(currents), "quit", ".endc", ".end"])
        (out/f"{i}.cir").write_text("\n".join(deck)+"\n")
        with (out/f"{i}.log").open("w") as log:
            subprocess.run(["ngspice", "-n", "-b", f"{i}.cir"], cwd=out, stdout=log,
                           stderr=subprocess.STDOUT, check=True, timeout=60)
        row = np.loadtxt(out/f"{i}.dat")
        require(row.shape == (1+2*len(pairs),) and math.isclose(row[0], hz, rel_tol=1e-12)
                and np.isfinite(row).all(), "invalid ngspice grid or currents")
        current = row[1::2] + 1j*row[2::2]
        require((abs(current) > 0).all(), "open ngspice port")
        rows.append(-1/current)
    return np.array(rows).T


def spread(plane, root, edges, mapping, size, sheet):
    """Replace an inner equipotential island by its full reduced via network."""
    ids = sorted({uid for a, b, _, kind, uid in plane.edges if b == plane.root and kind == "via"})
    require(len(ids) >= 2 and root not in mapping.values(), "expected an inner via-fed island")
    # Keep the old plane node for one drill rim only. Open via ends may
    # have been pruned by subset(), but their sheet electrodes remain.
    contacts = dict(zip(ids, [root, *range(size, size+len(ids)-1)], strict=True))
    result = []
    for a, b, r, kind, uid in edges:
        require(a != root and (b != root or (kind == "via" and uid in contacts)), "invalid via attachment")
        result.append((a, contacts[uid] if b == root else b, r, kind, uid))
    seen = set()
    for a, b, r in sheet:
        key = tuple(sorted((a, b)))
        require(a in contacts and b in contacts and a != b and key not in seen and math.isfinite(r) and r > 0,
                "invalid sheet branch")
        seen.add(key)
        result.append((contacts[a], contacts[b], r, "sheet", "/".join(key)))
    require(len(seen) == len(ids)*(len(ids)-1)//2, "incomplete sheet")
    return result, size+len(ids)-1


def network(rail, planes, caps, tests, samples, out, *, frequencies=None, sheet=None):
    """Compare the same contacted branches at nominal C and with manufacturer Z."""
    pins = {uid for item in [*caps.values(), *tests] for uid in item["ids"]}
    nodes, copper, size = {}, [], 0
    for plane in (planes["GND"], planes[rail]):
        root = size
        edges, mapping, size = plane.subset(sorted(pins & plane.contacts.keys()), size, False)
        if plane is planes[rail] and sheet is not None:
            edges, size = spread(plane, root, edges, mapping, size, sheet)
        nodes.update(mapping)
        copper.extend(edges)
    require(nodes.keys() == pins, "unconfirmed supply network terminal")
    pairs = [tuple(nodes[uid] for uid in item["ids"]) for item in tests]
    unique = list(dict.fromkeys(pairs))
    branches = [tuple(nodes[uid] for uid in cap["ids"]) for cap in caps.values()]
    z = np.stack([samples[cap["partNumber"]] for cap in caps.values()])
    grid = pdn.FREQ if frequencies is None else frequencies
    actual = driving_point(copper, branches, unique, size, z, frequencies=frequencies)
    check = spice(copper, branches, unique, z, out, frequencies=frequencies)
    require(check.shape == actual.shape and np.isfinite(check).all(), "incomplete ngspice result")
    error = float(abs(check/actual-1).max())
    ideal = [(a, b, caps[ref]["nominalF"], "C", ref) for (a, b), ref in zip(branches, caps, strict=True)]
    nominal = pdn.impedance(copper + ideal, unique, size, frequencies=grid)
    peak, index = np.unravel_index(abs(actual).argmax(), actual.shape)
    rows = [unique.index(p) for p in pairs]
    # Many distinct U9 pads have identical fanouts to ideal islands. Do not
    # rank them by sparse-solver roundoff.
    maximum = abs(actual[peak, index])
    worst = [test["pins"] for test, row in zip(tests, rows, strict=True)
             if math.isclose(abs(actual[row, index]), maximum, rel_tol=SPICE_TOLERANCE)]
    return dict(copper=copper, nodes=size, branchRefs=list(caps), branchNodes=branches, portNodes=pairs,
                uniqueNodePairs=unique, physicalPairs=len(tests), rows=rows,
                realOhm=actual.real.tolist(), imagOhm=actual.imag.tolist(),
                nominalRealOhm=nominal.real.tolist(), nominalImagOhm=nominal.imag.tolist(),
                peakPinPairs=worst, peakHz=grid[index], peakOhm=maximum,
                nominalAtPeakOhm=abs(nominal[peak, index]), maxNominalDeltaOhm=float(abs(actual-nominal).max()),
                ngspicePoints=actual.size, maxNgspiceRelative=error, numericalAgreement=error <= SPICE_TOLERANCE)


def stage(root, verified, verified_sha256, *, terminal=None, terminal_sha256=None, repour=None):
    """Anchor the baseline or bind a changed copy to the protected-copper verification."""
    saved, = (root/"project/pcb").glob("*.epcb2")
    evidence = root/"evidence"
    text, raw = saved.read_bytes(), (evidence/"reopened.json").read_bytes()
    info = dict(board=source.digest(text), snapshot=source.digest(raw), pcb=RF24["pcb"])
    base = info
    require(repour is None or terminal is not None, "missing terminal parent of repour")
    if terminal is not None:
        require(verified is not None, "missing verified terminal parent")
        channel = json.loads(source.frozen(terminal, terminal_sha256))
        receipt = read(evidence/"repair-verified.json")
        base = channel["parent"]
        require(("repour" in channel) == (repour is not None), "terminal repour scope mismatch")
        expected = channel["inputs"] if repour is None else channel["repour"]["original"]
        require(channel["verified"] == verified_sha256 and expected == info and base["pcb"] == info["pcb"]
                and channel["request"] == receipt["request"] and base["board"] == receipt["baseline"]
                and info["board"] == receipt["saved"] and receipt["explicitSave"] is True
                and not receipt["reopened"]["ratlines"] and not receipt["reopened"]["drc"]
                and len(channel["lineIds"]) == 8 and set(channel["lineIds"]) == set(read(evidence/"write.json")["ids"])
                and len(set(channel["lineIds"])) == receipt["added"] == 8, "unbound terminal copy")
    else:
        require(terminal_sha256 is None, "missing terminal report")
    if verified is None:
        require(verified_sha256 is None and info == RF24, "expected RF24 or a verified transition")
    else:
        result = json.loads(source.frozen(verified, verified_sha256))
        stages = result["stages"]
        require(stages["original"]["source"] == RF24 and base == stages["repoured"]["source"]
                and stages["lines"]["source"] == {k: result["binding"][k] for k in RF24}
                and [[p["pin"] for p in leg] for leg in stages["repoured"]["ports"]] == device.PINS
                and result["binding"]["viaId"] and result["binding"]["rebuilt"] == 89,
                "wrong verified transition")
    if terminal is None:
        receipt = read(evidence/"repour.json")
        require(verified is None or receipt["returnVia"]["id"] == result["binding"]["viaId"], "wrong repoured via")
    native.saved_write(root, info, receipt)
    if repour is not None:
        text, raw, info = native.repour_only(repour, text, raw, info["pcb"], expected["snapshot"],
                                             channel["repour"]["receiptSha256"], channel["inputs"]["snapshot"])
        require(info == channel["inputs"], "repour differs from terminal channel")
    return text, raw, info


def simulate(root, models, out, verified=None, verified_sha256=None, plots=None, terminal=None, terminal_sha256=None,
             repour=None):
    import skrf

    modules = (source, load, load.geometry, load.geometry.native, load.geometry.readback, native, pdn, device)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    def read_stage():
        return stage(root, verified, verified_sha256, terminal=terminal, terminal_sha256=terminal_sha256, repour=repour)

    text, raw, inputs = read_stage()
    data, stack, order, fills, proof = load.geometry.extract(text.decode(), json.loads(raw))
    require(inputs["pcb"] == proof["pcb"] and not proof["ratlines"] and not proof["drcCategories"]
            and set(RAILS) | {"GND", *device.PAIR} <= data.keys(), "unexpected PCB, networks or DRC")
    parts = load.bind(source.source_board(), text.decode(), data, stack, order)
    planes = {name: pdn.Plane(data[name], stack, order, fills, name == "GND") for name in ("GND", *RAILS)}
    require({name: plane.info["layer"] for name, plane in planes.items()} == dict(RAILS, GND=15),
            "different supply or GND islands")
    samples, archives = {}, {}
    for number, (sha, value, spec) in MODELS.items():
        f, z, error = vendor(models/(number+".zip"), number)
        samples[number] = device.sample(f, z, pdn.FREQ)
        archives[number] = dict(sha256=sha, url="https://yageogroup.com/search/query/spice/"+number,
                                nominalF=value, rating=spec, package=number[2:6], referenceOhm=50,
                                samples=len(f), modelHz=[f[0], f[-1]], maxRelativeS1pZ=error)
    curves, chart_info = {}, {}
    if plots is not None:
        for number in PLOT_HASHES:
            z, curves[number], chart_info[number] = plot_model(plots/(number+".plot.json"), number, samples)
            if number == PLOT_PART:
                samples[number] = z
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    results, cases = {}, []
    for rail in RAILS:
        caps, bulk, omitted = capacitors(parts, rail, planes)
        tests, skipped = ports(parts["U9"], rail, planes)
        require(bulk, "missing contacted bulk capacitors")
        report = network(rail, planes, caps, tests, samples, out/rail)
        # Estimate sensitivity to omitting the largest nameplate values.
        trial = network(rail, planes, caps | bulk, tests, samples | {BULK: 1/(2j*np.pi*pdn.FREQ*100e-6)},
                        out/(rail+"_ideal_bulk"))
        results[rail] = dict(capacitors=caps, excluded=omitted, ports=tests, excludedU9=skipped,
                             partCounts=Counter(c["partNumber"] for c in caps.values()),
                             nominalF=math.fsum(c["nominalF"] for c in caps.values()),
                             idealBulkTrial=dict(added=bulk, **trial), **report)
        cases.extend((report, trial))
        if plots is not None:
            if rail == "VCC_3.3V":
                extended, _, _ = capacitors(parts, rail, planes, include_plot=True)
                added = {ref: cap for ref, cap in extended.items() if ref not in caps}
                require(added.keys() == PLOT_REFS, "missing C79-C84 plot contacts")
                caps = extended
                mixed = network(rail, planes, caps, tests, samples, out/(rail+"_plot"))
                results[rail]["plotTrial"] = dict(added=added, **mixed)
                cases.append(mixed)
            biased, details = bias_trial(caps, curves, VOLTAGES[rail])
            response = network(rail, planes, caps, tests, biased, out/(rail+"_bias"))
            results[rail]["biasTrial"] = dict(details, **response)
            cases.append(response)
    require(read_stage() == (text, raw, inputs), "board or snapshot changed")
    require(all(digest(p) == hashes[p.name] for p in programs) and digest(source.SOURCE/"bpm_dfe.kicad_pcb") == source.PCB_HASH
            and all(digest(models/(k+".zip")) == row["sha256"] for k, row in archives.items()), "source or solver changed")
    require(all(digest(plots/(k+".plot.json")) == row["sha256"] for k, row in chart_info.items()), "changed plot")
    summary = dict(maxNgspiceRelative=max(r["maxNgspiceRelative"] for r in cases),
                   ngspicePoints=sum(r["ngspicePoints"] for r in cases),
                   numericalAgreement=all(r["numericalAgreement"] for r in cases))
    report = dict(inputs=dict(inputs, kicad=source.PCB_HASH, verified=verified_sha256, terminal=terminal_sha256), models=archives,
                  board=dict(nets=len(data), lines=proof["diskLines"], counts=proof["sourceCounts"], independentReopen=True),
                  copperOrder=order[::2], planes={n: p.info for n, p in planes.items()}, rails=results,
                  frequenciesHz=pdn.FREQ.tolist(), programs=hashes, relativeTolerance=SPICE_TOLERANCE,
                  outputs={str(p.relative_to(out)): digest(p) for p in sorted(out.rglob("*")) if p.is_file()},
                  scikitRF=skrf.__version__, ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  summary=summary, productAcceptance=None, electricalBudgets=None, loadCurrentA=None, assumptions=[
                      "Each U9 supply pin drives its nearest verified U9 ground independently. No SATA load attribution.",
                      "One equipotential island per rail and L2 GND. VCC_3.3V layer 23 and spreading at antipads omitted.",
                      "DC fanout resistance at 1.724e-8 ohm m, 20 um inward hole wall assumed. No interconnect L or C.",
                      "Main case uses only contacted, matched YAGEO parts. Missing capacitors and VRMs are open.",
                      "idealBulkTrial adds only contacted GRM21BC80G107ME15L at ideal 100 uF, without ESR, ESL or bias.",
                      "Nominal curves replace all included parts in the respective case with ideal nameplate capacitors.",
                      "Linear complex Z interpolation. Each ngspice series RC is valid only at its single test frequency.",
                      "Peak pin pairs include ties within the relative numerical tolerance at the sampled maximum.",
                      "Assembly, bias, temperature, de-embedding, package, rated load and board measurements unknown.",
                  ])
    if plots is not None:
        report["plots"] = chart_info
        report["assumptions"].extend([
            "Y-SIM typical simulations. plotTrial adds C79-C84 by series ESR(f) and C(f). Its ZIP stays excluded.",
            "biasTrial applies linearly interpolated DC bias changes at nominal rail voltages only to ideal nameplate C.",
            "No bulk in these trials. The bias response is independent of the S1P and frequency models.",
        ])
    with (out/"report.json").open("x") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "models", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--plots", type=Path, help="Directory of the six reviewed <MPN>.plot.json files")
    parser.add_argument("--verified", type=Path)
    parser.add_argument("--verified-sha256")
    parser.add_argument("--terminal", type=Path)
    parser.add_argument("--terminal-sha256")
    parser.add_argument("--repour", type=Path, help="Follow the pinned terminal channel into its fill-only copy")
    summary = simulate(**vars(parser.parse_args()))
    print(json.dumps(summary))
    raise SystemExit(0 if summary["numericalAgreement"] else 1)
