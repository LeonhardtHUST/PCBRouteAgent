"""Strict PCBWorld conversion, single-net routing and independent offline delta checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.engines.kicad.paths import require_pcbworld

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


def _extract(task: RoutingRequest, files: dict, run: Path) -> dict:
    from pcb_world.lceda import extract_delta

    routed = task_file(run, "routing/routed.kicad_pcb", ".kicad_pcb")
    project = task_file(run, "routing/routed.kicad_pro", ".kicad_pro")
    offline = parse_object(task_file(run, "routing/offline.json", ".json").read_bytes())
    # PCBWorld reopens the routed geometry under the frozen baseline rules.
    delta = extract_delta(files["baseline"], routed, files["mapping"], list(task.nets))
    _check_audit(task, offline, delta)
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


def plan(request: Path, out: Path) -> dict:
    """Produce only the offline portion of the controller's evidence layout."""
    task = load_request(request)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = _prepare(task, out / "conversion")
    run_workboard(Path(files["pcb"]), Path(files["pro"]), task.nets[0], out / "routing")
    delta = _extract(task, files, out)
    raw = _encode(delta)
    if load_request(request) != task:
        raise ValueError("request changed")
    pending = out / "delta.tmp"
    with pending.open("xb") as stream:
        stream.write(raw)
    pending.replace(out / "delta.json")
    return {**task.identity(), "status": "planned", "plan": delta["plan"], "report": delta["report"]}


def verify_plan(request: Path, run: Path) -> dict:
    """Rebuild a trusted baseline without routing or editing the existing run."""
    task = load_request(request)
    mapping = parse_object(task_file(run, "conversion/baseline/mapping.json", ".json").read_bytes())
    identity = task.identity()
    recorded = {k: mapping[k] for k in identity if k != "snapshotDigest"}
    recorded["snapshotDigest"] = mapping["digests"]["snapshot.json"]
    if _encode(recorded) != _encode(identity):
        raise ValueError("recorded request identity mismatch")
    stored = parse_object(task_file(run, "delta.json", ".json").read_bytes())
    with TemporaryDirectory() as tmp:
        fresh = _prepare(task, Path(tmp))
        delta = _extract(task, fresh, run)
    if _encode(stored) != _encode(delta) or load_request(request) != task:
        raise ValueError("recorded delta or request changed")
    return {**task.identity(), "status": "recomputed", "report": delta["report"]}
