"""Screen the HDI test ports under explicit additive model-error assumptions."""

import math

import numpy as np

from route_agent.integrations.lceda import joint, loop_model

from . import lceda_bias as bias
from .lceda_coupon_sim import require

QUANTITIES = ("equivalentOhm", "maxDelayPs", "peakOhm", "riseK")


def budget(values):
    require(isinstance(values, (list, tuple)) and len(values) == len(QUANTITIES)
            and all(type(v) in (float, int) and math.isfinite(v) and v > 0 for v in values),
            "expected four positive finite absolute model-error radii")
    return dict(additionalRadius=dict(zip(QUANTITIES, values, strict=True)), source="--robust",
                scope="Test-port stress scenario. No calibrated error bounds or product acceptance.",
                assumptions=["Transfer the absolute baseline S1P fit residual disk to the biased part at each sample.",
                             "Add observed numerical spreads and the largest propagated disk radius to the stated radii."])


def disk_radius(power, branch, source, hz, center, radius, expected):
    """Map a complex bypass impedance disk through the stub, rail tap and load path.

    For f(z)=(az+b)/(cz+d), |f(z+e)-f(z)| is bounded by
    |ad-bc| r / (|cz+d| (|cz+d|-|c|r)) if the disk excludes the pole.
    """
    tap = branch["tapIndex"]
    require(type(tap) is int and 0 <= tap <= len(power)
            and center.shape == radius.shape == expected.shape == hz.shape
            and np.isfinite(radius).all() and np.all(radius >= 0), "invalid bypass uncertainty")
    s = 2j*np.pi*hz
    rail = loop_model._input(power[tap:], s, source["source_ohm"]+s*source["source_h"])
    a, b, c, d = loop_model._cascade(power[:tap], s)
    a, c = a+b/rail, c+d/rail
    u, v, w, x = loop_model._cascade(branch["stub"], s)
    a, b, c, d = a*u+b*w, a*v+b*x, c*u+d*w, c*v+d*x
    den = c*center+d
    margin = abs(den)-abs(c)*radius
    require(np.all(margin > 0), "S1P uncertainty includes a network pole")
    require(np.allclose((a*center+b)/den, expected, rtol=1e-10, atol=0), "bypass transfer mismatch")
    bound = abs(a*d-b*c)*radius/(abs(den)*margin)
    require(np.isfinite(bound).all(), "invalid propagated S1P uncertainty")
    return bound


def s1p_trial(folder, power, branch, source, hz, expected, out):
    require(branch["bandHz"] == list(bias.BAND) == [hz[0], hz[-1]]
            and np.all(np.diff(hz) > 0), "incomplete S1P frequency band")
    measured, provenance = bias.cap.load(folder, hz)
    require(provenance == branch["source"] and measured.shape == hz.shape
            and np.isfinite(measured).all() and np.all(measured.real > 0), "changed S1P evidence")
    fit = bias.impedance(branch["baseline"], hz)
    radius = abs(fit-measured)
    bound = disk_radius(power, branch, source, hz, bias.impedance(branch, hz), radius, expected)
    np.savetxt(out/"s1p.csv", np.column_stack([hz, measured.real, measured.imag, radius, bound]),
               delimiter=",", header="Hz,S1P_R,S1P_X,baselineResidualOhm,loadRadiusOhm")
    return dict(samples=len(hz), maxRelativeZ=float(max(radius/abs(measured))),
                loadRadiusOhm=float(max(bound)), worstHz=float(hz[bound.argmax()]))


def intervals(center, numerical, trial, model, fast, supply):
    """Normalize the two-sided impedance constraint before taking the worst SI quantity."""
    extra = model["robust"]["additionalRadius"]
    require(center.keys() == numerical.keys() == extra.keys() == set(QUANTITIES), "missing robust quantity")
    budget(list(extra.values()))
    require(all(type(v) in (float, int) and math.isfinite(v) and v >= 0
                for v in (*center.values(), *numerical.values(), trial["loadRadiusOhm"])),
            "invalid robust evidence")
    radii = {k: extra[k]+numerical[k] for k in center}
    radii["peakOhm"] += trial["loadRadiusOhm"]
    target = fast["impedanceOhm"]
    limits = dict(equivalentOhm=target*model["impedanceTolerance"], maxDelayPs=fast["maxDelayPs"],
                  peakOhm=supply["rippleV"]/supply["stepA"], riseK=model["limitC"]-25)
    costs = dict(center, equivalentOhm=abs(center["equivalentOhm"]-target))
    spans = {k: [max(0., (x-radii[k])/limits[k]), (x+radii[k])/limits[k]] for k, x in costs.items()}
    normalized = dict(si=list(map(max, spans["equivalentOhm"], spans["maxDelayPs"])),
                      pdn=spans["peakOhm"], thermal=spans["riseK"])
    require(all(math.isfinite(x) and 0 <= x < y and math.isfinite(y) for x, y in normalized.values()),
            "unresolved robust interval")
    return dict(center=center, numericalSpread=numerical, s1p=trial, totalRadius=radii,
                limits=limits, normalized=normalized)


def nominal(decision):
    """Compare the very same completed plans with point estimates, without another search."""
    rows = {}
    for key, row in decision["evidence"].items():
        usage = row["evidence"]["utilization"]
        rows[key] = dict(inputDigest=row["inputDigest"], modelDigest=row["modelDigest"],
                         utilization=usage, **{k: [v, v] for k, v in usage.items()})
    return joint._feedback(rows, decision["inputDigests"], iterative=True, require_limits=True)


def interrupted(rows, rejected):
    """Keep the completed comparison separate from the unsolved candidate."""
    digests = {key: row["inputDigest"] for key, row in rows.items()}
    completed = joint._feedback(rows, digests, iterative=True, require_limits=True) if rows else None
    failures = dict(completed["rejected"]) if completed else {}
    failures[rejected["candidate"]] = ["referenceGap"]
    return dict(winner=None, reason="incomplete_reference", rejected=failures, unsolved=rejected,
                inputDigests=digests, evidence=rows, completedDecision=completed,
                hostAcceptance=None, productAcceptance=None)


def numerical_spread(channel, power, branch, source, sweep, hz, pdn, spice_grid, heat, center):
    """Recalculate the observables with the other mesh and discretization choices."""
    signal_hz = sweep["hz"]

    def delay(s21):
        return float(max(-np.unwrap(np.angle(s21))/(2*np.pi*signal_hz))*1e12)

    zs = [center["equivalentOhm"]]
    delays = [center["maxDelayPs"], delay(sweep["s21"])]
    peaks = [center["peakOhm"], max(abs(pdn[::2])), max(abs(spice_grid)),
             max(abs(sweep["z"][signal_hz <= hz[-1]]))]
    rises = [heat["analyticRiseK"], *(r["peakRiseK"] for r in heat["meshes"])]
    require(len(rises) == 3, "incomplete thermal meshes")
    for method in ("fdFine", "fdCoarse", "femCoarse"):
        def variant(path):
            return [dict(r, **r["alternateLC"][method]) if "layer" in r else r for r in path]

        sig = variant(channel)
        zs.append(math.sqrt(sum(r["inductanceH"] for r in sig)/sum(r["capacitanceF"] for r in sig)))
        delays.append(delay(loop_model.channel(sig, signal_hz, 50)[1]))
        alt = dict(branch, stub=variant(branch["stub"]))
        values = loop_model.impedance(variant(power), alt, hz, **source)
        require(np.isfinite(values).all() and np.min(values.real) > 0, "invalid alternate PDN sweep")
        peaks.append(max(abs(values)))
    groups = (zs, delays, peaks, rises)
    require(all(np.isfinite(group).all() for group in groups), "invalid numerical comparison")
    return {k: float(max(group)-min(group)) for k, group in zip(QUANTITIES, groups, strict=True)}
