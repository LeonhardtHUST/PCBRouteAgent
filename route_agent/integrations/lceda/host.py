"""Read-only host evidence review. All editor semantics belong to lceda-connect."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from .request import parse_object, task_file


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _load(root: Path, name: str) -> dict:
    return parse_object(task_file(root, name + ".json", ".json").read_bytes())


def _drc_counts(items: list) -> Counter:
    counts = Counter()
    for item in items:
        if "list" in item:
            counts.update(_drc_counts(item["list"]))
        else:
            counts[item["errorType"]] += 1
    return counts


def _stage(sample: dict, net: str) -> dict:
    rats = sample["rats"]
    if rats["hasMore"] is not False or rats["total"] != len(rats["items"]):
        raise ValueError("incomplete ratlines")
    return {"targetRatlines": sum(row["net"] == net for row in rats["items"]),
            "ratlines": rats["total"], "drc": dict(_drc_counts(sample["drc"]))}


def summarize(run: Path, source: Path, recovery: dict) -> dict:
    """Add original-file and per-stage checks to a successful controller recovery."""
    if (recovery.get("ok") is not True or recovery.get("reason") != "verified"
            or recovery.get("retry") is not False or recovery.get("run") != run.name):
        raise ValueError("controller did not verify this run")
    summary = recovery["summary"]
    req = _load(run, "request")
    if (req["engine"] != "pcbrouteagent" or req["run"] != run.name or len(req["nets"]) != 1
            or req["index"] != source.name or summary["reopened"] is not True):
        raise ValueError("unexpected host task")
    for name, expected in req["files"].items():
        path = task_file(source.parent, name, Path(name).suffix)
        if _digest(path) != expected:
            raise ValueError("original project changed")
    board = req["board"]
    original = req["files"][board]
    saved = _digest(task_file(run, "project/" + board, ".epcb2"))
    if original == saved or saved != _load(run, "disk")[board]:
        raise ValueError("missing or changed saved PCB")
    first = _load(run, "base-intent")
    fresh = _load(run, "reopened-intent")
    if (first["binding"] != fresh["binding"] or first["binding"]["pcb"] != req["pcb"]
            or first["session"] == fresh["session"] or first["renderer"] == fresh["renderer"]):
        raise ValueError("independent reopen not demonstrated")
    stages = [_stage(_load(run, name), req["nets"][0]) for name in ("base", "after", "reopened")]
    base, after, reopened = stages
    if base["targetRatlines"] < 1 or after["targetRatlines"] or after != reopened:
        raise ValueError("inconsistent write or reopen")
    for stage, suffix in ((base, "Before"), (reopened, "After")):
        if (stage["ratlines"] != summary["ratlines" + suffix]
                or sum(stage["drc"].values()) != summary["drc" + suffix]):
            raise ValueError("host totals disagree")
    return {"status": "verified", "run": run.name, "sourceFilesChecked": len(req["files"]),
            "sourceDigest": original, "savedDigest": saved, "independentReopen": True,
            "save": "explicit" if summary["explicitSave"] else "editor-persisted",
            "linesAdded": summary["linesAdded"], "viasAdded": summary["viasAdded"],
            "base": base, "after": after, "reopened": reopened}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("run", "source", "controller", "python", "collector"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args(argv)
    # No executable or input path comes from the captured request.
    cmd = [args.python.absolute(), "-I", "-B", args.controller.absolute(),
           "--collector", args.collector.absolute(), "--recover", args.run.absolute()]
    try:
        proc = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=120, check=True)
        result = summarize(args.run.absolute(), args.source.absolute(), parse_object(proc.stdout))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "unverified", "reason": type(exc).__name__}))
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
