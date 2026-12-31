"""Build an immutable local catalog without copying source documents into the repository."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from route_agent.integrations.lceda.knowledge import KNOWLEDGE, load_sources
from scripts.lceda_layout_sources import BOOKS, pdf_pages, source_digest

ROOT = Path(__file__).resolve().parents[1]


def discover(inputs: list[Path]) -> dict[str, list[Path]]:
    by_hash: dict[str, list[Path]] = {}
    for root in inputs:
        if root.is_symlink():
            raise ValueError("use an explicit source directory or file")
        base = root.resolve(strict=True)
        for path in sorted(base.rglob("*")) if base.is_dir() else [base]:
            if not path.is_symlink() and path.is_file() and path.suffix.lower() in {".pdf", ".djvu"}:
                files = by_hash.setdefault(source_digest(path), [])
                if path not in files:
                    files.append(path)
    return by_hash


def _legacy_pages(index: Path, book: str, expected: str) -> list[dict]:
    record = json.loads(index.read_bytes())[book]
    count, sha = BOOKS[book]
    if record["sha256"] != sha or len(record["pages"]) != count:
        raise ValueError(f"{book}: legacy source mismatch")
    checksum = hashlib.sha256()
    for n, page in enumerate(record["pages"], 1):
        raw = (index.parent / book / f"{n:04d}.txt").read_bytes()
        text = raw.decode("utf-8")
        if n != page["page"] or len(text) != page["chars"]:
            raise ValueError(f"{book}: incomplete legacy page")
        checksum.update(hashlib.sha256(raw).digest())
        page["text"] = text
    if checksum.hexdigest() != expected:
        raise ValueError(f"{book}: changed legacy text")
    return record["pages"]


def _save(folder: Path, kind: str, data: bytes) -> str:
    sha = hashlib.sha256(data).hexdigest()
    path = folder / f"{kind}-{sha}.json"
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(data)
    except FileExistsError:
        if path.is_symlink() or source_digest(path) != sha:
            raise ValueError(f"{kind}: existing artifact differs from its digest") from None
    return sha


def _encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _djvu_pages(path: Path, count: int) -> tuple[str, list[str]]:
    # Whole-document extraction omits pages with no text layer. Select each
    # physical page explicitly so later citations retain their page numbers.
    info = subprocess.run(["djvused", "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10)
    version = info.stdout.splitlines()[0]

    def read(command: str) -> str:
        return subprocess.check_output(["djvused", "-n", "-u", "-e", command, path], encoding="utf-8", stderr=subprocess.DEVNULL, timeout=60)

    if int(read("n")) != count:
        raise ValueError("unexpected DjVu page count")
    return version, [read(f"select {n}; print-pure-txt") for n in range(1, count + 1)]


def _extract(source: dict, path: Path, folder: Path, index: Path | None, registry: dict) -> tuple[str, list[dict]]:
    code, count = source["id"], source["pages"]
    if source["extent"] == "out_of_scope" or (source["format"] == "djvu" and not shutil.which("djvused")):
        reason = "out_of_scope" if source["extent"] == "out_of_scope" else "unsupported_format"
        return reason, [{"page": n, "method": reason} for n in range(1, count + 1)]
    if index and code in BOOKS:
        if BOOKS[code] != (count, source["sha256"]):
            raise ValueError("legacy edition mismatch")
        return "legacy:" + registry["legacyIndexSha256"], _legacy_pages(index, code, registry["legacyTextDigests"][code])
    # Use a local, hash-checked temporary snapshot (the originals can be on a mounted volume).
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        snapshot = Path(tmp) / ("input." + source["format"])
        shutil.copyfile(path, snapshot)
        if source_digest(snapshot) != source["sha256"]:
            raise ValueError("source changed while cataloging")
        if source["format"] == "djvu":
            version, texts = _djvu_pages(snapshot, count)
        else:
            version = subprocess.check_output(["pdftotext", "-v"], stderr=subprocess.STDOUT, text=True).splitlines()[0]
            texts = pdf_pages(snapshot, count)
    pages = []
    for n, text in enumerate(texts, 1):
        text = text.strip()
        pages.append({"page": n, "method": "text" if text else "needs_visual_check", "chars": len(text), "text": text})
    return version, pages


def page_ranges(nums: list[int]) -> list[list[int]]:
    ranges = []
    for n in nums:
        if not ranges or ranges[-1][1] + 1 != n:
            ranges.append([n, n])
        else:
            ranges[-1][1] = n
    return ranges


def catalog(inputs: list[Path], output: Path, legacy_index: Path | None = None, *, root: Path = KNOWLEDGE) -> dict:
    output = output.resolve()
    if output.is_relative_to(ROOT) and not output.is_relative_to(ROOT / "runs"):
        raise ValueError("keep private output under runs/ or outside the checkout")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    registry, sources, readings = load_sources(root)
    if legacy_index and source_digest(legacy_index) != registry["legacyIndexSha256"]:
        raise ValueError("unrecognized legacy index")
    found = discover(inputs)
    records = []
    missing = []
    for code, source in sources.items():
        if source["format"] == "markdown":
            continue
        paths = found.pop(source["sha256"], [])
        if not paths:
            missing.append(code)
            continue
        parser, pages = _extract(source, paths[0], output, legacy_index, registry)
        counts = Counter()
        for page in pages:
            explicit = readings.get((code, page["page"]), {})
            page.update(explicit)
            state = page.setdefault("state", "unread")
            counts[state] += 1
            if state != "unread":
                counts["opened"] += 1
            if page.get("text"):
                page["textSha256"] = hashlib.sha256(page["text"].encode()).hexdigest()
                counts["parsed"] += 1
            if page["method"] in ("needs_visual_check", "unsupported_format", "review"):
                counts["parserPending"] += 1
        sha = _save(output, "pages", _encode(pages))
        records.append({
            **source, "locations": sorted(p.as_uri() for p in paths), "extractor": parser, "pagesSha256": sha, "counts": dict(counts),
            "unreadRanges": page_ranges([p["page"] for p in pages if p["state"] == "unread"]),
        })
    relevant = [s for s in records if s["extent"] != "out_of_scope"]
    # Use one edition per work. The translated PDN volume is the canonical set,
    # while the five chapter scans and their known gaps retain their separate counts.
    canonical = [s for s in relevant if s["extent"] != "chapter"]
    summary = {
        "files": len(records), "physicalPages": sum(s["pages"] for s in records),
        "aliases": sum(len(s["locations"]) - 1 for s in records),
        "relevantFiles": len(relevant), "works": len({s["workId"] for s in relevant}),
        "relevantPages": sum(s["pages"] for s in relevant),
        "canonicalPages": sum(s["pages"] for s in canonical),
        "canonicalCounts": dict(sum((Counter(s["counts"]) for s in canonical), Counter())),
        "missing": missing, "unregistered": sorted(found),
    }
    manifest = {
        "schemaVersion": 1, "sources": records, "summary": summary,
        "access": registry["access"], "redistribution": registry["redistribution"],
        "indexSha256": source_digest(root / "index/sources.json"),
        "readingsSha256": source_digest(root / "index/readings.json"),
        "pending": registry["pending"],
        "unregisteredLocations": {sha: sorted(p.as_uri() for p in files) for sha, files in found.items()},
    }
    return {**summary, "manifestSha256": _save(output, "manifest", _encode(manifest))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="authorized local directories or individual PDF/DjVu files")
    parser.add_argument("--legacy-index", type=Path, help="reuse the checked 8-book index and its text files")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/lceda/knowledge")
    args = parser.parse_args()
    summary = catalog(args.inputs, args.output, args.legacy_index)
    print(json.dumps(summary, indent=2))
    return int(bool(summary["missing"] or summary["unregistered"]))


if __name__ == "__main__":
    raise SystemExit(main())
