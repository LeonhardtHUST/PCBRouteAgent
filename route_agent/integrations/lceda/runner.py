"""Route a frozen two-layer KiCad workboard. No editor operations or write plans."""
from __future__ import annotations

import json
import shutil
from collections import Counter
from contextlib import closing, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from route_agent.engines.kicad import paths
from route_agent.engines.kicad.evaluator import DEFAULT_CHECK_ANGLE

from .request import validate_net


@dataclass
class BoardState:
    identity: dict
    copper: Counter
    groups: dict[str, int]
    missing: Counter
    angles: Counter


def _inspect(board: Path, project: Path) -> BoardState:
    from eval.metrics import _ALLOWED_ANGLES, _check_routing_angles

    from route_agent.engines.kicad import PLUGIN

    with closing(PLUGIN.open_driver(str(board), str(project))) as driver:
        identity = paths.require_runtime_identity(driver.e)
        if driver.info().rules_source != "kicad_pro" or driver.layer_names() != ["F.Cu", "B.Cu"]:
            raise ValueError("expected a two-layer board with loaded project rules")
        arcs = driver.e.get_track_arcs()
        if arcs is None or arcs:
            raise ValueError("copper arcs unsupported or unknown")
        driver.refresh_connectivity()
        names = driver.nets()
        if len(set(names.values())) != len(names):
            raise ValueError("ambiguous net names")
        copper = Counter()
        for t in driver.tracks():
            endpoints = tuple(sorted(((t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm))))
            copper[names[t.net_code], "line", t.layer, t.width_mm, endpoints] += 1
        # Read the native span before the general-purpose driver applies any defaults.
        for v in driver.e.get_vias():
            if (getattr(v, "top_layer", None), getattr(v, "bottom_layer", None)) != (driver.lm.board("F.Cu"), driver.lm.board("B.Cu")):
                raise ValueError("unsupported via span")
            copper[names[v.net_code], "via", v.x_mm, v.y_mm, v.diameter_mm, v.drill_mm] += 1
        groups = {names[k]: count for k, count in driver.pad_groups().items() if k > 0}
        # The score truncates violation details. Recompute the complete multiset
        # on each open, keyed by stable net names rather than transient net codes.
        check = _check_routing_angles(driver.e, _ALLOWED_ANGLES[DEFAULT_CHECK_ANGLE])
        angles = Counter((v["net_name"], v["layer"], v["x_mm"], v["y_mm"], v["angle_deg"])
                         for v in check["violations"])
        if check["n_violations"] != angles.total():
            raise ValueError("incomplete angle evidence")
        return BoardState(identity, copper, groups, Counter(names[r.net_code] for r in driver.ratsnest()), angles)


def _check_result(before: BoardState, after: BoardState, net: str, report: dict) -> int:
    if before.identity != after.identity:
        raise ValueError("engine identity changed")
    if [row["net_name"] for row in report["per_net"]] != [net]:
        raise ValueError("unexpected work set")
    if after.groups.get(net) != 1 or after.missing[net]:
        raise ValueError("target net incomplete")
    for old, new in ((before.groups, after.groups), (before.missing, after.missing)):
        if any(old.get(k) != new.get(k) for k in old.keys() | new.keys() if k != net):
            raise ValueError("non-target connectivity changed")
    if before.copper - after.copper:
        raise ValueError("existing copper changed")
    added = after.copper - before.copper
    if not added or any(item[0] != net or count != 1 or item in before.copper for item, count in added.items()):
        raise ValueError("invalid copper additions")
    score = report["summary"]["score"]
    if (type(score["drv_rule_errors"]) is not int or score["drv_rule_errors"] != 0
            or score.get("check_angle") != DEFAULT_CHECK_ANGLE
            or type(score["track_angle_drv"]) is not int or score["track_angle_drv"] != after.angles.total()
            or before.angles != after.angles):
        raise ValueError("saved board failed rule or angle checks")
    return added.total()


def run_workboard(board: Path, project: Path, net: str, out: Path) -> dict:
    """Create a new private run. Only publish offline.json after reopening the saved board."""
    validate_net(net)
    if board.suffix != ".kicad_pcb" or project.suffix != ".kicad_pro":
        raise ValueError("expected KiCad board and project")
    installation = paths.require_pcbworld()
    from route_agent.cli.pipeline import build_parser
    from route_agent.engines.kicad.driver import file_sha256

    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    frozen = out / "input"
    frozen.mkdir()
    pcb = frozen / "board.kicad_pcb"
    pro = frozen / "board.kicad_pro"
    hashes = {}
    for src, dest in ((board, pcb), (project, pro)):
        hashes[dest.name] = file_sha256(src)
        shutil.copyfile(src, dest)
        if file_sha256(dest) != hashes[dest.name]:
            raise ValueError("input changed while copying")
    before = _inspect(pcb, pro)
    if before.groups.get(net, 0) < 2 or not before.missing[net]:
        raise ValueError("target net missing or already connected")
    # Use the parser directly to avoid pipeline.main reloading a user env file after preflight.
    args = build_parser().parse_args([
        "bench", str(pcb), "--pro", str(pro), "--out", str(out), "--engine", "kicad",
        "--provider", "none", "--routing", "hops", f"--nets={net}", "--ripup-cap", "0",
        "--no-shove-fallback", "--no-angle-repair", "--no-final-cleanup",
    ])
    with (out / "bench.log").open("x") as log, redirect_stdout(log):
        if args.fn(args) != 0:
            raise RuntimeError("routing failed")
    report = json.loads((out / "bench_report.json").read_text())
    routed = out / "routed.kicad_pcb"
    routed_pro = routed.with_suffix(".kicad_pro")
    after = _inspect(routed, routed_pro)
    added = _check_result(before, after, net, report)
    if any(file_sha256(frozen / name) != digest for name, digest in hashes.items()):
        raise ValueError("frozen inputs changed")
    result = {"status": "offline", "net": net, "added": added, "inputs": hashes, "routedDigest": file_sha256(routed),
              "projectDigest": file_sha256(routed_pro), "installation": installation, "runtime": after.identity}
    (out / "offline.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result
