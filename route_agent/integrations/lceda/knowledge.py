"""Read the versioned pcb-layout catalog. Cards are advisory and never grant capabilities."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

KNOWLEDGE = Path(__file__).resolve().parents[2] / "knowledge"


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in knowledge asset")
    return result


def _decode(raw: bytes) -> dict:
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("expected knowledge object")
    return data


def digest(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def load_sources(root: Path) -> tuple[dict, dict[str, dict], dict[tuple[str, int], dict]]:
    """Bind page checks to the exact editions. A changed edition starts unread."""
    registry = _decode((root / "index/sources.json").read_bytes())
    ledger = _decode((root / "index/readings.json").read_bytes())
    return _source_index(registry, ledger)


def _source_index(registry: dict, ledger: dict) -> tuple[dict, dict[str, dict], dict[tuple[str, int], dict]]:
    for data in (registry, ledger):
        if type(data.get("schemaVersion")) is not int or data["schemaVersion"] != 1:
            raise ValueError("unsupported knowledge index")
    sources = {}
    seen = set()
    for row in registry["sources"]:
        code, sha = row["id"], row["sha256"]
        if not re.fullmatch("[a-z0-9-]+", code) or code in sources or not re.fullmatch("[a-f0-9]{64}", sha) or sha in seen:
            raise ValueError("duplicate or invalid source identity")
        if row["format"] not in {"markdown", "pdf", "djvu"} or not row["workId"]:
            raise ValueError("invalid source metadata")
        if row["format"] != "markdown" and (type(row["pages"]) is not int or row["pages"] <= 0):
            raise ValueError("invalid source page count")
        sources[code] = row
        seen.add(sha)
    readings = {}
    for row in ledger["readings"]:
        code = row["sourceId"]
        if code not in sources or sources[code]["sha256"] != row["sha256"] or row["state"] not in {"inspected", "extracted", "no_method", "blocked"}:
            raise ValueError("stale or unknown reading")
        for page, printed in zip(row["physicalPages"], row["printedPages"], strict=True):
            if type(page) is not int or not 1 <= page <= (sources[code]["pages"] or 0) or (code, page) in readings:
                raise ValueError("duplicate or out-of-range page")
            if printed is not None and (type(printed) is not int or printed <= 0):
                raise ValueError("invalid printed page")
            readings[code, page] = {"state": row["state"], "printedPage": printed}
    for issue in ledger["issues"]:
        key = issue["sourceId"], issue["physicalPage"]
        if type(key[1]) is not int or key not in readings:
            raise ValueError("issue missing source page")
        readings[key].setdefault("issues", []).append(issue["code"])
    return registry, sources, readings


def _check_claim(card: dict, sources: dict[str, dict], readings: dict[tuple[str, int], dict]) -> None:
    if len({v["name"] for v in card["variables"]}) != len(card["variables"]):
        raise ValueError("duplicate variable")
    if set(card["evidenceGroups"]) != {r["workId"] for r in card["sourceRefs"]}:
        raise ValueError("evidence groups must identify works")
    for ref in card["sourceRefs"]:
        code = ref["sourceId"]
        source = sources.get(code)
        if not source or source["sha256"] != ref["sha256"] or source["workId"] != ref["workId"]:
            raise ValueError("unknown or changed source")
        if source["extent"] in {"partial", "out_of_scope", "historical_index"}:
            raise ValueError("source has no admitted claims")
        if source["group"] == "safety" and card["status"] == "candidate":
            raise ValueError("safety sources require manual review")
        if source["format"] == "markdown":
            if "lines" not in ref or "physicalPages" in ref or ref["lines"][0] > ref["lines"][1]:
                raise ValueError("expected a line range for the report")
            continue
        if "lines" in ref or "physicalPages" not in ref:
            raise ValueError("missing page locator")
        for page, printed in zip(ref["physicalPages"], ref["printedPages"], strict=True):
            row = readings.get((code, page))
            if not row or row["state"] != "extracted" or row["printedPage"] != printed:
                raise ValueError("unreviewed or mismatched page")
            if row.get("issues") and card["kind"] == "derivation":
                raise ValueError("quarantined numerical source")


def _admissions(cards: dict[str, dict], assets: dict[str, str], reviews: dict[str, dict], selection: dict) -> list[str]:
    if set(selection) != {"batch", "advisories", "reviews"}:
        raise ValueError("invalid review batch")
    if not isinstance(selection["batch"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,63}", selection["batch"]):
        raise ValueError("invalid batch id")
    selected = selection["advisories"]
    if selected != sorted(set(selected)) or set(selected) - cards.keys():
        raise ValueError("invalid advisory selection")
    ids = selection["reviews"]
    if len(ids) != 2 or any(review not in reviews for review in ids):
        raise ValueError("two review records required")
    decisions = [reviews[review] for review in ids]
    reviewers = {r["reviewer"].strip().casefold() for r in decisions}
    if {r["role"] for r in decisions} != {"B", "C"} or len(reviewers) != 2 or "" in reviewers:
        raise ValueError("reviewers must be independent")
    if any(r["id"] != f"{selection['batch']}-{r['role']}" for r in decisions):
        raise ValueError("review batch mismatch")
    for name in selected:
        card = cards[name]
        if card["author"].strip().casefold() in reviewers:
            raise ValueError("author cannot review their own claim")
        if card["status"] != "candidate" or card["kind"] == "standard_scope" or card["domain"] == "insulation":
            raise ValueError("held, retired or safety claim cannot be admitted")
        expected = {"sha256": assets[f"cards/{name}.json"], "decision": "advisory_only"}
        if any(r["claims"].get(name) != expected for r in decisions):
            raise ValueError("missing, stale or held review")
    return selected


def _catalog(root: Path) -> tuple[dict, dict]:
    """Hash, validate and recall the same bytes, even if the files change mid-query."""
    from jsonschema import Draft202012Validator

    assets = {}
    data = {}
    for dirname in ("cards", "schema", "index", "reviews"):
        folder = root / dirname
        if folder.is_symlink():
            raise ValueError("linked catalog directory")
        for path in sorted(folder.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                raise ValueError("linked catalog asset")
            relative = f"{dirname}/{path.name}"
            raw = path.read_bytes()
            assets[relative] = hashlib.sha256(raw).hexdigest()
            data[relative] = _decode(raw)
    _, sources, readings = _source_index(data["index/sources.json"], data["index/readings.json"])
    schema = data["schema/knowledge-card-v1.json"]
    validator = Draft202012Validator(schema)
    cards = {}
    reviews = {}
    for relative, item in data.items():
        if relative.startswith("cards/"):
            if not validator.is_valid(item) or relative != f"cards/{item['id']}.json":
                raise ValueError(f"invalid knowledge card: {relative}")
            _check_claim(item, sources, readings)
            cards[item["id"]] = item
        elif relative.startswith(("index/", "reviews/")):
            if type(item.get("schemaVersion")) is not int or item["schemaVersion"] != 1:
                raise ValueError("unsupported knowledge asset")
            if relative.startswith("reviews/") and relative != "reviews/admission.json":
                if relative != f"reviews/{item['id']}.json":
                    raise ValueError("review id mismatch")
                reviews[item["id"]] = item
    links = data["index/links.json"]
    tag_validator = validator.evolve(schema=schema["properties"]["tags"])
    if any(not tag_validator.is_valid(tags) for tags in links["tags"].values()):
        raise ValueError("invalid knowledge tags")
    referenced = set(links["tags"])
    for first, second, _ in links["related"] + links["conflicts"]:
        referenced.update((first, second))
    if referenced - cards.keys():
        raise ValueError("unknown linked claim")
    # The original release is the first batch. Do not transfer a review to another batch.
    first = data["reviews/admission.json"].copy()
    del first["schemaVersion"]
    extra = first.pop("additionalBatches", [])
    if not isinstance(extra, list) or not all(isinstance(entry, dict) for entry in extra):
        raise ValueError("invalid additional review batches")
    batches = [first, *extra]
    active = []
    for selection in batches:
        active.extend(_admissions(cards, assets, reviews, selection))
    if len({s["batch"] for s in batches}) != len(batches) or len(set(active)) != len(active):
        raise ValueError("duplicate review batch or advisory")
    manifest = {
        "schemaVersion": 1, "knowledgeCardVersion": 1, "studyVersion": 1,
        "batch": batches[-1]["batch"], "policy": "advisory_only", "assets": assets,
        "advisories": sorted(active), "inactive": {key: c["status"] for key, c in cards.items() if key not in active},
    }
    return {**manifest, "release": digest(manifest)}, data


def build_manifest(root: Path = KNOWLEDGE) -> dict:
    """Validate the local, reviewed files. Do not accept catalogs from a study request."""
    return _catalog(root)[0]


def _verified(root: Path) -> tuple[dict, dict]:
    path = root / "manifest.json"
    if path.is_symlink():
        raise ValueError("linked knowledge manifest")
    expected = _decode(path.read_bytes())
    actual, data = _catalog(root)
    if digest(expected) != digest(actual):
        raise ValueError("stale knowledge manifest")
    return actual, data


def knowledge_digest(root: Path | None = None) -> str:
    return _verified(root or KNOWLEDGE)[0]["release"]


def recall(
    *, domains: list[str], release: str, tags: list[str] | None = None, limit: int = 4, root: Path | None = None,
) -> dict:
    """Return evidence prompts and exclusions, never project requirements or executables."""
    if type(limit) is not int or not 0 <= limit <= 8:
        raise ValueError("invalid knowledge budget")
    if tags is None:
        tags = []
    for terms in (domains, tags):
        if not isinstance(terms, list) or len(terms) > 32 or not all(isinstance(t, str) and t.strip() and len(t) <= 80 for t in terms):
            raise ValueError("invalid query")
    manifest, data = _verified(root or KNOWLEDGE)
    if manifest["release"] != release:
        raise ValueError("knowledge release mismatch")
    links = data["index/links.json"]
    conflicts = {key for a, b, _ in links["conflicts"] for key in (a, b)}
    dropped = []
    ranked = []
    for name in sorted(manifest["advisories"] + list(manifest["inactive"])):
        card = data[f"cards/{name}.json"]
        available = set(card["tags"] + links["tags"].get(name, []))
        hits = sorted(available.intersection(tags))
        if card["domain"] not in domains:
            reason = "outside_domain"
        elif name in manifest["inactive"]:
            reason = manifest["inactive"][name]
        elif name in conflicts:
            reason = "source_conflict"
        elif tags and not hits:
            reason = "no_tag_match"
        else:
            ranked.append({
                "scope": card["scope"], "expectedEvidence": card["expectedEvidence"],
                "id": name, "domain": card["domain"], "matchedTags": hits, "statement": card["statement"],
                "sourceRefs": card["sourceRefs"], "authority": "advisory_only",
            })
            continue
        dropped.append({"id": name, "reason": reason})
    ranked.sort(key=lambda c: (-len(c["matchedTags"]), c["id"]))
    chosen = ranked[:limit]
    dropped.extend({"id": c["id"], "reason": "budget"} for c in ranked[limit:])
    return {
        "release": release, "recalled": chosen, "dropped": dropped,
        "missing": sorted(set(domains) - {c["domain"] for c in chosen}),
    }
