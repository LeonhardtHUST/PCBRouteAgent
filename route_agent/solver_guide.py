"""Read-only solver selection. Never opens a board, probes plugins or executes a command."""
import json
from importlib.resources import files


def guide(profile="list", engine="auto", state="unbound", detail=False):
    data = json.loads(files("route_agent").joinpath("solver_guide.json").read_text(encoding="utf-8"))
    cards, profiles = data["engines"], data["profiles"]
    if (profile not in ("list", *profiles) or engine not in ("auto", *cards)
            or state not in ("unbound", "clean", "unknown-write") or type(detail) is not bool):
        raise ValueError("invalid solver guide query")
    out = {"schema": data["schema"], "hostWrite": False, "installed": "untested", "state": state}
    if state == "unknown-write":
        return {**out, "result": "HOLD", "reason": "recover-or-readback; do not rerun or switch"}
    if profile == "list":
        if engine == "auto":
            return {**out, "result": "list", "profiles": profiles, "evaluationOnly": data["evaluationOnly"],
                    **({"cards": cards} if detail else {})}
        return {**out, "result": "describe", "engine": engine,
                **(cards[engine] if detail else {"role": cards[engine]["role"]})}
    allowed = profiles[profile]
    if not allowed or (engine != "auto" and engine not in allowed):
        return {**out, "result": "HOLD", "profile": profile, "reason": "scope-mismatch-or-incomplete"}
    if profile in data["evaluationOnly"]:
        if engine != data["evaluationOnly"][profile]:
            return {**out, "result": "HOLD", "profile": profile, "reason": "explicit-benchmark-opt-in-required"}
        card = cards[engine]
        return {**out, "result": "EVALUATION_ONLY", "engine": engine, "production": "HOLD",
                "reason": "representative-benchmark-required", **(card if detail else {"next": card["next"]})}
    choice = allowed[0] if engine == "auto" else engine
    card = cards[choice]
    return {**out, "result": "advisory", "profile": profile, "engine": choice,
            **(card if detail else {"next": card["next"]})}
