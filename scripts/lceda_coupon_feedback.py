"""Replan a frozen 20-layer coupon with electrical and optional thermal feedback."""
import argparse
import json
import math
from pathlib import Path

from route_agent.integrations.lceda import joint, planning
from route_agent.integrations.lceda.electrical import layout_score

from . import lceda_coupon_sim as sim
from . import lceda_coupon_thermal as thermal
from .lceda_coupon_sim import digest, read, require
from .lceda_coupon_thermal import nominal_load


def circuit(plan, geometry, original, *, adaptive=False):
    """Rebuild the two trace trees at the same pad centres as the reviewed coupon."""
    scores = layout_score(plan, geometry)["perNet"]
    require(not plan["vias"] and all(r["layer"] == 1 and (adaptive or r["width"] == 10) for r in plan["lines"])
            and {r["net"] for r in plan["lines"]} == set(original)
            and all(row["uncoveredMm"] == 0 for row in scores.values()), "unsupported coupon section")
    nets = {}
    for name, old in original.items():
        widths = {r["width"] for r in plan["lines"] if r["net"] == name}
        require(len(widths) == 1, "unsupported tapered coupon section")
        nodes, edges, ports = {}, [], []
        for r in plan["lines"]:
            if r["net"] == name:
                a, b = [(r["x"+i], r["y"+i]) for i in ("1", "2")]
                edges.append((nodes.setdefault(a, len(nodes)), nodes.setdefault(b, len(nodes)),
                              math.dist(a, b) * .0000254))
        require(len(nodes) == len(edges)+1 and (name != "LED_X" or len(edges) == 1), "expected coupon tree")
        for pin in old["pins"]:
            pad, = [p for p in geometry["pads"] if p["net"] == name and p["reference"]+"."+p["number"] == pin]
            point = pad["x"] / .0254, -pad["y"] / .0254
            port, = [index for xy, index in nodes.items() if math.dist(xy, point) < .001]
            ports.append(port)
        require(len(set(ports)) == len(ports), "coincident ports")
        nets[name] = dict(edges=edges, ports=ports, pins=old["pins"])
    return nets


def utilization(result):
    targets = result["targets"]
    values = result["values"].values()
    delay = max(v["delayPs"] for v in values) / targets["delayPs"]
    error = max(sim.relative(v["impedanceOhm"], targets["impedanceOhm"]) for v in values)
    return dict(si=max(delay, error / targets["impedanceTolerance"]),
                pdn=max(v["peakOhm"] for v in values) / targets["targetOhm"],
                thermal=result["thermal"]["riseBounds"][1])


def next_sections(plan, result, rules):
    """Propose uniform widths for a fresh route. Only a new solve can qualify them."""
    usage = utilization(result)
    target = result["targets"]
    width = result["sections"]["LED_X"]["width_mm"] / .0254
    # Quantize the next signal trial to half a mil. Re-solve before ranking.
    z = result["values"]["fem"]["impedanceOhm"] / target["impedanceOhm"]
    if abs(z - 1) > target["impedanceTolerance"]:
        width = round(width * min(2, max(.5, z**1.8)) * 2) / 2
    # This fixture has a single characterized top section per net.
    mm = min(rules["max_track_width_mm"], max(rules["min_track_width_mm"], width * .0254))
    profiles = dict(LED_X=dict(widthMm=round(mm, 6), maxVias=0),
                    V_LED=joint.power_retry(plan, rules, "V_LED", pdn=usage["pdn"], thermal=usage["thermal"]))
    priority = "V_LED" if max(usage["pdn"], usage["thermal"]) >= usage["si"] else "LED_X"
    return priority, profiles


def feedback(run, report, out, *, load=None):
    """Bind the reviewed stack and test ports. Never reuse archived costs as new results."""
    prior = read(report)
    evidence = prior["evidence"]
    required = {"request.json", "reopened.json", "verified.json", "agent/delta.json",
                "agent/conversion/baseline/board.geometry.json", "agent/routing/offline.json"}
    require(set(evidence) == required and all(digest(run / k) == evidence[k] for k in required)
            and prior["run"] == run.name and prior["crossCheck"]["passed"], "different coupon archive")
    params, loss, original, intent = sim.extract(run, prior["host"])
    expected = read(run / "agent/conversion/baseline/board.geometry.json")

    results, inputs = {}, {}

    def evaluate(plans, geometry):
        require(geometry == expected and geometry["electricalIntent"]["nets"] == intent, "different workboard")
        for key, plan in plans.items():
            binding = joint.input_digest(plan, geometry)
            if key in results:
                require(inputs[key] == binding, "changed coupon candidate")
                continue
            folder = out / str(len(results))
            network = circuit(plan, geometry, original, adaptive=load is not None)
            widths = {r["net"]: round(r["width"] * .0254, 6) for r in plan["lines"]}
            result = sim.solve_networks(folder, params, loss, network, intent, widths_mm=widths)
            require(result["crossCheck"]["passed"], "coupon solver disagreement")
            if load is not None:
                result["thermal"] = thermal.solve_loaded(result, load)
                evaluate.priority_net, evaluate.route_profiles = next_sections(plan, result, geometry["rules"])
            (folder / "plan.json").write_text(json.dumps(plan, allow_nan=False))
            (folder / "results.json").write_text(json.dumps(result, allow_nan=False))
            inputs[key] = binding
            results[key] = result
        rows = compare(plans, geometry, results)
        if load is not None:
            for key, row in rows.items():
                row["utilization"] = utilization(results[key])
                row["evidence"]["sections"] = results[key]["sections"]
        return rows

    evaluate.iterative = load is not None
    evaluate.require_limits = evaluate.iterative
    return evaluate


def compare(plans, geometry, results):
    """Bound relative regret across the two numerical models, retaining absolute misses."""
    ratios, rows = {}, {}
    for name, result in results.items():
        target = result["targets"]
        models = ("fem", "ngspice")
        ratios[name] = dict(si=[result["values"][m]["delayPs"] / target["delayPs"] for m in models],
                            pdn=[result["values"][m]["peakOhm"] / target["targetOhm"] for m in models])
        model = {k: result[k] for k in ("stack", "electricalIntent", "termination", "solvers", "ngspice")}
        model["pins"] = {k: v["pins"] for k, v in result["networks"].items()}
        model["evaluator"] = digest(Path(__file__))
        evidence = {k: result[k] for k in ("values", "targets", "crossCheck")}
        if "thermal" in result:
            heat = result["thermal"]
            model["thermal"] = heat["model"]
            evidence["thermal"] = heat
            budget = heat["model"]["limitC"] - heat["model"]["ambientC"]
            ratios[name]["thermal"] = [r["peakRiseK"] / budget for r in (*heat["meshes"], heat["analytic"])]
        rows[name] = dict(inputDigest=joint.input_digest(plans[name], geometry),
                          modelDigest=joint.input_digest(model, geometry), evidence=evidence)
    for metric, samples in next(iter(ratios.values())).items():
        # Compare like with like. Identical signal paths have exactly zero
        # relative delay cost under each model, even if absolute delays differ.
        best = [min(r[metric][i] for r in ratios.values()) for i in range(len(samples))]
        for name, row in rows.items():
            regret = [value - low for value, low in zip(ratios[name][metric], best, strict=True)]
            row[metric] = [min(regret), max(regret)]
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("run", "report", "out"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--pwm-results", type=Path)
    parser.add_argument("--pwm-sha256", help="Independently reviewed Connect PWM report SHA-256")
    args = parser.parse_args()
    if (args.pwm_results is None) != (args.pwm_sha256 is None):
        parser.error("supply both --pwm-results and --pwm-sha256")
    load = nominal_load(args.pwm_results, args.pwm_sha256) if args.pwm_results else None
    args.out.mkdir(parents=True, exist_ok=False)
    request = args.run / "agent/request.json"
    evaluate = feedback(args.run, args.report, args.out / "models", load=load)
    selected = planning.plan(request, args.out / "plan", evaluate=evaluate)
    replay = planning.verify_plan(request, args.out / "plan")
    require(replay["report"] == selected["report"], "candidate did not replay")
    print(json.dumps(replay, allow_nan=False))


if __name__ == "__main__":
    main()
