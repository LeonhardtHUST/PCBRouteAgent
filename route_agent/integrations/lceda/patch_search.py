"""Offline blind-via patch extents and diagnostic ranking of matched SI sweeps."""
from collections import Counter
from copy import deepcopy
from itertools import combinations, product
from math import fsum, inf, isfinite, nextafter, prod
from re import fullmatch

import numpy as np
from shapely import LineString, Polygon, union_all

from .constraints import _point
from .electrical import _positive
from .joint import input_digest
from .reference_patch import _windows, apply_lines
from .via_loop import ReferenceGap, projection


def _added_area(plan, geometry, added):
    """Incremental GND union in mm², with polygonal round caps and overlapping rows."""
    def strip(r):
        return LineString([_point(r[k]) for k in ("start", "end")]).buffer(r["width"] * 5e5)

    area = 0.
    for layer in {r["layer"] for r in added}:
        # The proposal clearance checks already exclude all pads and barrels.
        old = [strip(r) for r in geometry["lines"] if r["layer"] == layer and r["net"] == "GND"]
        old.extend(Polygon(r["points_nm"], r.get("holes_nm", ())) for r in geometry.get("zones", [])
                   if r["layer"] == layer and r["net"] == "GND")
        old.extend(LineString([(r["x"+i]*25400, -r["y"+i]*25400) for i in "12"]).buffer(r["width"]*12700)
                   for r in plan["lines"] if r["layer"] == layer and r["net"] == "GND")
        new = union_all([strip(r) for r in added if r["layer"] == layer])
        area += new.difference(union_all(old)).area
    return area / 1e12


def extents(plan, geometry, net, *, aperture_mm, max_candidates=16, edge_in=False):
    """Enumerate whole windows or nested bands of rows around each blind via."""
    if type(max_candidates) is not int or not 1 <= max_candidates <= 64:
        raise ValueError("invalid candidate budget")
    before, windows = _windows(plan, geometry, net, aperture_mm=aperture_mm)
    # Distances are in board nm. Tied rows enter together, in the original raster order.
    offsets = {key: [abs(round(-r["y1"]*25400) - key[1][1]) for r in rows]
               for key, rows in windows.items()}
    bands = {key: sorted(set(distances), reverse=True) if edge_in else [min(distances)] for key, distances in offsets.items()}
    if prod(1+len(options) for options in bands.values()) > max_candidates:
        raise ValueError("window combinations exceed candidate budget")
    counts = Counter(key[2] for key in windows)
    names = {key: key[2] if counts[key[2]] == 1 else f"{key[2]}{i}" for i, key in enumerate(windows, 1)}
    original = input_digest(plan, geometry)
    budget = geometry["electricalIntent"]["nets"][net].get("maxDelayPs")
    result = {}
    total = sum(map(len, windows.values()))
    subsets = (keys for count in range(len(windows)+1) for keys in combinations(windows, count))
    for keys in subsets:
        for limits in product(*(bands[k] for k in keys)):
            lines, parts = [], []
            for key, limit in zip(keys, limits, strict=True):
                rows = [r.copy() for r, d in zip(windows[key], offsets[key], strict=True) if d >= limit]
                lines.extend(rows)
                parts.append(names[key] if limit == bands[key][-1] else f"{names[key]}:{len(rows)}")
            name = "none" if not keys else "all" if len(lines) == total else "+".join(parts)
            revised = apply_lines(geometry, lines)
            try:
                after = projection(plan, revised, net, aperture_mm=aperture_mm)
            except ReferenceGap:
                # A partial fill can detach a gap from its via. Never send that shape to a solver.
                if all(limit == bands[k][-1] for k, limit in zip(keys, limits, strict=True)):
                    raise
                continue
            result[name] = dict(
                unit="mil", net=net, apertureMm=aperture_mm, maxDelayPs=budget, applied=False, simulation=False,
                originalInputDigest=original, inputDigest=input_digest(plan, revised),
                windows=[dict(layer=layer, signalNm=list(site), side=side) for layer, site, side in keys],
                lines=lines, before=deepcopy(before), after=after,
                addedLengthMm=fsum(r["x2"] - r["x1"] for r in lines) * .0254,
                addedAreaMm2=_added_area(plan, geometry, revised["lines"][len(geometry["lines"]):]),
                uncoveredAreaMm2=fsum(r["uncoveredAreaMm2"] for r in after),
                uncoveredAxisMm=fsum(r["uncoveredAxisMm"] for r in after))
    return result


def _transmission(samples, key):
    pairs = [r[key] for r in samples]
    if any(type(p) is not list or len(p) != 2 or any(type(v) not in (int, float) or not isfinite(v) for v in p)
           for p in pairs):
        raise ValueError("invalid transmission samples")
    return [complex(*p) for p in pairs]


def _phase_delay(samples):
    hz = [r["frequencyHz"] for r in samples]
    if len(hz) < 2 or not all(map(_positive, hz)) or hz != sorted(set(hz)):
        raise ValueError("invalid frequencies")
    s21 = _transmission(samples, "s21")
    if not all(s21):
        raise ValueError("invalid S21")
    phase = np.unwrap(np.angle(s21))
    delay = -phase / (2*np.pi*np.asarray(hz)) * 1e12
    if not np.isfinite(delay).all() or min(delay) <= 0:
        raise ValueError("unresolved phase delay")
    return hz, delay


def _grid(summary, mesh):
    first, second = summary[mesh]["drives"]
    for i, drive in enumerate((first, second), 1):
        size = drive["size"]
        if (len(size) != 3 or any(type(x) is not int or x <= 0 for x in size)
                or drive["cells"] != prod(size) or not _positive(drive["timestepS"])):
            raise ValueError("invalid mesh")
        for key in ("geometry.xml", "port_ut_1", "port_ut_2", "port_it_1", "port_it_2"):
            if not fullmatch("[a-f0-9]{64}", summary["rawSha256"][f"{mesh}-{i}/{key}"]):
                raise ValueError("missing port evidence")
    grid = (first["cells"], first["size"], first["timestepS"])
    if grid != (second["cells"], second["size"], second["timestepS"]):
        raise ValueError("drive mesh mismatch")
    return grid


def _sweep(summary):
    """Check the comparison scope of a caller-pinned HDI openEMS summary."""
    meshes = ["coarse", "fine"] + (["laser"] if "laser" in summary else [])
    diagnostics = summary["diagnostics"]
    ports, pulse = summary["ports"], summary["pulseHz"]
    if (summary["status"] != "HOLD" or summary["productAcceptance"] is not None
            or not fullmatch("[a-f0-9]{64}", summary["reportSha256"])
            or type(ports) is not list or len(ports) != 2 or ports[0] == ports[1]
            or any(type(p) is not str or not p.strip() for p in ports)
            or not _positive(pulse["center"]) or not _positive(pulse["cutoff"])
            or not summary["assumptions"] or not _positive(summary["maxSteps"])
            or ("laser" in summary and not _positive(summary["laserMaxSteps"]))
            or type(summary["refinements"]) is not int or summary["refinements"] != len(meshes) - 1
            or any(type(diagnostics[k]) is not bool for k in ("energyDecayed", "sampledPassive"))):
        raise ValueError("incomplete model")
    delays, grids = {}, []
    band = None
    for mesh in meshes:
        data = summary[mesh]
        hz, delays[mesh] = _phase_delay(data["samples"])
        if band is not None and hz != band:
            raise ValueError("different frequency grids")
        band = hz
        grid = _grid(summary, mesh)
        if grids and grid[0] <= grids[-1][0]:
            raise ValueError("invalid mesh refinement")
        grids.append(grid)
    scope = (summary["reportSha256"], ports, pulse, summary["assumptions"], summary["maxSteps"],
             summary.get("laserMaxSteps"), grids, band)
    return scope, delays


def _additional_mesh(base, refined):
    """A local refinement may veto a common-grid finalist, never replace a shorter sweep."""
    scope, delays = _sweep(refined)
    if "laser" in base or "laser" not in refined or any(
            refined[key] != base[key] for key in ("inputDigest", "reportSha256", "pulseHz", "ports", "maxSteps")):
        raise ValueError("unrelated laser sweep")
    for mesh in ("coarse", "fine"):
        if any(refined[mesh][k] != base[mesh][k] for k in ("samples", "drives")):
            raise ValueError("changed reference sweeps")
    if not base["rawSha256"].items() <= refined["rawSha256"].items():
        raise ValueError("changed reference probes")
    return scope, delays["laser"]


def _pulse_delays(reference, check, band):
    """Match independently replayed bipolar records, allowing partial mesh coverage."""
    if (check["status"] != "HOLD" or check["productAcceptance"] is not None
            or check["excitation"] != "bipolar" or check["pulseHz"] != dict(center=1.9e9, max=1.9e9)
            or any(check[k] != reference[k] for k in ("inputDigest", "reportSha256", "ports", "assumptions"))
            or any(type(check["diagnostics"][k]) is not bool for k in ("energyDecayed", "sampledPassive"))):
        raise ValueError("unrelated pulse check")
    delays = {}
    for mesh in ("coarse", "fine", "laser"):
        if mesh not in check:
            continue
        samples = check[mesh]["samples"]
        hz, delays[mesh] = _phase_delay(samples)
        if not all(_transmission(samples, "s12")) or hz != band or _grid(check, mesh) != _grid(reference, mesh):
            raise ValueError("different pulse grid")
        strides = [d["sampleStride"] for study in (reference, check) for d in study[mesh]["drives"]]
        if any(type(x) is not int or x <= 0 or x != strides[0] for x in strides):
            raise ValueError("different probe sampling")
    return delays


def _window_peak(record, band, cutoff):
    if (type(record) is not dict or not _positive(record.get("cutoffS"))
            or (cutoff is not None and record["cutoffS"] != cutoff)):
        raise ValueError("invalid common window cutoff")
    traces = record.get("delaysPs")
    if type(traces) is not dict or traces.keys() != {"gaussian", "bipolar"}:
        raise ValueError("invalid common window pulses")
    peaks = []
    meshes = ("coarse", "fine", "laser")
    for pulse in ("gaussian", "bipolar"):
        if type(traces[pulse]) is not dict or traces[pulse].keys() != set(meshes):
            raise ValueError("invalid common window meshes")
        for mesh in meshes:
            trace = traces[pulse][mesh]
            if type(trace) is not list or len(trace) != len(band) or not all(map(_positive, trace)):
                raise ValueError("invalid common window phase delays")
            peak = max(trace)
            peaks.append((peak, pulse, mesh, band[trace.index(peak)]))
    return max(peaks, key=lambda p: p[0])


def _choices(feasible):
    best = min(feasible.values(), default=None)
    return [name for name, score in feasible.items() if score == best]


def rank(candidates, summaries, *, max_delay_ps, refinements=None, pulse_checks=None, common_window=None):
    """Rank fresh extents using caller-verified summaries. No solver or host actions.

    The reference is the zero-addition sweep. Among comparable in-budget cases,
    minimize the remaining area then axis gap. When pulse_checks is supplied, every
    candidate and mesh also needs a replayed bipolar sweep. Partial records may
    reveal violations but cannot establish a winner. The optional common_window
    replay requires both pulses on all three meshes at one cutoff. It may only
    disqualify candidates. No numerical error bound is implied.
    """
    if not _positive(max_delay_ps) or "none" not in candidates or summaries.keys() - candidates.keys():
        raise ValueError("invalid delay budget or candidate set")
    if refinements is None:
        refinements = {}
    if refinements.keys() - summaries.keys():
        raise ValueError("refinement without a baseline")
    if pulse_checks is not None and pulse_checks.keys() - candidates.keys():
        raise ValueError("pulse check for unknown candidate")
    # Allow one representable step for round-off when inverting phase at the limit.
    delay_limit = nextafter(max_delay_ps, inf)
    base = candidates["none"]
    rows, scopes = {}, {}
    for name, candidate in candidates.items():
        if (candidate["originalInputDigest"] != base["inputDigest"] or candidate["net"] != base["net"]
                or candidate["apertureMm"] != base["apertureMm"]
                or candidate["maxDelayPs"] != base["maxDelayPs"]
                or candidate["maxDelayPs"] not in (None, max_delay_ps)):
            raise ValueError("changed board, net, window or delay budget")
        reasons = []
        row = rows[name] = dict(candidate, meshDelayPs={}, worstDelayPs=None, withinBudget=None, reasons=reasons)
        if candidate["maxDelayPs"] is None:
            reasons.append("missing_delay_budget")
        if name not in summaries:
            reasons.append("missing_summary")
            continue
        summary = summaries[name]
        if type(summary) is not dict or summary.get("inputDigest") != candidate["inputDigest"]:
            reasons.append("input_digest_mismatch")
            continue
        try:
            scope, delays = _sweep(summary)
            if name in refinements:
                refined_scope, delays["laser"] = _additional_mesh(summary, refinements[name])
                if common_window is not None:
                    scope = refined_scope
            scopes[name] = scope
        except (KeyError, TypeError, ValueError, OverflowError):
            reasons.append("invalid_sweep")
            continue
        maxima = {level: float(trace.max()) for level, trace in delays.items()}
        limiting = max(maxima, key=maxima.get)
        worst = maxima[limiting]
        # A smaller complex S-matrix change does not imply a smaller phase-delay change.
        levels = list(delays)
        deltas = [float(np.max(abs(delays[b]-delays[a]))) for a, b in zip(levels, levels[1:])]
        row.update(meshDelayPs=maxima, worstDelayPs=worst, refinements=len(deltas),
                   limitingMesh=limiting, limitingFrequencyHz=scope[-1][int(np.argmax(delays[limiting]))],
                   successiveDelayDeltaPs=deltas)
        if len(deltas) == 2 and deltas[1] >= deltas[0] and deltas[1] > 0:
            reasons.append("delay_delta_not_decreasing")
        reference = refinements.get(name, summary)
        converged = reference["diagnostics"].get("convergenceEstablished") is True
        checks = [s["diagnostics"] for s in (summary, refinements.get(name)) if s is not None]
        if pulse_checks is not None:
            pulse = pulse_checks.get(name)
            traces = {}
            if pulse is None:
                reasons.append("missing_pulse_check")
            else:
                try:
                    traces = _pulse_delays(reference, pulse, scope[-1])
                    checks.append(pulse["diagnostics"])
                    converged = converged and pulse["diagnostics"].get("convergenceEstablished") is True
                except (KeyError, TypeError, ValueError, OverflowError):
                    reasons.append("invalid_pulse_check")
            missing = [mesh for mesh in levels if mesh not in traces]
            if missing:
                reasons.append("missing_pulse_mesh")
            row.update(pulseMeshDelayPs={k: float(v.max()) for k, v in traces.items()},
                       pulseShiftPs={k: float(np.max(abs(v-delays[k]))) for k, v in traces.items()},
                       missingPulseMeshes=missing, limitingPulseHz=summary["pulseHz"])
            if not missing:
                shifts = [float(np.max(abs(traces[b]-traces[a]))) for a, b in zip(levels, levels[1:])]
                row["pulseSuccessiveDelayDeltaPs"] = shifts
                if len(shifts) == 2 and shifts[1] >= shifts[0] and shifts[1] > 0:
                    reasons.append("pulse_delay_delta_not_decreasing")
            for mesh, trace in traces.items():
                if row["pulseMeshDelayPs"][mesh] > worst:
                    worst = row["pulseMeshDelayPs"][mesh]
                    row.update(worstDelayPs=worst, limitingMesh=mesh, limitingPulseHz=pulse["pulseHz"],
                               limitingFrequencyHz=scope[-1][int(np.argmax(trace))])
        if candidate["maxDelayPs"] is not None and worst > delay_limit:
            reasons.append("delay_exceeded")
        if not all(d["energyDecayed"] for d in checks):
            reasons.append("energy_not_decayed")
        if not all(d["sampledPassive"] for d in checks):
            reasons.append("sampled_passivity_unconfirmed")
        if not converged:
            reasons.append("convergence_unverified")
    feasible = {}
    for name, scope in scopes.items():
        row = rows[name]
        if scope != scopes.get("none"):
            row["reasons"].append("incomparable_sweep")
        elif row["maxDelayPs"] is not None:
            if pulse_checks is not None and row["missingPulseMeshes"] and "delay_exceeded" not in row["reasons"]:
                continue
            row["withinBudget"] = "delay_exceeded" not in row["reasons"]
            if row["withinBudget"]:
                # Compare at the board's nm grid. Mirrored regions can differ by a floating-point ulp.
                feasible[name] = (round(row["uncoveredAreaMm2"] * 1e12), round(row["uncoveredAxisMm"] * 1e6),
                                  round(row["addedAreaMm2"] * 1e12), round(row["addedLengthMm"] * 1e6))
    choices = _choices(feasible)
    complete = all(row["withinBudget"] is not None for row in rows.values())
    extra = {}
    if pulse_checks is not None:
        extra["pulseComparisonComplete"] = all(row.get("missingPulseMeshes") == [] and "incomparable_sweep" not in row["reasons"]
                                               for row in rows.values())
        complete = complete and extra["pulseComparisonComplete"]
    if common_window is not None:
        if (type(common_window) is not dict or common_window.keys() != rows.keys()
                or not extra.get("pulseComparisonComplete") or any("laser" not in row["meshDelayPs"] for row in rows.values())):
            raise ValueError("common window requires all candidates and complete three-mesh pulse checks")
        cutoff = None
        extra["fullWindowDiagnosticChoices"] = choices
        for name, row in rows.items():
            peak, pulse, mesh, frequency = _window_peak(common_window[name], scopes[name][-1], cutoff)
            cutoff = common_window[name]["cutoffS"]
            full = row["worstDelayPs"]
            veto = row["withinBudget"] is True and peak > delay_limit
            row.update(fullWindowWorstDelayPs=full, commonWindowWorstDelayPs=peak, commonWindowVeto=veto,
                       limitingWindow="common" if peak > full else "full")
            if peak > full:
                source = summaries if pulse == "gaussian" else pulse_checks
                row.update(worstDelayPs=peak, limitingMesh=mesh, limitingPulseHz=source[name]["pulseHz"],
                           limitingFrequencyHz=frequency)
            if veto:
                row["withinBudget"] = False
                row["reasons"].append("delay_exceeded")
                del feasible[name]
        choices = _choices(feasible)
        extra.update(commonWindowCutoffS=cutoff, commonWindowChangedChoices=choices != extra["fullWindowDiagnosticChoices"])
    return dict(status="HOLD", productAcceptance=None, maxDelayPs=max_delay_ps, candidates=rows, **extra,
                comparisonComplete=complete, diagnosticChoices=choices,
                diagnosticRecommendation=choices[0] if complete and len(choices) == 1 else None)
