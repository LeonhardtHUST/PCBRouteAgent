"""Strict PCBWorld conversion, single-net routing and independent offline delta checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.engines.kicad.paths import require_pcbworld

from .chain import ViaChain, check_chain, check_options, check_pad_order
from .request import RoutingRequest, load_request, parse_object, task_file
from .runner import run_workboard


def _encode(obj: dict) -> bytes:
    # Compare JSON types as well as values (True == 1 in Python).
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _prepare(task: RoutingRequest, folder: Path) -> dict:
    require_pcbworld()
    from pcb_world.lceda import prepare_board

    files = prepare_board(task.preparation(), folder)
    task.verify_inputs()
    return files


def _check_audit(task: RoutingRequest, offline: dict, delta: dict) -> None:
    plan, audit = delta["plan"], delta["report"]
    counts = {kind: len(plan[kind]) for kind in ("lines", "vias")}
    if (set(plan) != {"unit", "lines", "vias"} or plan["unit"] != "mil"
            or any(type(plan[k]) is not list or n > 1024 for k, n in counts.items())
            or {row["net"] for k in counts for row in plan[k]} != set(task.nets)
            or _encode(audit["added"]) != _encode(counts)
            or type(offline["added"]) is not int or offline["added"] != sum(counts.values())):
        raise ValueError("unexpected delta scope or count")
    if (offline["status"] != "offline" or offline["net"] != task.nets[0]
            or offline["runtime"] != audit["engine"] or not audit["engine"]["cpp_hash"]
            or offline["inputs"]["board.kicad_pcb"] != audit["baselineDigest"]
            or offline["inputs"]["board.kicad_pro"] != audit["rulesDigest"]
            or offline["routedDigest"] != audit["routedDigest"]
            or audit["sourceDigest"] != task.source_digest or audit["snapshotDigest"] != task.snapshot_digest):
        raise ValueError("workboard and delta identities disagree")
    if (audit["airwires"][0] < 1 or audit["airwires"][1] != 0 or audit["padGroups"][0] < 2
            or audit["padGroups"][1] != 1 or audit["drcCounts"][1] > audit["drcCounts"][0]):
        raise ValueError("delta connectivity or DRC failed")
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
    from pcb_world.lceda import extract_delta

    routed = task_file(run, "routing/routed.kicad_pcb", ".kicad_pcb")
    project = task_file(run, "routing/routed.kicad_pro", ".kicad_pro")
    offline = parse_object(task_file(run, "routing/offline.json", ".json").read_bytes())
    if offline.get("viaChain") != (list(via_chain) if via_chain is not None else None):
        raise ValueError("recorded via chain mismatch")
    # PCBWorld reopens the routed geometry under the frozen baseline rules.
    delta = extract_delta(files["baseline"], routed, files["mapping"], list(task.nets))
    _check_audit(task, offline, delta)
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


def plan(request: Path, out: Path, *, via_layer: int | None = None,
         blind_rule: str | None = None, via_chain: ViaChain | None = None) -> dict:
    """Produce only the offline portion of the controller's evidence layout."""
    task = load_request(request)
    via_chain = _routing_chain(task, via_layer, blind_rule, via_chain)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = _prepare(task, out / "conversion")
    layers = parse_object(Path(files["mapping"]).read_bytes()).get("layers", [])
    options = {}
    if via_chain is not None:
        options = dict(prepared=files, via_chain=via_chain)
    elif len(layers) > 2 or via_layer is not None or blind_rule is not None:
        options = dict(prepared=files, via_layer=via_layer, blind_rule=blind_rule)
    run_workboard(Path(files["pcb"]), Path(files["pro"]), task.nets[0], out / "routing", **options)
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
                blind_rule: str | None = None, via_chain: ViaChain | None = None) -> dict:
    """Rebuild a trusted baseline without routing or editing the existing run."""
    task = load_request(request)
    via_chain = _routing_chain(task, via_layer, blind_rule, via_chain)
    mapping = parse_object(task_file(run, "conversion/baseline/mapping.json", ".json").read_bytes())
    identity = task.identity()
    if mapping.get("manualLayer") != task.manual_layer:
        raise ValueError("recorded manualLayer mismatch")
    if any(_encode(mapping.get(key)) != _encode(identity.get(key)) for key in ("manualLayers", "viaChain")):
        raise ValueError("recorded manual chain mismatch")
    recorded = {k: mapping[k] for k in identity if k != "snapshotDigest"}
    recorded["snapshotDigest"] = mapping["digests"]["snapshot.json"]
    if _encode(recorded) != _encode(identity):
        raise ValueError("recorded request identity mismatch")
    stored = parse_object(task_file(run, "delta.json", ".json").read_bytes())
    with TemporaryDirectory() as tmp:
        fresh = _prepare(task, Path(tmp))
        delta = _extract(task, fresh, run, via_layer, blind_rule, via_chain)
    if _encode(stored) != _encode(delta) or load_request(request) != task:
        raise ValueError("recorded delta or request changed")
    return {**task.identity(), "status": "recomputed", "report": delta["report"]}
