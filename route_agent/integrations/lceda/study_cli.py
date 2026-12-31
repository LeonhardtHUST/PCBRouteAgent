"""Fixed offline transport for Connect physics studies."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryFile

from .evidence_gate import fingerprint
from .request import parse_object, task_file
from .study import CONNECT_ROOT, evaluate_candidates

_MAX_JSON = 4 * 1024**2
_MAX_PAIRS = 64


def _json(stream) -> dict:
    raw = stream.read(_MAX_JSON + 1)
    if len(raw) > _MAX_JSON:
        raise ValueError("physics JSON exceeds 4 MiB")
    data = parse_object(raw)
    fingerprint(data)  # Includes overflowed exponents, lossy integers and unpaired surrogates.
    return data


def _read(path: Path) -> tuple[dict, int]:
    if path.resolve() != Path(os.path.abspath(path)):
        raise ValueError("linked study input")
    with task_file(path.parent, path.name, ".json").open("rb") as stream:
        return _json(stream), stream.tell()


def _write(path: Path, data: dict) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


class _Connect:
    def __init__(self, out: Path):
        root = Path(os.environ.get("LCEDA_CONNECT_ROOT", CONNECT_ROOT))
        entry = root / "dist/cli.mjs"
        node = shutil.which("node")
        if not root.is_absolute() or not entry.is_file() or not node or not Path(node).is_absolute():
            raise ValueError("expected Node and an absolute Connect installation containing dist/cli.mjs")
        self.contracts = root / "integrations/pcbphysics/contracts"
        self.command = [node, str(entry), "physics"]
        self.out = out
        self.timeout = 60
        keys = ("PATH", "SystemRoot", "WINDIR", "HOME", "USERPROFILE", "PATHEXT", "TEMP", "TMP", "TMPDIR",
                "LANG", "LC_ALL", "LCEDA_PHYSICS_CONFIG", "NGSPICE_BIN")
        self.env = {k: os.environ[k] for k in keys if k in os.environ}
        config = self.env.get("LCEDA_PHYSICS_CONFIG")
        if config and (not Path(config).is_absolute() or not Path(config).is_file()):
            raise ValueError("expected an absolute LCEDA_PHYSICS_CONFIG file")
        self.env["LCEDA_CONNECT_HOME"] = str(out / "home")

    def __call__(self, tool: str, args: dict) -> dict:
        if tool == "physics_prepare":
            req = args["request"]
            request = self.out / (req["study"]["specDigest"] + ".json")
            _write(request, req)
            self.timeout = 60 + req["resourceBudget"]["timeoutMs"] / 1000
            flags = ["prepare", "--request", str(request)]
        elif tool == "physics_run":
            flags = ["run", "--job", args["jobId"], "--revision", args["revision"]]
        elif tool == "physics_result":
            flags = ["result", "--job", args["jobId"]]
        else:
            raise ValueError("unsupported physics action")
        command = [*self.command, *flags, "--root", str(self.out / "jobs"), "--json"]
        with TemporaryFile(dir=self.out) as reply:
            proc = subprocess.run(command, env=self.env, timeout=self.timeout if tool == "physics_run" else 60,
                                  stdin=subprocess.DEVNULL, stdout=reply, stderr=subprocess.DEVNULL)
            reply.seek(0)
            data = _json(reply)
        if proc.returncode and not (proc.returncode == 1 and data.get("status") in {"blocked", "failed", "cancelled", "unknown"}):
            raise ValueError(f"Connect exited {proc.returncode} ({data.get('code', 'unknown')})")
        return data


def run_study_cli(args: Namespace) -> dict:
    if not 1 <= args.max_calls <= _MAX_PAIRS:
        raise ValueError("expected 1–64 physics calls")
    data, size = _read(args.request)
    if "studies" in data:
        if (data.keys() != {"schemaVersion", "studies"} or type(data["schemaVersion"]) is not int
                or data["schemaVersion"] != 1 or not isinstance(data["studies"], dict) or not data["studies"]):
            raise ValueError("expected named studies v1")
        studies = data["studies"]
    else:
        studies = {"study": data}
    if any(not isinstance(template, dict) or "ir" not in template for template in studies.values()):
        raise ValueError("each study requires a PhysicsRequest with an IR")
    if args.candidates:
        candidates, candidate_size = _read(args.candidates)
    else:
        candidates, candidate_size = {"baseline": {"ir": next(iter(studies.values()))["ir"]}}, 0
    if not 1 <= len(studies) * len(candidates) <= _MAX_PAIRS:
        raise ValueError("expected 1–64 candidate/study pairs")
    if size * len(candidates) + candidate_size * len(studies) > 16 * 1024**2:
        raise ValueError("expanded study inputs exceed 16 MiB")
    for names in (studies, candidates, args.mutable_track, args.require_domain):
        if any(not k.strip() or len(k) > 128 or not k.isprintable() for k in names):
            raise ValueError("invalid study, candidate, track or domain name")
    out = Path(os.path.abspath(args.out))
    if args.out.resolve() != out:
        raise ValueError("linked study output")
    connect = _Connect(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    record = evaluate_candidates(studies, candidates, invoke=connect, contracts=connect.contracts,
                                 mutable_tracks=tuple(args.mutable_track), required_domains=tuple(args.require_domain),
                                 max_calls=args.max_calls)
    path = out / "decision.json"
    _write(path, record)
    summary = {key: record[key] for key in ("decision", "winner", "decisionDigest", "hostAcceptance", "productAcceptance")}
    return dict(status="evaluated", record=str(path), **summary)
