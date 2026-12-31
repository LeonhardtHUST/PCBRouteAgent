"""Local self-coupling sensitivity of a verified eight-segment terminal fold.

Use the benchmark Python and the trusted SHA-256 from lceda_terminal_feedback
verify. The channel report binds protected copper. No full channel is solved.
"""

import argparse
import json
import math
from pathlib import Path

import numpy as np
from shapely import LineString

from route_agent.integrations.lceda.transition import _point, _positive

from . import lceda_terminal_feedback as terminal
from . import lceda_transition_channel as channel
from .lceda_coupon_sim import require, series_shunt
from .lceda_native_transition import encode, read, sha
from .lceda_transition_channel import MIL


def _dimensions(lines):
    """Project lines 3 and 7 onto the outward arm, in traversal order."""
    require(len(lines) == 8, "expected eight terminal lines")
    first = lines[0]
    net, layer, width = first["net"], first["layer"], first["width"]
    require(isinstance(net, str) and net and type(layer) is int and layer in range(15, 47)
            and _positive(width), "invalid inner conductor")
    points = []
    for row in lines:
        a, b = [_point((row["x"+i], row["y"+i])) for i in ("1", "2")]
        require(type(row["layer"]) is int and _positive(row["width"])
                and (row["net"], row["layer"], row["width"]) == (net, layer, width)
                and a != b and (not points or a == points[-1]), "changed or disconnected fold")
        if not points:
            points.append(a)
        points.append(b)
    path = LineString(points)
    a, b, c, d = [complex(*points[i]) for i in (2, 3, 6, 7)]
    unit = (b-a)/abs(b-a)
    start, end = (c-a)*unit.conjugate(), (d-a)*unit.conjugate()
    lo, hi = max(0., end.real), min(abs(b-a), start.real)
    pitch = abs(start.imag)
    require(path.is_simple and not path.is_closed and (a.real == b.real or a.imag == b.imag)
            and start.imag == end.imag and hi > lo and pitch > width, "expected separated opposing arms")
    # Any unmatched length on the bend side belongs to the isolated closure.
    bridge = LineString(points[3:7]).length + (abs(b-a)-hi) + (start.real-hi)
    span = (hi-lo)*MIL
    ports = [a+unit*lo, d+unit*(lo-end.real)]
    return dict(net=net, layer=layer, widthMil=width, pitchMil=pitch, gapMil=pitch-width,
                overlapMm=span, closureMm=bridge*MIL, modelledMm=2*span+bridge*MIL,
                portsMil=[[p.real, p.imag] for p in ports])


def _close(arms, bridge):
    """Connect the far ports of A1,A2,B1,B2 through the isolated bend."""
    far = np.linalg.solve(np.eye(2)-arms[:, 1::2, 1::2] @ bridge, arms[:, 1::2, ::2])
    return arms[:, ::2, ::2] + arms[:, ::2, 1::2] @ bridge @ far


def _response(pair, single, profile, shape, freq):
    from skrf.frequency import Frequency
    from skrf.network import Network, connect

    def params(modes):
        return np.array([[series_shunt(profile, m, f) for m in modes] for f in freq]).transpose(2, 0, 1)

    z, y = params([single])

    def line(mm):
        return np.array([channel.lceda_coupon_sim.channel(a[0], b[0], mm*.001, 50.).reshape(2, 2)
                         for a, b in zip(z, y, strict=True)])

    def arms(modes):
        runs = [("arms", (0, 1), shape["overlapMm"])]
        return channel.si._cascade(runs, {"arms": params(modes)}, len(freq))

    coupled, bridge, isolated = arms(pair), line(shape["closureMm"]), line(shape["modelledMm"])
    folded = _close(coupled, bridge)
    control = _close(arms([single, single]), bridge)
    order = [0, 2, 1, 3]
    f = Frequency.from_f(freq, unit="hz")
    network = Network(frequency=f, z0=50., s=coupled[:, order, :][:, :, order])
    check = connect(network, 2, Network(frequency=f, z0=50., s=bridge), 0, num=2).s
    matrices = (coupled, bridge, folded, control, isolated, check)
    require(all(np.isfinite(s).all() for s in matrices)
            and np.all(abs(folded[:, 1, 0]) > 0) and np.all(abs(isolated[:, 1, 0]) > 0), "undefined fold response")
    singular = max(float(np.linalg.svd(s, compute_uv=False).max()) for s in matrices)
    reciprocal = max(float(abs(s-s.swapaxes(1, 2)).max()) for s in matrices)
    ideal = float(abs(control-isolated).max())
    error = float(abs(check-folded).max())
    require(ideal < 1e-10 and error < 1e-10, "inconsistent fold closure")
    require(singular <= 1.000001 and reciprocal < 1e-8, "active or nonreciprocal fold")
    delay = -np.angle(folded[:, 1, 0]/isolated[:, 1, 0])*1e12/(2*np.pi*freq)
    changes = abs(folded-isolated).max(axis=(1, 2))
    odd, even = pair
    return dict(odd=odd, even=even, isolated=single,
                kC=(odd["C_F_m"]-even["C_F_m"])/(odd["C_F_m"]+even["C_F_m"]),
                kL=(even["L_H_m"]-odd["L_H_m"])/(even["L_H_m"]+odd["L_H_m"]),
                selfDelayCorrectionPs=delay.tolist(), maxDeltaS=float(changes.max()), maxDeltaSHz=float(freq[changes.argmax()]),
                checks=dict(uncoupledMaxDeltaS=ideal, skrfMaxDeltaS=error, maxSingular=singular,
                            maxReciprocity=reciprocal))


def solve(lines, profile, frequencies):
    """Use eight ordered, verified LINEs in mil, an inner stripline profile and increasing Hz."""
    shape = _dimensions(lines)
    freq = np.asarray(frequencies, dtype=float)
    require(freq.ndim == 1 and len(freq) and np.all(np.isfinite(freq) & (freq > 0))
            and np.all(np.diff(freq) > 0), "invalid fold frequencies")
    require(profile and all(_positive(profile.get(k)) for k in
                            ("height_mm", "upper_mm", "thickness_mm", "ground_mm", "dk", "upper_dk", "rho"))
            and all(type(profile.get(k)) in (float, int) and 0 <= profile[k] < math.inf for k in ("df", "mask_df")),
            "missing or invalid stripline profile")
    p = dict(profile, width_mm=shape["widthMil"]*MIL)
    results, fields = {}, {}
    mesh = 0.
    for method, solver in (("fem", channel.fields.strip_fem), ("fd", channel.fields.strip_fd)):
        grids = []
        for fine in (False, True):
            pair = channel.strip(p["width_mm"], shape["pitchMil"]*MIL, p["height_mm"], p["upper_mm"],
                                 p["thickness_mm"], p["dk"], p["upper_dk"], method, fine)
            single = channel.fields.strip(p, p["width_mm"], solver, fine)
            grids.append([*pair, single])
            response = _response(pair, single, p, shape, freq)
            if not fine:
                coarse = np.array(response["selfDelayCorrectionPs"])
        fields[method] = grids[-1]
        mesh = max(mesh, channel.si._relative(*grids))
        response["checks"]["meshDelayChangePs"] = float(abs(coarse-response["selfDelayCorrectionPs"]).max())
        results[method] = response
    error = channel.si._relative(fields["fd"], fields["fem"])
    require(mesh <= .03 and error <= .05, "unresolved folded stripline fields")
    difference = np.array(results["fd"]["selfDelayCorrectionPs"])-results["fem"]["selfDelayCorrectionPs"]
    return dict(geometry=shape, frequenciesHz=freq.tolist(), profile=profile, portOhm=50., **results,
                checks=dict(meshChange=mesh, fieldRelative=error, maxDelayDifferencePs=float(abs(difference).max())),
                productAcceptance=None, electricalBudgets=None, devicePorts=None, finishedStack=None,
                assumptions=["Local two-port between the opposed arms at their common near plane, in path order.",
                             "Only the common span is coupled. The bridge is uniform isolated line, without bend parasitics.",
                             "Principal S21 phase delay change versus equal isolated length, not full channel skew.",
                             "Smooth copper and continuous planes. No mate, via, device or capacitor at any frequency."])


def simulate(root, decision, channel_path, channel_sha256):
    """Bind the terminal verification report, frozen request, saved copper and independent reopen."""
    report = json.loads(channel.device.source.frozen(channel_path, channel_sha256))
    parent, request = report["parent"], report["request"]
    q, selection = terminal._bound(decision, request, parent, report["verified"])
    saved, raw = read(root)
    pcb = parent["pcb"]
    require(report["inputs"] == dict(board=sha(saved), snapshot=sha(raw), pcb=pcb)
            and selection["terminal"]["nets"] == channel.FAR and report["productAcceptance"] is None,
            "changed terminal input")
    ids = terminal.feedback._verified_lines(root, q, request, saved, parent)
    require(ids == set(report["lineIds"]) and len(report["lineIds"]) == 8, "changed added IDs")

    def records(text):
        key, docs = channel.geometry.documents(text, pcb_only=True)
        require(key == pcb, "changed PCB")
        board = docs[key]
        rows = [board["LINE", i] for i in report["lineIds"]]
        require(all(r["locked"] is False for r in rows), "unexpected locked fold")
        return channel.geometry.keyed(board, "LAYER_PHYS"), [
            dict(net=r["netName"], layer=r["layerId"], width=r["width"],
                 x1=r["startX"], y1=r["startY"], x2=r["endX"], y2=r["endY"]) for r in rows]

    stack, lines = records(saved.decode())
    exported, reopened = records(json.loads(raw)["source"])
    planned = q["plan"]["lines"]
    projected = report["projected"]
    require(type(projected) is bool and len(planned) == 8
            and lines == (terminal.editor_lines(planned) if projected else planned)
            and reopened in (lines, terminal.editor_lines(lines)), "changed terminal projection or path order")
    order = channel.geometry.stackup(stack, exported)
    layer = lines[0]["layer"]
    copper = order[::2]
    require(lines[0]["net"] == channel.FAR[1] and layer == 27 and order == report["layerOrder"]
            and len(copper) == 20 and copper[copper.index(layer)-1:copper.index(layer)+2] == [26, 27, 28],
            "changed terminal net or stack")
    profile = channel.fields.section(stack, order, layer)
    require(profile and profile == report["profiles"][str(layer)], "changed stripline profile")
    shape = _dimensions(lines)
    measured = report["geometry"]
    require(math.isclose(shape["overlapMm"], measured["opposedOverlapMil"]*MIL, abs_tol=1e-12)
            and math.isclose(shape["gapMil"], measured["minArmGapMil"], abs_tol=1e-10)
            and measured["referenceMarginMil"] >= 0, "changed arm projection or reference")
    freq = np.asarray(report["frequenciesHz"])
    require(np.all(np.diff(freq) > 0) and np.isin(terminal.FREQ, freq).all(), "unexpected channel frequencies")
    result = solve(lines, profile, np.union1d(freq, channel.si.FREQUENCIES))
    require(read(root) == (saved, raw) and channel.digest(channel_path) == channel_sha256, "changed terminal evidence")
    return dict(result, inputs=report["inputs"], channel=channel_sha256, request=request, lineIds=report["lineIds"],
                projected=projected, channelSamples=len(freq), localOnlyHz=np.setdiff1d(channel.si.FREQUENCIES, freq).tolist())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "decision", "channel", "out"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--channel-sha256", required=True)
    args = parser.parse_args()
    content = encode(simulate(args.root, args.decision, args.channel, args.channel_sha256))
    with args.out.open("xb") as stream:
        stream.write(content)
    print(sha(content))
