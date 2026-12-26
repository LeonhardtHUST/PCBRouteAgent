"""Reproduce an isolated 12-layer LCEDA workboard capacity experiment.

The generated geometry is synthetic. Only the documented layer stack and
frozen rule template are carried over from an accepted baseline directory.
"""
from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter
from hashlib import sha256
from pathlib import Path
from time import monotonic

MIL_TO_MM = 0.0254
LAYER_IDS = [1, *range(15, 25), 2]
PRESERVE = "PRESERVE"
SEED_FILES = ("board.kicad_pcb", "board.kicad_pro", "board.geometry.json")


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _probe_pad(code, number, net, x, y):
    ref = f"T{code}_{number}"
    pad = dict(component=ref, reference=ref, id=ref, number="1", net=net,
               x=x * MIL_TO_MM, y=-y * MIL_TO_MM, layer=1,
               width=1.27, height=1.27, shape="RECT", radius=0.0,
               rotation=0.0, angle=0.0, hole=None)
    footprint = f'''  (footprint "Probe" (layer "F.Cu") (at {pad["x"]:.6f} {pad["y"]:.6f} 0)
    (property "Reference" "{ref}" (at 0 -1 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))
    (property "Value" "Probe" (at 0 1 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))
    (pad "1" smd rect (at 0 0 0) (size 1.27 1.27) (net {code} "{net}") (layers "F.Cu" "F.Paste" "F.Mask"))
  )'''
    return pad, footprint


def _generate(seed_board, seed, count, output):
    from pcb_world.lceda.eprj3 import iter_path_segments

    routes = [dict(net=f"NET{i:02d}") for i in range(count)]
    routes[0].update(manualLayers=[15, 24], viaChain=["TopInner1", "Inner1Inner10", "TopInner10"])
    routes[1].update(manualLayer=16)
    geometry = {
        "units": "mm",
        "source_units": "mil",
        "copper_layers": seed["copper_layers"],
        "rules": seed["rules"],
        "nets": [route["net"] for route in routes] + [PRESERVE],
        "netRoutes": routes,
        "pads": [],
        "lines": [],
        "vias": [],
        "arcs": [],
        "outlines": [dict(id="outline", path=["R", 0, 4000, 6400, 4000, 0], width=10)],
    }
    # The seed's converter header binds the stack declaration and physical
    # stackup. Every footprint, net and copper item below is generated anew.
    header, separator, _ = seed_board.read_text(encoding="utf-8").partition("  (net 0 ")
    if not separator:
        raise ValueError("expected the converter-produced baseline header")
    pcb = [header.rstrip(), '  (net 0 "")']
    for code, name in enumerate(geometry["nets"], 1):
        pcb.append(f'  (net {code} "{name}")')
    for code, name in enumerate(geometry["nets"], 1):
        row, col = divmod(code - 1, 5)
        x, y = col * 1200 + 100, 3700 - row * 510
        for number, px in enumerate((x, x + 400), 1):
            pad, footprint = _probe_pad(code, number, name, px, y)
            geometry["pads"].append(pad)
            pcb.append(footprint)
        if name == PRESERVE:
            a, b = geometry["pads"][-2:]
            width = geometry["rules"]["track_width_mm"]
            geometry["lines"].append(dict(id="protected", net=name, layer=1, width=width,
                                          start=dict(x=a["x"], y=a["y"]), end=dict(x=b["x"], y=b["y"])))
            pcb.append(f'  (segment (start {a["x"]:.6f} {a["y"]:.6f}) (end {b["x"]:.6f} {b["y"]:.6f})'
                       f' (width {width:.6f}) (layer "F.Cu") (net {code}))')
    for _, start, end, _ in iter_path_segments(geometry["outlines"][0]["path"]):
        a, b, c, d = start[0] * MIL_TO_MM, -start[1] * MIL_TO_MM, end[0] * MIL_TO_MM, -end[1] * MIL_TO_MM
        pcb.append(f'  (gr_line (start {a:.6f} {b:.6f}) (end {c:.6f} {d:.6f})'
                   ' (stroke (width 0.254) (type default)) (layer "Edge.Cuts"))')
    pcb.append(")")
    board, project, geom = (output / name for name in SEED_FILES)
    board.write_text("\n".join(pcb) + "\n", encoding="utf-8")
    shutil.copyfile(seed_board.with_suffix(".kicad_pro"), project)
    _write_json(geom, geometry)
    return board, project, geom, geometry


def _verify_result(before, after, geometry, delta):
    from pcb_world.lceda.agent import routing_geometry

    from route_agent.integrations.lceda.multi import _check_delta

    routes = geometry["netRoutes"]
    expected = {route["net"]: [2, 1] for route in routes}
    if (before["targetNets"] != expected or before["otherNets"] != {PRESERVE: [1, 0]}
            or before["angles"] or before["padGroups"] != 2 * len(routes)
            or before["airwires"] != len(routes)):
        raise ValueError("unexpected synthetic baseline connectivity")
    expected = {route["net"]: [1, 0] for route in routes}
    if (after["targetNets"] != expected or after["otherNets"] != before["otherNets"]
            or after["violations"] or after["angles"] or after["engine"] != before["engine"]
            or after["airwires"] or after["padGroups"] != len(routes)):
        raise ValueError("saved cumulative probe failed final connectivity, DRC or engine verification")
    if delta["report"]["protected"] != {"lines": 1, "vias": 0}:
        raise ValueError("probe must keep the designated original copper")

    per_net = {}
    total = Counter(through=0, blind=0, buried=0)
    for route in routes:
        net = route["net"]
        plan = {kind: [row for row in delta["plan"][kind] if row["net"] == net]
                for kind in ("lines", "vias")}
        _check_delta({"report": {"empty": not (plan["lines"] or plan["vias"])}, "plan": plan},
                     routing_geometry(geometry, net), manual=route.get("manualLayer"),
                     chain=route.get("viaChain"), complete=True)
        vias = Counter(through=0, blind=0, buried=0)
        for via in plan["vias"]:
            kind = ("through" if "blindRule" not in via else
                    "blind" if {1, 2}.intersection(via["layers"]) else "buried")
            vias[kind] += 1
        total.update(vias)
        per_net[net] = {
            "before": before["targetNets"][net],
            "after": after["targetNets"][net],
            "lines": len(plan["lines"]),
            "linesByLayer": dict(Counter(line["layer"] for line in plan["lines"])),
            "viasByType": dict(vias),
            "namedVias": [via["blindRule"] for via in plan["vias"] if "blindRule" in via],
            "intent": route,
        }
    return per_net, dict(total)


def probe(baseline, count, output):
    from route_agent.engines.kicad.paths import require_pcbworld

    require_pcbworld()
    from pcb_world.lceda.delta import compare_copper
    from pcb_world.lceda.readback import read_board

    from route_agent.integrations.lceda.multi import route_multi

    start = monotonic()
    if not 2 <= count <= 32:
        raise ValueError("expected 2 to 32 target nets")
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    seed_board, seed_project, seed_geom = (baseline / name for name in SEED_FILES)
    source = json.loads(seed_geom.read_text(encoding="utf-8"))
    if [layer["id"] for layer in source["copper_layers"]] != LAYER_IDS:
        raise ValueError("expected the verified twelve-layer geometry")
    seed_rules = source["rules"]
    if ("template" not in seed_rules or seed_rules.get("plane_layers")
            or seed_rules["blind_vias"].get("TopInner1") != [1, 15]
            or seed_rules["blind_vias"].get("Inner1Inner10") != [15, 24]
            or seed_rules["blind_vias"].get("TopInner10") != [1, 24]):
        raise ValueError("expected the frozen double-inner-layer rule set")
    seed_nets = [route["net"] for route in source["netRoutes"]]
    seed_digests = {name: _digest(baseline / name) for name in SEED_FILES}
    seed_readback = read_board(seed_board, seed_project, source, seed_nets, baseline=True)

    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    board, project, geom, geometry = _generate(seed_board, source, count, output)
    inputs = {name: _digest(output / name) for name in SEED_FILES}
    routes = geometry["netRoutes"]
    nets = [route["net"] for route in routes]
    before = read_board(board, project, geometry, nets, baseline=True)
    if before["engine"] != seed_readback["engine"]:
        raise ValueError("probe engine identity differs from verified seed readback")
    _write_json(output / "baseline-readback.json", before)
    routing_start = monotonic()
    routed = route_multi(dict(geometry=str(geom)), board, project, routes)
    routing_seconds = monotonic() - routing_start
    after = read_board(routed, project, geometry, nets, baseline=False)
    delta = compare_copper(before["copper"], after["copper"], nets, copper_layers=LAYER_IDS,
                           blind_vias=seed_rules["blind_vias"])
    per_net, vias_by_type = _verify_result(before, after, geometry, delta)
    if (inputs != {name: _digest(output / name) for name in SEED_FILES}
            or seed_digests != {name: _digest(baseline / name) for name in SEED_FILES}):
        raise ValueError("frozen source or probe inputs changed")
    _write_json(output / "routed-readback.json", after)
    _write_json(output / "delta.json", delta)
    result = {
        "status": "offline-verified",
        "experiment": "synthetic-capacity-probe",
        "seed": {"directory": str(baseline.resolve()), "digests": seed_digests},
        "inputs": inputs,
        "routedDigest": _digest(routed),
        "engine": after["engine"],
        "copperLayers": LAYER_IDS,
        "targets": count,
        "airwires": [before["airwires"], after["airwires"]],
        "padGroups": [before["padGroups"], after["padGroups"]],
        "drc": [len(before["violations"]), len(after["violations"])],
        "angles": [len(before["angles"]), len(after["angles"])],
        "otherNets": after["otherNets"],
        "protected": delta["report"]["protected"],
        "added": delta["report"]["added"],
        "viasByType": vias_by_type,
        "perNet": per_net,
        "routingSeconds": routing_seconds,
        "totalSeconds": monotonic() - start,
    }
    _write_json(output / "result.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="accepted 12-layer conversion/baseline directory")
    parser.add_argument("--nets", type=int, choices=range(2, 33), required=True)
    parser.add_argument("--output", type=Path, required=True, help="new private output directory")
    args = parser.parse_args(argv)
    result = probe(args.baseline, args.nets, args.output)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
