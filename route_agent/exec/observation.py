"""Model-facing views of gateway results. BoardSession and acceptance always use the original."""
from __future__ import annotations

import json

# UTF-8 JSON bytes per tool result, not a tokenizer or conversation-wide limit.
PROFILE_LIMIT = {"compact": 1536, "balanced": 4000, "full": None}
_COLLECTIONS = {
    "inspect_net": ("remaining_edges", "tracks", "vias"),
    "inspect_region": ("pads", "tracks", "vias"),
    "connected_points": ("points",),
    "run_drc": ("violations",),
}
_CONTEXT = ("ok", "revision", "expected", "got", "budget_exhausted", "unsupported",
            "reason", "native_reason", "count", "errors", "unconnected", "pad_groups",
            "net_code", "bbox", "layer")


def _dump(data: dict) -> str:
    # Only actual JSON is a usable observation; never invent a string representation
    # for NaN, sets or opaque driver-specific objects.
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def render_observation(tool: str, result: dict, profile: str) -> str:
    """Return whole JSON. A partial result is an explicitly different envelope, not a tool success.

    Lists are represented by full counts and prefixes of complete entries. Counts are not
    inferred from prefixes. A caller needing the full list must narrow its next read or
    choose the full profile; omitted geometry is never evidence of free space.
    """
    limit = PROFILE_LIMIT[profile]
    try:
        raw = _dump(result)
    except (TypeError, ValueError, RecursionError):
        return _dump({"observation": "unavailable", "instruction": "Hold: result is not valid JSON."})
    if limit is None or len(raw) <= limit:
        return raw
    data = {"observation": "partial", "bytes_full": len(raw),
            "instruction": "Not complete evidence. Narrow the read or use the full profile; do not repeat a write.",
            "context": {}, "counts": {}, "prefix": {}, "omitted_fields": len(result)}
    fields = _COLLECTIONS.get(tool, ())
    for key in fields:
        if isinstance(result.get(key), list):
            data["counts"][key] = len(result[key])
            data["prefix"][key] = []
            data["omitted_fields"] -= 1
    for key in _CONTEXT:
        if key in result:
            data["context"][key] = result[key]
            if len(_dump(data)) > limit:
                del data["context"][key]
            else:
                data["omitted_fields"] -= 1
    # Fairly sample across categories without discarding rows in the middle.
    active = set(data["counts"])
    for i in range(max(data["counts"].values(), default=0)):
        if not active:
            break
        for key in fields:
            if key not in active:
                continue
            if i >= data["counts"][key]:
                active.remove(key)
                continue
            data["prefix"][key].append(result[key][i])
            if len(_dump(data)) > limit:
                data["prefix"][key].pop()
                active.remove(key)
    return _dump(data)
