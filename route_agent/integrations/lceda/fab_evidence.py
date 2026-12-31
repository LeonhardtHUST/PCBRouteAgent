"""Read one Connect public-capability query/receipt pair. Never select rules or mutate a board."""
from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

_MAX_BYTES = 128 * 1024
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
_QUERY = {"schema", "providerId", "profileId", "orderSelection", "attribute"}
_RECEIPT = {"schema", "providerId", "profileId", "orderSelection", "catalogSha256", "inputSha256",
            "applicableRecords", "status", "productionDecision", "reasons"}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _keys(pairs):
    result = dict(pairs)
    _require(len(pairs) == len(result), "duplicate JSON field")
    return result


def _bad_constant(_):
    raise ValueError("non-finite JSON number")


def _read(path, pin):
    _require(type(pin) is str and _HEX.fullmatch(pin), "expected lower-case SHA-256 pin")
    _require(not path.is_symlink() and path.is_file(), "expected regular evidence file")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    _require(0 < len(raw) <= _MAX_BYTES, "empty or oversized evidence file")
    _require(hashlib.sha256(raw).hexdigest() == pin, "file differs from expected SHA-256")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_keys, parse_int=Decimal,
                           parse_float=Decimal, parse_constant=_bad_constant)
    except (ValueError, RecursionError, ArithmeticError) as exc:
        raise ValueError("invalid JSON evidence") from exc
    _require(type(value) is dict, "expected evidence object")
    return value


def _identifier(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _same_selection(left, right):
    # Opaque, bounded selector map; no vendor predicate matching, conversion or defaulting here.
    # Decimal preserves distinctions lost in float equality. Never conflate booleans with numbers.
    if type(left) is not dict or type(right) is not dict or set(left) != set(right) or len(left) > 64:
        return False
    for key, value in left.items():
        if type(value) not in (str, Decimal, bool) or not _identifier(key) or type(value) is not type(right[key]) or value != right[key]:
            return False
        if type(value) is str:
            if not value or len(value) > 160 or not value.isprintable():
                return False
        elif type(value) is Decimal:
            if not value.is_finite() or abs(value.adjusted()) > 64 or len(value.as_tuple().digits) > 32:
                return False
    return True


def inspect(query_path: Path, receipt_path: Path, *, provider: str, profile: str, query_sha: str,
            receipt_sha: str, catalog_sha: str, detail: bool = False) -> dict:
    """Read-only compact planning evidence. The caller must supply pins from a trusted freeze."""
    _require(_identifier(provider) and _identifier(profile), "invalid requested provider/profile")
    _require(type(catalog_sha) is str and _HEX.fullmatch(catalog_sha), "invalid catalog pin")
    query = _read(query_path, query_sha)
    receipt = _read(receipt_path, receipt_sha)
    _require(set(query) == _QUERY and query["schema"] == "FabProfileQuery@1", "unsupported query schema/fields")
    _require(set(receipt) == _RECEIPT and receipt["schema"] == "FabProfileResolution@1", "unsupported receipt schema/fields")
    _require(provider == query["providerId"] == receipt["providerId"] and profile == query["profileId"] == receipt["profileId"],
             "provider/profile mismatch")
    _require(receipt["catalogSha256"] == catalog_sha and receipt["inputSha256"] == query_sha,
             "catalog/query identity mismatch")
    _require(_identifier(query["attribute"]), "invalid attribute")
    _require(_same_selection(query["orderSelection"], receipt["orderSelection"]), "invalid or different order selection")
    _require(receipt["productionDecision"] == "HOLD", "unexpected production decision")
    records, reasons, status = receipt["applicableRecords"], receipt["reasons"], receipt["status"]
    _require(type(records) is list and len(records) <= 256 and all(_identifier(v) for v in records)
             and records == sorted(set(records)), "invalid record identities/order")
    _require(type(reasons) is list and len(reasons) <= 64 and all(type(v) is str and 0 < len(v) <= 256 and v.isprintable()
                                                                for v in reasons), "invalid resolution reasons")
    _require(status in ("MATCHED_PUBLIC", "HOLD") and bool(reasons) == (status == "HOLD"), "inconsistent resolution")
    # Multiple returned rows are not evidence of a unique resolved attribute. The connector owns
    # catalog/geometry semantics; never choose the first/smallest row or promote it to a DRC rule.
    usable = status == "MATCHED_PUBLIC" and len(records) == 1
    why = "inspect-public-row" if usable else ("source-hold" if status == "HOLD" else "non-unique-match")
    result = {"schema": "RouteAgentFabGuidance@1", "status": "PUBLIC_REFERENCE_ONLY" if usable else "HOLD",
              "reason": why, "providerId": provider, "profileId": profile, "attribute": query["attribute"],
              "recordCount": len(records), "productionDecision": "HOLD"}
    if usable:
        result["recordId"] = records[0]
    if detail:
        result.update(querySha256=query_sha, receiptSha256=receipt_sha, catalogSha256=catalog_sha,
                      sourceStatus=status, applicableRecords=records, reasonCount=len(reasons),
                      orderEvidence="NOT_VERIFIED", nativeDrc="NOT_RUN", camReview="NOT_RUN", boardGeometry="NOT_CHECKED")
    return result
