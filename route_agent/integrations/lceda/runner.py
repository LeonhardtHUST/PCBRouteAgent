"""Route a frozen KiCad workboard. No editor operations or write plans."""
from __future__ import annotations

import json
import math
import re
import shutil
from collections import Counter
from contextlib import closing, redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from route_agent.engines.kicad import paths
from route_agent.engines.kicad.evaluator import DEFAULT_CHECK_ANGLE

from .chain import ViaChain, check_chain, check_options, check_pad_order
from .electrical import layout_score, routing_options
from .request import parse_net_routes, validate_net
from .reviewed import configured


@dataclass
class BoardState:
    identity: dict
    copper: Counter
    groups: dict[str, int]
    missing: Counter
    angles: Counter
    layers: tuple[str, ...] = ("F.Cu", "B.Cu")


def _inspect(board: Path, project: Path, blind_spans=()) -> BoardState:
    from eval.metrics import _ALLOWED_ANGLES, _check_routing_angles

    from route_agent.engines.kicad import PLUGIN

    with closing(PLUGIN.open_driver(str(board), str(project))) as driver:
        identity = paths.require_runtime_identity(driver.e)
        layers = tuple(driver.layer_names())
        if (driver.info().rules_source != "kicad_pro" or len(layers) not in range(2, 21, 2)
                or layers != ("F.Cu", *(f"In{i}.Cu" for i in range(1, len(layers) - 1)), "B.Cu")):
            raise ValueError("expected a supported signal board with loaded project rules")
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
        allowed = {(driver.lm.board(a), driver.lm.board(b)) for a, b in (("F.Cu", "B.Cu"), *blind_spans)}
        for v in driver.e.get_vias():
            span = (getattr(v, "top_layer", None), getattr(v, "bottom_layer", None))
            if span not in allowed:
                raise ValueError("unsupported via span")
            copper[names[v.net_code], "via", span, v.x_mm, v.y_mm, v.diameter_mm, v.drill_mm] += 1
        groups = {names[k]: count for k, count in driver.pad_groups().items() if k > 0}
        # The score truncates violation details. Recompute the complete multiset
        # on each open, keyed by stable net names rather than transient net codes.
        check = _check_routing_angles(driver.e, _ALLOWED_ANGLES[DEFAULT_CHECK_ANGLE])
        angles = Counter((v["net_name"], v["layer"], v["x_mm"], v["y_mm"], v["angle_deg"])
                         for v in check["violations"])
        if check["n_violations"] != angles.total():
            raise ValueError("incomplete angle evidence")
        return BoardState(identity, copper, groups, Counter(names[r.net_code] for r in driver.ratsnest()), angles, layers)


def source_spacing_errors(audit: dict) -> int:
    """Validate exact source Track–Track DRC evidence alongside the conservative score."""
    fields = {"ruleSha256", "trackTrackClearanceMm", "conservativeClearanceMm"}
    counts = {"conservativeRuleErrors", "sourceRuleErrors", "conservativeViolations", "sourceViolations",
              "suppressedTrackTrackErrors", "suppressedTrackTrackViolations"}
    if not isinstance(audit, dict) or set(audit) != {"before", "after"}:
        raise ValueError("invalid source spacing audit")
    for row in audit.values():
        if (not isinstance(row, dict) or set(row) != fields | counts
                or not isinstance(row["ruleSha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["ruleSha256"])
                or any(type(row[key]) not in (int, float) or not math.isfinite(row[key])
                       for key in fields - {"ruleSha256"})
                or not 0 < row["trackTrackClearanceMm"] < row["conservativeClearanceMm"]
                or any(type(row[key]) is not int or row[key] < 0 for key in counts)):
            raise ValueError("invalid source spacing audit")
        if (row["conservativeRuleErrors"] - row["sourceRuleErrors"] != row["suppressedTrackTrackErrors"]
                or row["conservativeViolations"] - row["sourceViolations"] != row["suppressedTrackTrackViolations"]
                or row["suppressedTrackTrackErrors"] > row["suppressedTrackTrackViolations"]
                or row["conservativeRuleErrors"] > row["conservativeViolations"]
                or row["sourceRuleErrors"] > row["sourceViolations"]):
            raise ValueError("source spacing counts disagree")
    before, after = audit["before"], audit["after"]
    if (any(before[key] != after[key] for key in fields) or after["sourceRuleErrors"]
            or after["conservativeViolations"] > before["conservativeViolations"]
            or after["conservativeRuleErrors"] > before["conservativeRuleErrors"]):
        raise ValueError("source spacing rule or DRC failed")
    return after["conservativeRuleErrors"]


def _check_result(before: BoardState, after: BoardState, net: str | tuple[str, ...], report: dict,
                  *, source_spacing: dict | None = None) -> int:
    targets = {net} if isinstance(net, str) else set(net)
    if before.layers != after.layers:
        raise ValueError("copper stack changed")
    if before.identity != after.identity:
        raise ValueError("engine identity changed")
    if sorted(row["net_name"] for row in report["per_net"]) != sorted(targets):
        raise ValueError("unexpected work set")
    if any(after.groups.get(name) != 1 or after.missing[name] for name in targets):
        raise ValueError("target net incomplete")
    for old, new in ((before.groups, after.groups), (before.missing, after.missing)):
        if any(old.get(k) != new.get(k) for k in old.keys() | new.keys() if k not in targets):
            raise ValueError("non-target connectivity changed")
    if before.copper - after.copper:
        raise ValueError("existing copper changed")
    added = after.copper - before.copper
    if ({item[0] for item in added} != targets
            or any(count != 1 or item in before.copper for item, count in added.items())):
        raise ValueError("invalid copper additions")
    score = report["summary"]["score"]
    if source_spacing is not None and len(targets) < 2:
        raise ValueError("source spacing audit requires multinet verification")
    rule_errors = 0 if source_spacing is None else source_spacing_errors(source_spacing)
    if (type(score["drv_rule_errors"]) is not int or score["drv_rule_errors"] != rule_errors
            or score.get("check_angle") != DEFAULT_CHECK_ANGLE
            or type(score["track_angle_drv"]) is not int or score["track_angle_drv"] != after.angles.total()
            or before.angles != after.angles):
        raise ValueError("saved board failed rule or angle checks")
    return added.total()


def run_workboard(board: Path, project: Path, net: str | tuple[str, ...], out: Path, *,
                  prepared: dict | None = None, via_layer: int | None = None,
                  blind_rule: str | None = None, via_chain: ViaChain | None = None, evaluate=None) -> dict:
    """Create a new private run. Only publish offline.json after reopening the saved board."""
    nets = (validate_net(net),) if isinstance(net, str) else tuple(validate_net(name) for name in net)
    if not 1 <= len(nets) <= 32 or len(nets) != len(set(nets)):
        raise ValueError("invalid work set")
    multi = len(nets) > 1
    evaluate = configured(prepared, evaluate)
    if evaluate is not None and not multi:
        raise ValueError("joint feedback requires multiple nets")
    if multi and (prepared is None or any(value is not None for value in (via_layer, blind_rule, via_chain))):
        raise ValueError("multinet requires a frozen per-net routing request")
    check_options(via_chain, via_layer, blind_rule)
    if via_chain is not None and prepared is None:
        raise ValueError("via_chain requires a frozen LCEDA request")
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
    spans = []
    manual_layers = None
    routes = None
    if prepared is not None:
        geom = json.loads(Path(prepared["geometry"]).read_bytes())
        if multi:
            routes = [route.identity() for route in parse_net_routes(nets, geom.get("netRoutes"))]
        elif "netRoutes" in geom:
            raise ValueError("unexpected multinet routing intent")
        frozen_chain = geom.get("viaChain")
        manual_layers = geom.get("manualLayers")
        if frozen_chain is not None or manual_layers is not None:
            if (frozen_chain is None or manual_layers is None
                    or (via_chain is not None and list(via_chain) != frozen_chain)):
                raise ValueError("frozen chain mismatch")
            via_chain = frozen_chain
            check_options(via_chain, via_layer, blind_rule, geom.get("manualLayer"))
        names = {layer["id"]: layer["name"] for layer in geom["copper_layers"]}
        spans = [(names[a], names[b]) for a, b in geom["rules"].get("blind_vias", {}).values()]
    before = _inspect(pcb, pro, spans)
    if any(before.groups.get(name, 0) < 2 or not before.missing[name] for name in nets):
        raise ValueError("target net missing or already connected")
    routed = out / "routed.kicad_pcb"
    routed_pro = routed.with_suffix(".kicad_pro")
    source_spacing = None
    if multi:
        from route_agent.engines.kicad.evaluator import official_score

        from .multi import route_multi
        from .world_api import extract_delta

        with (out / "bench.log").open("x") as log, redirect_stdout(log):
            candidate = route_multi(prepared, pcb, pro, routes, evaluate=evaluate)
            delta = extract_delta(prepared["baseline"], candidate, prepared["mapping"], list(nets))
            if delta["report"].get("netRoutes") != routes:
                raise ValueError("frozen multinet intent mismatch")
            source_spacing = delta["report"].get("sourceSpacingAudit")
            shutil.copyfile(candidate, routed)
            shutil.copyfile(pro, routed_pro)
            score = official_score(str(routed), str(routed_pro))
        targets = sorted({row["net"] for kind in ("lines", "vias") for row in delta["plan"][kind]})
        report = {"per_net": [{"net_name": name} for name in targets], "summary": {"score": score}}
        if source_spacing is not None:
            report["summary"]["sourceSpacingAudit"] = source_spacing
        (out / "bench_report.json").write_text(json.dumps(report, allow_nan=False))
    elif prepared is not None:
        from route_agent.engines.kicad.evaluator import official_score

        from .world_api import route_prepared

        # Only the frozen LCEDA conversion binds native layer IDs and permissions.
        with (out / "bench.log").open("x") as log, redirect_stdout(log):
            options = dict(via_layer=via_layer, blind_rule=blind_rule)
            if via_chain is not None:
                check_options(via_chain, manual_layer=geom.get("manualLayer"))
                options["via_chain"] = via_chain
            delta = route_prepared(dict(prepared, pcb=str(pcb), pro=str(pro)), **options)
            if via_chain is not None:
                used = check_chain(delta, via_chain)
                if manual_layers is not None and (
                        list(used) != manual_layers
                        or delta["report"].get("manualLayers") != manual_layers
                        or delta["report"].get("viaChain") != list(via_chain)):
                    raise ValueError("frozen chain layer mismatch")
                check_pad_order(delta, via_chain, geom)
            (pcb.parent / routed.name).rename(routed)
            shutil.copyfile(pro, routed_pro)
            score = official_score(str(routed), str(routed_pro))
        targets = sorted({row["net"] for kind in ("lines", "vias") for row in delta["plan"][kind]})
        report = {"per_net": [{"net_name": name} for name in targets], "summary": {"score": score}}
        (out / "bench_report.json").write_text(json.dumps(report, allow_nan=False))
    else:
        if via_layer is not None or blind_rule is not None or len(before.layers) != 2:
            raise ValueError("multilayer routing requires a frozen LCEDA request")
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
    after = _inspect(routed, routed_pro, spans)
    added = _check_result(before, after, nets, report, source_spacing=source_spacing)
    if any(file_sha256(frozen / name) != digest for name, digest in hashes.items()):
        raise ValueError("frozen inputs changed")
    result = {"status": "offline", "added": added, "inputs": hashes, "routedDigest": file_sha256(routed),
              "projectDigest": file_sha256(routed_pro), "installation": installation, "runtime": after.identity}
    if multi:
        per_net = {name: {"airwires": [before.missing[name], after.missing[name]],
                          "padGroups": [before.groups[name], after.groups[name]]} for name in nets}
        if per_net != delta["report"].get("perNet"):
            raise ValueError("multinet connectivity evidence differs")
        result.update(nets=list(nets), netRoutes=routes, perNet=per_net)
        if source_spacing is not None:
            result["sourceSpacingAudit"] = source_spacing
    else:
        result["net"] = nets[0]
    if prepared is not None:
        result.update(routing_options(geom))
        if "electricalIntent" in geom:
            if not multi:
                raise ValueError("electricalIntent requires multinet routing")
            result["layoutScore"] = layout_score(delta["plan"], geom)
    if via_chain is not None:
        result["viaChain"] = list(via_chain)
        if manual_layers is not None:
            result["manualLayers"] = manual_layers
    (out / "offline.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result
