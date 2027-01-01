"""Strict PCBWorld conversion, single-net routing and independent offline delta checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.engines.kicad.paths import require_pcbworld

from .chain import ViaChain, check_chain, check_options, check_pad_order
from .constraints import hard_reference
from .electrical import layout_score, routing_options
from .multi import check_uniform_rules
from .request import RoutingRequest, load_request, parse_object, task_file
from .runner import run_workboard, source_spacing_errors


def _encode(obj: dict) -> bytes:
    # Compare JSON types as well as values (True == 1 in Python).
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _prepare(task: RoutingRequest, folder: Path) -> dict:
    require_pcbworld()
    from .world_api import prepare_board

    files = prepare_board(task.preparation(), folder)
    task.verify_inputs()
    return files


def _check_options(expected, *records):
    if any(_encode(routing_options(record)) != _encode(routing_options(expected)) for record in records):
        raise ValueError("frozen routing options mismatch")


def _check_score(task, geometry, offline, delta):
    _check_options(task.identity(), geometry)
    if (task.electrical_intent is not None
            and _encode(offline.get("layoutScore")) != _encode(layout_score(delta["plan"], geometry))):
        raise ValueError("layout score mismatch")


def _check_audit(task: RoutingRequest, offline: dict, delta: dict) -> None:
    plan, audit = delta["plan"], delta["report"]
    multi = bool(task.net_routes)
    _check_options(task.identity(), offline, audit)
    if ("layoutScore" in offline) != (task.electrical_intent is not None):
        raise ValueError("unexpected or missing layout score")
    counts = {kind: len(plan[kind]) for kind in ("lines", "vias")}
    if (set(plan) != {"unit", "lines", "vias"} or plan["unit"] != "mil"
            or any(type(plan[k]) is not list or n > 1024 for k, n in counts.items())
            or {row["net"] for k in counts for row in plan[k]} != set(task.nets)
            or _encode(audit["added"]) != _encode(counts)
            or type(offline["added"]) is not int or offline["added"] != sum(counts.values())):
        raise ValueError("unexpected delta scope or count")
    if (offline["status"] != "offline"
            or (offline.get("nets") != list(task.nets) if multi else offline.get("net") != task.nets[0])
            or offline["runtime"] != audit["engine"] or not audit["engine"]["cpp_hash"]
            or offline["inputs"]["board.kicad_pcb"] != audit["baselineDigest"]
            or offline["inputs"]["board.kicad_pro"] != audit["rulesDigest"]
            or offline["routedDigest"] != audit["routedDigest"]
            or audit["sourceDigest"] != task.source_digest or audit["snapshotDigest"] != task.snapshot_digest):
        raise ValueError("workboard and delta identities disagree")
    if (audit["airwires"][0] < len(task.nets) or audit["airwires"][1] != 0
            or audit["padGroups"][0] < 2 * len(task.nets)
            or audit["padGroups"][1] != len(task.nets) or audit["drcCounts"][1] > audit["drcCounts"][0]):
        raise ValueError("delta connectivity or DRC failed")
    if "sourceSpacingAudit" in audit or "sourceSpacingAudit" in offline:
        if (not multi or "sourceSpacingAudit" not in audit or "sourceSpacingAudit" not in offline
                or _encode(audit["sourceSpacingAudit"]) != _encode(offline["sourceSpacingAudit"])):
            raise ValueError("source spacing audit mismatch")
        source_spacing_errors(audit["sourceSpacingAudit"])
        if [audit["sourceSpacingAudit"][key]["conservativeViolations"] for key in ("before", "after")] != audit["drcCounts"]:
            raise ValueError("source spacing audit totals disagree")
    if multi:
        expected = task.identity()["netRoutes"]
        evidence = audit.get("perNet")
        if (_encode(audit.get("netRoutes")) != _encode(expected) or _encode(offline.get("netRoutes")) != _encode(expected)
                or not isinstance(evidence, dict) or set(evidence) != set(task.nets)
                or _encode(offline.get("perNet")) != _encode(evidence)):
            raise ValueError("multinet intent or connectivity evidence mismatch")
        for item in evidence.values():
            if (set(item) != {"airwires", "padGroups"}
                    or any(type(v) is not list or len(v) != 2 or any(type(c) is not int for c in v) for v in item.values())
                    or item["airwires"][0] < 1 or item["airwires"][1] != 0
                    or item["padGroups"][0] < 2 or item["padGroups"][1] != 1):
                raise ValueError("target net incomplete")
        for key in ("airwires", "padGroups"):
            if [sum(item[key][i] for item in evidence.values()) for i in (0, 1)] != audit[key]:
                raise ValueError("multinet connectivity totals disagree")
    elif any(key in report for key in ("netRoutes", "perNet") for report in (audit, offline)):
        raise ValueError("unexpected multinet evidence")
    if task.manual_layers is not None:
        for key in ("manualLayers", "viaChain"):
            if _encode(audit.get(key)) != _encode(task.identity()[key]) or _encode(offline.get(key)) != _encode(task.identity()[key]):
                raise ValueError("frozen via chain audit mismatch")
        if check_chain(delta, task.via_chain) != task.manual_layers:
            raise ValueError("frozen inner layer mismatch")
    elif "manualLayers" in offline or "manualLayers" in audit or "viaChain" in audit:
        raise ValueError("unexpected frozen chain intent")


def _routing_chain(task: RoutingRequest, via_layer, blind_rule, via_chain):
    """Use frozen intent by default and reject a conflicting command."""
    if task.net_routes and any(value is not None for value in (via_layer, blind_rule, via_chain)):
        raise ValueError("netRoutes conflicts with command routing intent")
    check_options(via_chain, via_layer, blind_rule, task.manual_layer)
    if task.via_chain is not None:
        if via_chain is not None and list(via_chain) != list(task.via_chain):
            raise ValueError("via chain conflicts with frozen request")
        via_chain = task.via_chain
    check_options(via_chain, via_layer, blind_rule, task.manual_layer)
    if task.manual_layer is not None and (type(via_layer) is not int or via_layer != task.manual_layer):
        raise ValueError("manualLayer requires a matching via_layer")
    return via_chain


def _extract(task: RoutingRequest, files: dict, run: Path, via_layer: int | None,
             blind_rule: str | None, via_chain: ViaChain | None) -> dict:
    from .world_api import extract_delta

    routed = task_file(run, "routing/routed.kicad_pcb", ".kicad_pcb")
    project = task_file(run, "routing/routed.kicad_pro", ".kicad_pro")
    offline = parse_object(task_file(run, "routing/offline.json", ".json").read_bytes())
    if offline.get("viaChain") != (list(via_chain) if via_chain is not None else None):
        raise ValueError("recorded via chain mismatch")
    # PCBWorld reopens the routed geometry under the frozen baseline rules.
    delta = extract_delta(files["baseline"], routed, files["mapping"], list(task.nets))
    _check_audit(task, offline, delta)
    if task.net_routes:
        geometry = parse_object(Path(files["geometry"]).read_bytes())
        _check_net_routes(task, delta, geometry)
        _check_score(task, geometry, offline, delta)
    else:
        _check_layer(delta, via_layer, blind_rule, via_chain)
    if via_chain is not None:
        check_pad_order(delta, via_chain, parse_object(Path(files["geometry"]).read_bytes()))
    if _digest(routed) != offline["routedDigest"] or _digest(project) != offline["projectDigest"]:
        raise ValueError("routed board or project changed")
    audit = delta["report"]
    for name, expected in (("board.epcb2", task.source_digest), ("snapshot.json", task.snapshot_digest),
                           ("board.kicad_pcb", audit["baselineDigest"]), ("board.kicad_pro", audit["rulesDigest"])):
        original = task_file(run, f"conversion/baseline/{name}", Path(name).suffix)
        if _digest(original) != expected:
            raise ValueError("archived baseline changed")
    task.verify_inputs()
    return delta


def _check_layer(delta: dict, via_layer: int | None, blind_rule: str | None,
                 via_chain: ViaChain | None = None) -> None:
    check_options(via_chain, via_layer, blind_rule)
    if via_chain is not None:
        check_chain(delta, via_chain)
        return
    if blind_rule is not None:
        vias = delta["plan"]["vias"]
        if (via_layer is None or not isinstance(blind_rule, str) or not blind_rule.strip() or not vias
                or any(v.get("blindRule") != blind_rule or via_layer not in v["layers"] for v in vias)):
            raise ValueError("requested blind via rule missing from verified route")
    if via_layer is None:
        return
    layers = delta["report"].get("copperLayers", [1, 2])
    if (type(via_layer) is not int or via_layer not in layers
            or not any(type(t.get("layer")) is int and t["layer"] == via_layer for t in delta["plan"]["lines"])):
        raise ValueError("requested LCEDA layer missing from verified route")


def _check_net_routes(task: RoutingRequest, delta: dict, geometry: dict) -> None:
    """Check each net's copper against its own frozen layer permission."""
    if _encode(geometry.get("netRoutes")) != _encode(task.identity()["netRoutes"]):
        raise ValueError("multinet geometry intent mismatch")
    stack = [row["id"] for row in geometry["copper_layers"]]
    if delta["report"].get("copperLayers", [1, 2]) != stack:
        raise ValueError("multinet stack evidence mismatch")
    if "template" not in geometry["rules"]:
        check_uniform_rules(geometry, delta["plan"])
    auto = set(geometry["rules"]["routing_layers"])
    for route in task.net_routes:
        plan = {kind: [row for row in delta["plan"][kind] if row["net"] == route.net]
                for kind in ("lines", "vias")}
        individual = {"plan": plan, "report": {"copperLayers": stack}}
        allowed = {1, 2, route.manual_layer} if route.manual_layer is not None else auto
        if route.manual_layers is not None:
            allowed = {1, 2, *route.manual_layers}
            if check_chain(individual, route.via_chain) != route.manual_layers:
                raise ValueError("requested chain layers differ")
            check_pad_order(individual, route.via_chain, geometry)
        elif route.manual_layer is not None:
            _check_layer(individual, route.manual_layer, None)
        if (any(row["layer"] not in allowed for row in plan["lines"])
                or any(row.get("blindRule") and not set(row["layers"]) <= allowed for row in plan["vias"])):
            raise ValueError("net uses an unauthorized layer")


def plan(request: Path, out: Path, *, via_layer: int | None = None,
         blind_rule: str | None = None, via_chain: ViaChain | None = None, evaluate=None) -> dict:
    """Produce only the offline portion of the controller's evidence layout."""
    task = load_request(request)
    via_chain = _routing_chain(task, via_layer, blind_rule, via_chain)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = _prepare(task, out / "conversion")
    layers = parse_object(Path(files["mapping"]).read_bytes()).get("layers", [])
    options = {}
    if task.net_routes:
        options = dict(prepared=files)
    elif via_chain is not None:
        options = dict(prepared=files, via_chain=via_chain)
    elif len(layers) > 2 or via_layer is not None or blind_rule is not None:
        options = dict(prepared=files, via_layer=via_layer, blind_rule=blind_rule)
    if evaluate is not None:
        options["evaluate"] = evaluate
    net = task.nets if task.net_routes else task.nets[0]
    run_workboard(Path(files["pcb"]), Path(files["pro"]), net, out / "routing", **options)
    delta = _extract(task, files, out, via_layer, blind_rule, via_chain)
    raw = _encode(delta)
    if load_request(request) != task:
        raise ValueError("request changed")
    pending = out / "delta.tmp"
    with pending.open("xb") as stream:
        stream.write(raw)
    pending.replace(out / "delta.json")
    return {**task.identity(), "status": "planned", "plan": delta["plan"], "report": delta["report"]}


def verify_plan(request: Path, run: Path, *, via_layer: int | None = None,
                blind_rule: str | None = None, via_chain: ViaChain | None = None,
                geometry_sha256: str | None = None) -> dict:
    """Rebuild the baseline and optionally bind the geometry consumed by a follow-up study."""
    task = load_request(request)
    via_chain = _routing_chain(task, via_layer, blind_rule, via_chain)
    mapping = parse_object(task_file(run, "conversion/baseline/mapping.json", ".json").read_bytes())
    identity = task.identity()
    _check_options(identity, mapping)
    if mapping.get("manualLayer") != task.manual_layer:
        raise ValueError("recorded manualLayer mismatch")
    if any(_encode(mapping.get(key)) != _encode(identity.get(key)) for key in ("manualLayers", "viaChain", "netRoutes")):
        raise ValueError("recorded manual chain mismatch")
    recorded = {k: mapping[k] for k in identity if k != "snapshotDigest"}
    recorded["snapshotDigest"] = mapping["digests"]["snapshot.json"]
    if _encode(recorded) != _encode(identity):
        raise ValueError("recorded request identity mismatch")
    stored = parse_object(task_file(run, "delta.json", ".json").read_bytes())
    with TemporaryDirectory() as tmp:
        fresh = _prepare(task, Path(tmp))
        if geometry_sha256 is not None and _digest(Path(fresh["geometry"])) != geometry_sha256:
            raise ValueError("study geometry differs from independent conversion")
        if task.electrical_intent and any(map(hard_reference, task.electrical_intent["nets"].values())):
            archived = task_file(run, "conversion/baseline/board.geometry.json", ".json")
            expected = _digest(Path(fresh["geometry"]))
            if mapping["digests"].get(archived.name) != expected or _digest(archived) != expected:
                raise ValueError("archived electrical geometry changed")
        delta = _extract(task, fresh, run, via_layer, blind_rule, via_chain)
    if _encode(stored) != _encode(delta) or load_request(request) != task:
        raise ValueError("recorded delta or request changed")
    return {**task.identity(), "status": "recomputed", "report": delta["report"]}
