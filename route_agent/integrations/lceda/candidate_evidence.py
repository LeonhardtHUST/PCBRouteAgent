"""Read a bundled Connect candidate without routing, loading job code or issuing a receipt."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path

from .planning import _check_audit, _digest, _encode
from .request import load_request, parse_object, task_file

PINNED_FILES = frozenset({"request.json", "source.epcb2", "snapshot.json", "config.json",
                          "host.json", "result.json", "delta.json"})


def inspect_candidate(job: Path, *, pins: dict[str, str], controller: dict, validate: Callable) -> dict:
    """Use a trusted controller request, external raw SHA-256 pins and Connect's agent_evidence.validate.

    This checks the recorded candidate. It does not re-extract the delta or verify a saved board.
    """
    job = job.absolute()
    if job.name != "agent" or job.resolve(strict=True) != job:
        raise ValueError("expected private agent directory")
    if (not isinstance(pins, dict) or pins.keys() != PINNED_FILES or not isinstance(controller, dict)
            or not isinstance(controller.get("agent"), dict) or controller["agent"].get("bundled") is not True):
        raise ValueError("expected bundled controller and complete candidate pins")
    engine = controller["agent"].get("engine")
    if not isinstance(engine, dict):
        raise ValueError("missing controller engine")
    pinned = "sha256" in engine or "cpp_hash" in engine
    if pinned:
        if (not isinstance(engine.get("cpp_hash"), str) or not engine["cpp_hash"].strip()
                or not isinstance(engine.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", engine["sha256"])):
            raise ValueError("incomplete controller engine identity")
    else:
        paths = engine.get("paths")
        if (not isinstance(paths, dict) or not paths or paths.get("PCBWORLD_KICAD_RL_BUILD_DIR")
                or paths.get("PCBWORLD_KICAD_RL_MODULE_DIR")):
            raise ValueError("unbound controller engine")

    def read(name):
        raw = task_file(job, name, Path(name).suffix).read_bytes()
        if hashlib.sha256(raw).hexdigest() != pins[name]:
            raise ValueError(f"stale candidate file: {name}")
        return raw

    try:
        source = read("source.epcb2")
        host = parse_object(read("host.json"))
        snapshot = parse_object(read("snapshot.json"))
        read("request.json")
        read("config.json")
        result = parse_object(read("result.json"))
        delta = parse_object(read("delta.json"))
        # Connect reconstructs exact inputs and checks the before/after inventories, allowed
        # layers, target primitives, plan, reports, workboards and configured engine identity.
        _, receipt = validate(job.parent, controller, host, source)
        boards = receipt["workboards"]
        if receipt["resultDigest"] != pins["result.json"] or boards["delta"] != pins["delta.json"]:
            raise ValueError("candidate changed during validation")
        task = load_request(job / "request.json")
        audit = delta["report"]
        protected = {kind: len(snapshot[kind]) for kind in ("lines", "vias")}
        if (delta.keys() != {"report", "plan"} or audit["empty"] is not False
                or _encode(audit["protected"]) != _encode(protected)
                or _encode(audit.get("copperLayers", [1, 2])) != _encode(snapshot["copperLayers"])
                or not set(task.nets) <= set(snapshot["nets"])):
            raise ValueError("inconsistent candidate scope or protected copper")
        for key in ("airwires", "padGroups", "drcCounts"):
            counts = audit[key]
            if not isinstance(counts, list) or len(counts) != 2 or any(type(v) is not int or v < 0 for v in counts):
                raise ValueError("invalid candidate audit counts")
        offline = task_file(job, "routing/offline.json", ".json").read_bytes()
        if hashlib.sha256(offline).hexdigest() != boards["offline"]:
            raise ValueError("offline report changed during validation")
        report = parse_object(offline)
        if report.get("viaChain") != task.identity().get("viaChain"):
            raise ValueError("recorded via chain mismatch")
        _check_audit(task, report, delta)
        digests = pins | result["evidence"]["files"] | {"routing/offline.json": boards["offline"]}
        if any(_digest(task_file(job, name, Path(name).suffix)) != sha for name, sha in digests.items()):
            raise ValueError("candidate files changed during validation")
        return dict(runId=task.run_id, boardUuid=task.board_uuid, nets=list(task.nets), status="planned",
                    digests=digests, added=audit["added"], protected=protected, enginePinned=pinned)
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError("malformed candidate evidence") from exc
