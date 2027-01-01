"""Offline blind-via patch extents and diagnostic ranking of matched SI sweeps."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
from math import fsum, inf, isfinite, nextafter, prod
from re import fullmatch

import numpy as np
from shapely import LineString, Polygon, union_all

from .constraints import _point
from .electrical import _positive
from .joint import input_digest
from .reference_patch import _windows, apply_lines
from .via_loop import projection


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


def extents(plan, geometry, net, *, aperture_mm, max_candidates=16):
    """Enumerate whole-window subsets on a verified board, or reject an insufficient budget."""
    if type(max_candidates) is not int or not 1 <= max_candidates <= 64:
        raise ValueError("invalid candidate budget")
    before, windows = _windows(plan, geometry, net, aperture_mm=aperture_mm)
    if 2 ** len(windows) > max_candidates:
        raise ValueError("window combinations exceed candidate budget")
    counts = Counter(key[2] for key in windows)
    names = {key: key[2] if counts[key[2]] == 1 else f"{key[2]}{i}" for i, key in enumerate(windows, 1)}
    original = input_digest(plan, geometry)
    budget = geometry["electricalIntent"]["nets"][net].get("maxDelayPs")
    result = {}
    for count in range(len(windows) + 1):
        for keys in combinations(windows, count):
            name = "none" if not keys else "all" if count == len(windows) else "+".join(names[k] for k in keys)
            lines = [r.copy() for k in keys for r in windows[k]]
            revised = apply_lines(geometry, lines)
            after = projection(plan, revised, net, aperture_mm=aperture_mm)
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


def _phase_delay(samples):
    hz = [r["frequencyHz"] for r in samples]
    if len(hz) < 2 or not all(map(_positive, hz)) or hz != sorted(set(hz)):
        raise ValueError("invalid frequencies")
    pairs = [r["s21"] for r in samples]
    if any(type(p) is not list or len(p) != 2 or not any(p) or any(type(v) not in (int, float) or not isfinite(v) for v in p)
           for p in pairs):
        raise ValueError("invalid S21")
    phase = np.unwrap(np.angle([complex(*p) for p in pairs]))
    delay = -phase / (2*np.pi*np.asarray(hz)) * 1e12
    if not np.isfinite(delay).all() or min(delay) <= 0:
        raise ValueError("unresolved phase delay")
    return hz, delay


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
        first, second = data["drives"]
        grid = (first["cells"], first["size"], first["timestepS"])
        if (grid != (second["cells"], second["size"], second["timestepS"])
                or len(grid[1]) != 3 or any(type(x) is not int or x <= 0 for x in grid[1])
                or grid[0] != prod(grid[1]) or not _positive(grid[2]) or (grids and grid[0] <= grids[-1][0])):
            raise ValueError("invalid mesh refinement")
        grids.append(grid)
        for i in (1, 2):
            for key in ("geometry.xml", "port_ut_1", "port_ut_2", "port_it_1", "port_it_2"):
                if not fullmatch("[a-f0-9]{64}", summary["rawSha256"][f"{mesh}-{i}/{key}"]):
                    raise ValueError("missing port evidence")
    scope = (summary["reportSha256"], ports, pulse, summary["assumptions"], summary["maxSteps"],
             summary.get("laserMaxSteps"), grids, band)
    return scope, delays


def _additional_mesh(base, refined):
    """A local refinement may veto a common-grid finalist, never replace a shorter sweep."""
    _, delays = _sweep(refined)
    if "laser" in base or "laser" not in refined or any(
            refined[key] != base[key] for key in ("inputDigest", "reportSha256", "pulseHz", "ports", "maxSteps")):
        raise ValueError("unrelated laser sweep")
    for mesh in ("coarse", "fine"):
        if any(refined[mesh][k] != base[mesh][k] for k in ("samples", "drives")):
            raise ValueError("changed reference sweeps")
    if not base["rawSha256"].items() <= refined["rawSha256"].items():
        raise ValueError("changed reference probes")
    return delays["laser"]


def rank(candidates, summaries, *, max_delay_ps, refinements=None):
    """Rank fresh extents using caller-verified summaries. No solver or host actions.

    The reference is the zero-addition sweep. Among comparable in-budget cases,
    minimize the remaining area then axis gap. No numerical error bound is implied.
    """
    if not _positive(max_delay_ps) or "none" not in candidates or summaries.keys() - candidates.keys():
        raise ValueError("invalid delay budget or candidate set")
    if refinements is None:
        refinements = {}
    if refinements.keys() - summaries.keys():
        raise ValueError("refinement without a baseline")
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
                delays["laser"] = _additional_mesh(summary, refinements[name])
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
        # One representable step covers round-off when inverting the phase at the limit.
        if candidate["maxDelayPs"] is not None and worst > nextafter(max_delay_ps, inf):
            reasons.append("delay_exceeded")
        checks = [s["diagnostics"] for s in (summary, refinements.get(name)) if s is not None]
        if not all(d["energyDecayed"] for d in checks):
            reasons.append("energy_not_decayed")
        if not all(d["sampledPassive"] for d in checks):
            reasons.append("sampled_passivity_unconfirmed")
        if refinements.get(name, summary)["diagnostics"].get("convergenceEstablished") is not True:
            reasons.append("convergence_unverified")
    feasible = {}
    for name, scope in scopes.items():
        row = rows[name]
        if scope != scopes.get("none"):
            row["reasons"].append("incomparable_sweep")
        elif row["maxDelayPs"] is not None:
            row["withinBudget"] = "delay_exceeded" not in row["reasons"]
            if row["withinBudget"]:
                # Compare at the board's nm grid. Mirrored regions can differ by a floating-point ulp.
                feasible[name] = (round(row["uncoveredAreaMm2"] * 1e12), round(row["uncoveredAxisMm"] * 1e6),
                                  round(row["addedAreaMm2"] * 1e12), round(row["addedLengthMm"] * 1e6))
    best = min(feasible.values(), default=None)
    choices = [name for name, score in feasible.items() if score == best]
    complete = all(row["withinBudget"] is not None for row in rows.values())
    return dict(status="HOLD", productAcceptance=None, maxDelayPs=max_delay_ps, candidates=rows,
                comparisonComplete=complete, diagnosticChoices=choices,
                diagnosticRecommendation=choices[0] if complete and len(choices) == 1 else None)
