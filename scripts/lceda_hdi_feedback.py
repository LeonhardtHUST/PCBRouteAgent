"""Replan a frozen HDI coupon with explicit via, ground, MLCC and thermal trials."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from route_agent.integrations.lceda import joint, loop_model, multi, planning, via_loop

from . import lceda_bias as bias
from . import lceda_coupon_sim as sim
from . import lceda_coupon_thermal as thermal
from . import lceda_hdi_robust as robust
from . import lceda_ladder, lceda_microstrip
from . import lceda_loop_spice as spice
from .lceda_coupon_sim import digest, read, require

SIGNAL = ("LED_X", (("R1", "2"), ("D2", "1")))
RAIL = ("V_LED", (("R1", "1"), ("D1", "2"), ("C1", "1")))
SOURCE = dict(source_ohm=.01, source_h=1e-9)


def trace(row, length, geometry, spec, rho, *, alternatives=False):
    """Nearest declared plane approximation. Inner tracks use a homogeneous dielectric."""
    stack = geometry["stackup"]
    copper = {s["id"]: i for i, s in enumerate(stack) if s["type"] == "copper"}
    i = copper[row["layer"]]
    refs = [copper[k] for k in spec["referenceLayers"]]
    require(i not in refs, "trace on its own reference plane")
    j = min(refs, key=lambda j: abs(i-j))
    between = stack[min(i, j)+1:max(i, j)]
    height = sum(s["thickness_mm"] for s in between)
    dk, = {s["permittivity"] for s in between if s["type"] == "dielectric"}
    w = round(row["width"]*.0254, 6)
    t = stack[i]["thickness_mm"]
    fields = sim._section_fields(width_mm=w, thickness_mm=t, height_mm=height, dk=dk)
    checks = sim._section_check(fields)
    require(max(checks.values()) < .03, "unresolved HDI trace section")

    def lc(field):
        cap = field["C_F_m"] if row["layer"] in (1, 2) else dk*field["C_vacuum_F_m"]
        return dict(inductanceH=field["L_H_m"]*length*.001, capacitanceF=cap*length*.001)

    result = dict(layer=row["layer"], referenceLayer=stack[j]["id"], widthMm=w, areaMm2=w*t,
                  lengthMm=length, resistanceOhm=rho*length*1000/(w*t), sectionChecks=checks, **lc(fields["fem"][1]))
    if alternatives:
        result["alternateLC"] = dict(fdFine=lc(fields["fd"][1]), fdCoarse=lc(fields["fd"][0]),
                                     femCoarse=lc(fields["fem"][0]))
    return result


def heated(power, current, rho):
    """For insulated copper use u = integral dx/A. Each segment has the same material.

    In u the steady heat equation is K T'' + I² rho(T) = 0. Integrate its
    cosine solution over each barrel/track to feed warm resistance back into AC.
    """
    lengths = np.array([r["lengthMm"]*1000/r["areaMm2"] for r in power])
    u = np.r_[0., lengths.cumsum()]
    k = current*math.sqrt(thermal.ALPHA*rho/thermal.K)
    half = .5*k*u[-1]
    require(0 < half < math.pi/2, "no stable thermal solution")
    factor = 1+5*thermal.ALPHA
    scale = factor/math.cos(half)
    peak = (scale-factor)/thermal.ALPHA
    mean = scale*np.cos(k*(u[1:]+u[:-1])/2-half)*np.sinc(.5*k*lengths/np.pi)
    resistances = rho*lengths*mean
    loss = float(resistances.sum()*current**2)
    checks = [thermal._mesh(n, u[-1]*1e-6, 1e-6, rho, current, factor) for n in thermal.MESHES]
    require(all(math.isclose(r["peakRiseK"], peak, rel_tol=1e-4)
                and math.isclose(r["lossW"], loss, rel_tol=1e-4) for r in checks), "thermal mesh disagreement")
    warm = [dict(r, resistanceOhm=float(value), resistance20Ohm=r["resistanceOhm"])
            for r, value in zip(power, resistances, strict=True)]
    return warm, dict(peakC=25+peak, lossW=loss, meshes=checks, analyticRiseK=peak)


def solve(plan, geometry, device, model, out, *, signal=SIGNAL, rail=RAIL, folder=None):
    specs = geometry["electricalIntent"]["nets"]
    names = {signal[0], rail[0]}
    require(set(specs) == names == {r["net"] for r in geometry["netRoutes"]}
            and specs[signal[0]]["role"] in {"highSpeed", "clock"} and specs[rail[0]]["role"] == "power",
            "expected exactly one signal and one rail")
    fast, supply = specs[signal[0]], specs[rail[0]]
    require(fast["impedanceOhm"] == 50 and supply["voltageV"] == device["voltageV"]
            and supply["bandHz"] == device["bandHz"] and device["ambientC"] == 25, "different operating point")
    rho = supply["resistivityOhmM"]

    def path(target):
        name, pins = target
        def section(row, length):
            return trace(row, length, geometry, specs[name], rho, alternatives="robust" in model)

        return loop_model.paths(plan, geometry, name, pins, section, **model["via"])

    channel, _, _ = path(signal)
    power, tap, stub = path(rail)
    coverage = {n: via_loop.projection(plan, geometry, n, aperture_mm=model["apertureMm"]) for n in sorted(names)}
    power, heat = heated(power, model["load"]["currentRmsA"], rho)
    branch = dict(device, tapIndex=tap, stub=stub)
    sweep = spice.solve(out, channel, power, branch, **model["source"])
    hz = sweep["hz"]
    band = hz <= device["bandHz"][1]
    s11, s21 = loop_model.channel(channel, hz, 50)
    z = loop_model.impedance(power, branch, hz[band], **model["source"])
    delta = dict(s11=float(max(abs(s11-sweep["s11"]))), s21=float(max(abs(s21-sweep["s21"]))),
                 pdn=float(max(abs(sweep["z"][band]/z-1))))
    require(max(delta.values()) < 1e-6 and np.min(z.real) > 0
            and max(abs(s11)**2+abs(s21)**2) <= 1+1e-8, "AC solve disagreement or active network")
    # Search between SPICE points too. Retain the exact upper endpoint.
    fine = np.geomspace(*device["bandHz"], 4001)
    samples = loop_model.impedance(power, branch, fine, **model["source"])
    zero = dict(branch, capacitanceF=device["baseline"]["capacitanceF"])
    control = loop_model.impedance(power, zero, fine, **model["source"])
    peak = float(max(abs(samples)))
    require(np.isfinite(control).all() and np.isfinite(samples).all() and min(samples.real) > 0
            and abs(max(abs(samples[::2]))/peak-1) < .001, "unresolved PDN peak")
    delay = float(max(-np.unwrap(np.angle(s21))/(2*np.pi*hz))*1e12)
    equivalent = math.sqrt(sum(r["inductanceH"] for r in channel)/sum(r["capacitanceF"] for r in channel))
    # This is a low-frequency lumped screening metric, not local controlled impedance.
    usage = dict(si=max(abs(equivalent/50-1)/model["impedanceTolerance"], delay/fast["maxDelayPs"]),
                 pdn=max(peak, float(max(abs(z))))/(supply["rippleV"]/supply["stepA"]),
                 thermal=max(heat["analyticRiseK"], *(r["peakRiseK"] for r in heat["meshes"]))/(model["limitC"]-25))
    np.savetxt(out/"pdn.csv", np.column_stack([fine, samples.real, samples.imag, control.real, control.imag]),
               delimiter=",", header="Hz,biased_R,biased_X,zero_R,zero_X")
    extra = {}
    if "robust" in model:
        center = dict(equivalentOhm=equivalent, maxDelayPs=delay, peakOhm=max(peak, float(max(abs(z)))),
                      riseK=max(heat["analyticRiseK"], *(r["peakRiseK"] for r in heat["meshes"])))
        grid = np.union1d(fine, hz[band])
        expected = loop_model.impedance(power, branch, grid, **model["source"])
        trial = robust.s1p_trial(folder, power, branch, model["source"], grid, expected, out)
        spread = robust.numerical_spread(channel, power, branch, model["source"], sweep, fine, samples, z, heat, center)
        extra["robust"] = robust.intervals(center, spread, trial, model, fast, supply)
    return dict(**extra, utilization=usage, crossCheck=delta, thermal=heat, referenceCoverage=coverage, equivalentOhm=equivalent,
                maxDelayPs=delay, worstS11=float(max(abs(s11))), peakOhm=peak,
                peakHz=float(fine[np.argmax(abs(samples))]), zeroBiasPeakOhm=float(max(abs(control))),
                signal=channel, power=power, tapIndex=tap, stub=stub,
                outputs={p.name: digest(p) for p in out.iterdir() if p.is_file()})


def feedback(out, expected, model, device, *, signal=SIGNAL, rail=RAIL, folder=None):
    """Adapt only authorized nets. Fixed HDI spans remain part of every solve."""
    rows = {}
    identity = joint.input_digest(dict(model=model, device=device, signal=signal, rail=rail), expected)

    def evaluate(plans, geometry):
        require(geometry == expected, "changed HDI baseline")
        for key, plan in plans.items():
            binding = joint.input_digest(plan, geometry)
            if key in rows:
                require(rows[key]["inputDigest"] == binding, "changed HDI plan")
                continue
            dest = out/key
            try:
                result = solve(plan, geometry, device, model, dest, signal=signal, rail=rail, folder=folder)
            except via_loop.ReferenceGap as exc:
                if "robust" not in model:
                    raise
                rejected = dict(candidate=key, reason=str(exc), inputDigest=binding, modelDigest=identity, **exc.details)
                dest.mkdir()
                (dest/"rejection.json").write_text(json.dumps(dict(rejected, plan=plan), allow_nan=False))
                evaluate.hold = robust.interrupted(rows, rejected)
                raise
            spans = (result["robust"]["normalized"] if "robust" in model
                     else {k: [v, v] for k, v in result["utilization"].items()})
            usage = {k: span[1] for k, span in spans.items()}
            fast, power = signal[0], rail[0]
            priority = fast if usage["si"] > max(usage["pdn"], usage["thermal"]) else power
            fixed = {r["net"] for r in geometry["netRoutes"] if r.get("viaChain")}
            profiles = {}
            if power not in fixed:
                profiles[power] = joint.power_retry(plan, geometry["rules"], power,
                                                    pdn=usage["pdn"], thermal=usage["thermal"])
            if fast not in fixed and usage["si"] > 1:
                profiles[fast] = dict(maxVias=max(0, sum(v["net"] == fast for v in plan["vias"])-1))
            evaluate.route_profiles = profiles
            evaluate.priority_net = priority
            evidence = dict(result, nextProfiles=profiles)
            (dest/"result.json").write_text(json.dumps(dict(plan=plan, result=evidence, inputDigest=binding,
                                                            modelDigest=identity), allow_nan=False))
            rows[key] = dict(inputDigest=binding, modelDigest=identity, utilization=usage, evidence=evidence, **spans)
        return rows

    evaluate.require_limits = evaluate.iterative = True
    return evaluate


def solver_programs(*, include_robust):
    modules = (thermal, sim, spice, bias, bias.cap, lceda_ladder, lceda_microstrip, via_loop, loop_model, joint)
    if include_robust:
        modules += (robust,)
    paths = [Path(__file__), *(Path(m.__file__) for m in modules)]
    return {p.name: digest(p) for p in paths}


def study(args):
    """Use a trusted controller receipt and re-extract the frozen workboard before searching."""
    from route_agent.integrations.lceda import host

    run, out = args.run, args.out
    agent = run/"agent"
    request = agent/"request.json"
    archived = agent/"conversion/baseline/board.geometry.json"
    files = [args.receipt, archived, request, agent/"delta.json", run/"reopened.json", run/"verified.json"]
    hashes = [digest(p) for p in files]
    require(hashes[0] == args.receipt_sha256, "unexpected controller receipt")
    receipt = host.summarize(run, args.source, read(args.receipt))
    require(receipt["fullBoardConnected"] and receipt["independentReopen"] and not receipt["reopened"]["drc"]
            and receipt["copperLayers"] == 20 and receipt["blindViasAdded"] == 2 and receipt["buriedViasAdded"] == 1,
            "expected a verified first-order HDI copy")
    planning.verify_plan(request, agent)
    geom = read(archived)
    voltage = geom["electricalIntent"]["nets"][RAIL[0]]["voltageV"]
    device = bias.load(args.folder, voltage_v=voltage, ambient_c=25)
    use_robust = getattr(args, "robust", None) is not None
    model = dict(via=dict(plating_mm=args.plating_mm, max_distance_mm=args.max_distance_mm),
                 source=SOURCE, load=thermal.nominal_load(args.pwm_results, args.pwm_sha256), limitC=30,
                 impedanceTolerance=.05, apertureMm=1.4, programs=solver_programs(include_robust=use_robust),
                 exclusions=["Reference gaps inside transition windows use ideal trace parameters.",
                             "Shared ground resistance is reported only. Return heating and coupling are excluded."])
    if use_robust:
        model["robust"] = robust.budget(args.robust)
    out.mkdir(parents=True, exist_ok=False)
    report = dict(model=model, device=device, receipt=receipt, receiptSha256=hashes[0],
                  productAcceptance=None, scope="HDI test ports, assumed plating and external bypass at C1")
    evaluate = feedback(out, geom, model, device, folder=args.folder)
    try:
        planning.plan(request, out/"plan", evaluate=evaluate)
    except via_loop.ReferenceGap:
        if not hasattr(evaluate, "hold"):
            raise
        decision = evaluate.hold
        require(not (out/"plan/delta.json").exists(), "unexpected delta after reference rejection")
    except multi.RouteRejected:
        decision = read(out/"plan/routing/bench.log")["jointRouting"]
        require(decision["winner"] is None and not (out/"plan/delta.json").exists(), "inconsistent HOLD")
    else:
        planning.verify_plan(request, out/"plan")
        decision = read(out/"plan/routing/bench.log")["jointRouting"]
    stored = read(agent/"delta.json")["plan"]
    original = joint.input_digest(stored, geom)
    match = next((k for k, v in decision["inputDigests"].items() if v == original), None)
    if match is None and "unsolved" in decision:
        report["unresolvedSavedInputDigest"] = original
    else:
        require(match is not None and read(out/match/"result.json")["plan"] == stored, "saved route was not re-solved")
    require([digest(p) for p in files] == hashes and model["programs"] == solver_programs(include_robust=use_robust)
            and host.summarize(run, args.source, read(args.receipt)) == receipt, "changed HDI evidence")
    report.update(reopenedCandidate=match, decision=decision)
    if "robust" in model:
        report["nominalDecision"] = robust.nominal(decision) if decision["evidence"] else None
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    print(json.dumps(dict(reopened=match, winner=decision["winner"], rejected=decision["rejected"])))
    return 2 if decision["winner"] is None else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "source", "receipt", "folder", "pwm-results", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    for key in ("pwm-sha256", "receipt-sha256"):
        parser.add_argument("--"+key, required=True)
    for key in ("plating-mm", "max-distance-mm"):
        parser.add_argument("--"+key, type=float, required=True)
    parser.add_argument("--robust", type=float, nargs=4, metavar=("Z_OHM", "DELAY_PS", "PDN_OHM", "RISE_K"),
                        help="positive additional model-error radii for test-port interval screening")
    raise SystemExit(study(parser.parse_args()))
