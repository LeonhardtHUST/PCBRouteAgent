"""Validate the v1 controller envelope in a private task directory.

The PCBWorld converter must separately reconcile the document UUID, geometry
and host snapshot. Matching file hashes alone cannot establish board identity.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from .electrical import OPTIONS, validate_intent


class RequestError(ValueError):
    """Invalid request or changed input. Never emit a plan for this task."""


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise RequestError(f"invalid {field}")
    return value


def validate_net(value: object) -> str:
    net = _text(value, "net")
    if net.isdecimal() or "," in net:
        raise RequestError("ambiguous target net")
    return net


def _regular_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise RequestError("expected a private regular file")


def task_file(root: Path, name: str, suffix: str) -> Path:
    # Require portable paths so a Windows drive, UNC path or alternate stream
    # cannot acquire a different meaning after the job is copied.
    parts = name.split("/")
    if "\\" in name or ":" in name or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts):
        raise RequestError("invalid task-relative path")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise RequestError("linked task input")
    if path.suffix.lower() != suffix:
        raise RequestError("wrong task input suffix")
    _regular_file(path)
    return path


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise RequestError("duplicate JSON field")
    return result


def _reject_constant(_: str) -> NoReturn:
    raise RequestError("non-finite JSON constant")


def parse_object(raw: bytes) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise RequestError("invalid JSON input") from exc
    if not isinstance(obj, dict):
        raise RequestError("expected JSON object")
    return obj


def _source_digest(path: Path) -> str:
    with path.open("rb") as stream:
        if not stream.peek(1):
            raise RequestError("empty PCB source")
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class NetRoute:
    net: str
    manual_layer: int | None = None
    manual_layers: tuple[int, int] | None = None
    via_chain: tuple[str, str, str] | None = None

    def identity(self) -> dict:
        result = {"net": self.net}
        if self.manual_layer is not None:
            result["manualLayer"] = self.manual_layer
        if self.manual_layers is not None:
            result.update(manualLayers=list(self.manual_layers), viaChain=list(self.via_chain))
        return result


def _layer_intent(data: dict):
    manual = data.get("manualLayer")
    if "manualLayer" in data and (type(manual) is not int or not 15 <= manual <= 46):
        raise RequestError("invalid manualLayer")
    layers, chain = None, None
    if data.keys() & {"manualLayers", "viaChain"}:
        if "manualLayer" in data or not {"manualLayers", "viaChain"} <= data.keys():
            raise RequestError("manualLayers and viaChain must be supplied together")
        raw_layers, raw_chain = data["manualLayers"], data["viaChain"]
        if (not isinstance(raw_layers, list) or len(raw_layers) != 2
                or any(type(i) is not int or not 15 <= i <= 46 for i in raw_layers)
                or len(set(raw_layers)) != 2):
            raise RequestError("invalid manualLayers")
        if not isinstance(raw_chain, list) or len(raw_chain) != 3:
            raise RequestError("invalid viaChain")
        chain = tuple(_text(rule, "viaChain rule") for rule in raw_chain)
        if len(set(chain)) != 3:
            raise RequestError("duplicate viaChain rule")
        layers = tuple(raw_layers)
    return manual, layers, chain


def parse_net_routes(nets: tuple[str, ...], raw: object) -> tuple[NetRoute, ...]:
    if not 2 <= len(nets) <= 32 or not isinstance(raw, list) or len(raw) != len(nets):
        raise RequestError("expected ordered netRoutes for 2 to 32 target nets")
    routes = []
    for net, item in zip(nets, raw, strict=True):
        if (not isinstance(item, dict) or item.get("net") != net
                or item.keys() - {"net", "manualLayer", "manualLayers", "viaChain"}):
            raise RequestError("invalid or misordered netRoutes")
        routes.append(NetRoute(net, *_layer_intent(item)))
    return tuple(routes)


@dataclass(frozen=True)
class RoutingRequest:
    run_id: str
    board_uuid: str
    nets: tuple[str, ...]
    source_digest: str
    source_path: Path
    snapshot_path: Path
    snapshot_digest: str
    task_dir: Path
    manual_layer: int | None = None
    manual_layers: tuple[int, int] | None = None
    via_chain: tuple[str, str, str] | None = None
    net_routes: tuple[NetRoute, ...] = ()
    electrical_intent: dict | None = None
    fabrication_profile: str | None = None

    def identity(self) -> dict:
        return {**({"manualLayer": self.manual_layer} if self.manual_layer is not None else {}),
                **({"manualLayers": list(self.manual_layers), "viaChain": list(self.via_chain)}
                   if self.manual_layers is not None else {}),
                **({"netRoutes": [route.identity() for route in self.net_routes]} if self.net_routes else {}),
                **({"electricalIntent": self.electrical_intent} if self.electrical_intent is not None else {}),
                **({"fabricationProfile": self.fabrication_profile} if self.fabrication_profile is not None else {}),
                "schemaVersion": 1, "runId": self.run_id, "boardUuid": self.board_uuid,
                "nets": list(self.nets), "sourceDigest": self.source_digest, "snapshotDigest": self.snapshot_digest}

    def preparation(self) -> dict:
        """Pass the validated values directly to PCBWorld, including the observed snapshot hash."""
        return {**self.identity(), "taskDir": str(self.task_dir),
                "sourcePath": self.source_path.relative_to(self.task_dir).as_posix(),
                "snapshotPath": self.snapshot_path.relative_to(self.task_dir).as_posix()}

    def verify_inputs(self) -> None:
        """Recheck file boundaries and exact bytes before publishing a result."""
        try:
            if self.task_dir.resolve(strict=True) != self.task_dir:
                raise RequestError("task directory changed")
            for path, suffix in ((self.source_path, ".epcb2"), (self.snapshot_path, ".json")):
                task_file(self.task_dir, path.relative_to(self.task_dir).as_posix(), suffix)
            if _source_digest(self.source_path) != self.source_digest:
                raise RequestError("source digest mismatch")
            if hashlib.sha256(self.snapshot_path.read_bytes()).hexdigest() != self.snapshot_digest:
                raise RequestError("snapshot digest mismatch")
        except (OSError, RuntimeError) as exc:
            raise RequestError("cannot recheck task inputs") from exc


def load_request(request_path: str | Path) -> RoutingRequest:
    """Load a frozen job. sourceDigest is lowercase SHA-256 hex over raw PCB bytes."""
    path = Path(request_path)
    try:
        _regular_file(path)
        root = path.parent.resolve(strict=True)
        data = parse_object(path.read_bytes())
        optional = {"manualLayer", "manualLayers", "viaChain", "netRoutes", *OPTIONS}
        if set(data) - optional != {"schemaVersion", "runId", "boardUuid", "nets", "sourceDigest", "sourcePath", "snapshotPath"}:
            raise RequestError("unexpected or missing request fields")
        if type(data["schemaVersion"]) is not int or data["schemaVersion"] != 1:
            raise RequestError("unsupported schemaVersion")
        manual, layers, chain = _layer_intent(data)
        nets = data["nets"]
        if not isinstance(nets, list) or not 1 <= len(nets) <= 32:
            raise RequestError("expected 1 to 32 named target nets")
        names = tuple(validate_net(net) for net in nets)
        if len(set(names)) != len(names):
            raise RequestError("duplicate target net")
        routes = ()
        if len(names) > 1 or "netRoutes" in data:
            if manual is not None or layers is not None:
                raise RequestError("netRoutes conflicts with global routing intent")
            routes = parse_net_routes(names, data.get("netRoutes"))
        if "electricalIntent" in data:
            if not routes:
                raise RequestError("electricalIntent requires multinet routing")
            try:
                validate_intent(data["electricalIntent"], names)
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
        if "fabricationProfile" in data and (data["fabricationProfile"] != "jlc-hdi-1"
                or not (chain or any(r.via_chain for r in routes))):
            raise RequestError("expected a first-order HDI chain")
        source = task_file(root, _text(data["sourcePath"], "sourcePath"), ".epcb2")
        snapshot = task_file(root, _text(data["snapshotPath"], "snapshotPath"), ".json")
        if snapshot.samefile(path):
            raise RequestError("snapshot aliases request")
        digest = _source_digest(source)
        if digest != data["sourceDigest"]:
            raise RequestError("source digest mismatch")
        raw = snapshot.read_bytes()
        parse_object(raw)
        return RoutingRequest(
            run_id=_text(data["runId"], "runId"), board_uuid=_text(data["boardUuid"], "boardUuid"),
            nets=names, source_digest=digest, source_path=source, snapshot_path=snapshot,
            snapshot_digest=hashlib.sha256(raw).hexdigest(), task_dir=root, manual_layer=manual,
            manual_layers=layers, via_chain=chain, net_routes=routes,
            electrical_intent=data.get("electricalIntent"), fabrication_profile=data.get("fabricationProfile"),
        )
    except (OSError, RuntimeError) as exc:
        raise RequestError("cannot read task inputs") from exc
