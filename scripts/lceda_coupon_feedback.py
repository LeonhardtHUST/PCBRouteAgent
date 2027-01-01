"""Run the frozen 20-layer coupon through the planner with two electrical solvers."""
import argparse
import json
import math
from pathlib import Path

from route_agent.integrations.lceda import joint, planning
from route_agent.integrations.lceda.electrical import layout_score

from . import lceda_coupon_sim as sim
from .lceda_coupon_sim import digest, read, require


def circuit(plan, geometry, original):
    """Rebuild the two trace trees at the same pad centres as the reviewed coupon."""
    scores = layout_score(plan, geometry)["perNet"]
    require(not plan["vias"] and all(r["layer"] == 1 and r["width"] == 10 for r in plan["lines"])
            and all(row["uncoveredMm"] == 0 for row in scores.values()), "unsupported coupon section")
    nets = {}
    for name, old in original.items():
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


def feedback(run, report, out):
    """Bind the reviewed stack and test ports. Never reuse archived costs as new results."""
    prior = read(report)
    evidence = prior["evidence"]
    required = {"request.json", "reopened.json", "verified.json", "agent/delta.json",
                "agent/conversion/baseline/board.geometry.json", "agent/routing/offline.json"}
    require(set(evidence) == required and all(digest(run / k) == evidence[k] for k in required)
            and prior["run"] == run.name and prior["crossCheck"]["passed"], "different coupon archive")
    params, loss, original, intent = sim.extract(run, prior["host"])
    expected = read(run / "agent/conversion/baseline/board.geometry.json")

    def evaluate(plans, geometry):
        require(geometry == expected and geometry["electricalIntent"]["nets"] == intent, "different workboard")
        results = {}
        for i, (key, plan) in enumerate(plans.items()):
            network = circuit(plan, geometry, original)
            result = sim.solve_networks(out / str(i), params, loss, network, intent)
            require(result["crossCheck"]["passed"], "coupon solver disagreement")
            (out / str(i) / "plan.json").write_text(json.dumps(plan, allow_nan=False))
            (out / str(i) / "results.json").write_text(json.dumps(result, allow_nan=False))
            results[key] = result
        return compare(plans, geometry, results)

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
        rows[name] = dict(inputDigest=joint.input_digest(plans[name], geometry),
                          modelDigest=joint.input_digest(model, geometry), evidence=evidence)
    for metric in ("si", "pdn"):
        # Compare like with like. Identical signal paths have exactly zero
        # relative delay cost under each model, even if absolute delays differ.
        best = [min(r[metric][i] for r in ratios.values()) for i in range(2)]
        for name, row in rows.items():
            row[metric] = sorted(value - low for value, low in zip(ratios[name][metric], best, strict=True))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("run", "report", "out"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    request = args.run / "agent/request.json"
    evaluate = feedback(args.run, args.report, args.out / "models")
    selected = planning.plan(request, args.out / "plan", evaluate=evaluate)
    replay = planning.verify_plan(request, args.out / "plan")
    require(replay["report"] == selected["report"], "candidate did not replay")
    print(json.dumps(replay, allow_nan=False))


if __name__ == "__main__":
    main()
