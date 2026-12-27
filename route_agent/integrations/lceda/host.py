"""Read-only host evidence review. All editor semantics belong to lceda-connect."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path

from .chain import ViaChain, check_chain, check_options, check_pad_order
from .request import load_request, parse_object, task_file

# The controller imports sibling modules before it initializes sys.path.
# Keep isolated mode and supply only the explicitly chosen controller directory.
_BOOTSTRAP = """\
import runpy, sys
from pathlib import Path
sys.argv.pop(0)
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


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


def _stage(sample: dict, net: str | tuple[str, ...]) -> dict:
    rats = sample["rats"]
    if rats["hasMore"] is not False or rats["total"] != len(rats["items"]):
        raise ValueError("incomplete ratlines")
    names = (net,) if isinstance(net, str) else net
    counts = Counter(row["net"] for row in rats["items"])
    result = {"targetRatlines": sum(counts[name] for name in names),
              "ratlines": rats["total"], "drc": dict(_drc_counts(sample["drc"]))}
    if len(names) > 1:
        result["targetRatlinesByNet"] = {name: counts[name] for name in names}
    return result


def _spans(sample: dict, stack: list[int]) -> dict[str, list[int]]:
    """Resolve the controller-verified default rules in physical copper order."""
    tables = sample["rules"]["config"]["Physics"].get("Blind/Buried Via", {})
    spans = {"": stack}  # A normal through via has no rule name.
    if tables:
        table, = tables.values()
        if table["isSetDefault"] is not True:
            raise ValueError("missing default via table")
        for row in table["table"]:
            name = row["name"]
            ends = (row["startLayer"], row["endLayer"])
            if (not isinstance(name, str) or name in spans or any(type(i) is not int for i in ends)):
                raise ValueError("invalid via rule")
            a, b = sorted(stack.index(i) for i in ends)
            span = stack[a:b + 1]
            if a == b or span in spans.values():
                raise ValueError("ambiguous via span")
            spans[name] = span
    return spans


def _added(base: dict, sample: dict, net: str | tuple[str, ...]) -> tuple[dict, dict]:
    # The controller checks coordinates against the editor's serialization grid.
    # Only count new IDs, without comparing rounded getters or counting existing copper.
    lines, vias = {}, {}
    targets = {net} if isinstance(net, str) else set(net)
    for kind in ("Line", "Via"):
        old = {row["PrimitiveId"] for row in base["state"][kind]}
        rows = sample["state"][kind]
        current = {row["PrimitiveId"] for row in rows}
        if len(current) != len(rows) or not old <= current:
            raise ValueError("inconsistent copper IDs")
        for row in rows:
            pid = row["PrimitiveId"]
            if pid in old:
                continue
            if row["Net"] not in targets:
                raise ValueError("unexpected routed net")
            if kind == "Line":
                if type(row["Layer"]) is not int:
                    raise ValueError("invalid line layer")
                lines[pid] = row["Layer"] if isinstance(net, str) else (row["Net"], row["Layer"])
            else:
                name, via_type = row["DesignRuleBlindViaName"], row["ViaType"]
                if type(via_type) is not int or not isinstance(name, str) or via_type != int(bool(name)):
                    raise ValueError("via type disagrees with rule")
                vias[pid] = name if isinstance(net, str) else (row["Net"], name)
    return lines, vias


def _check_intent(intent: dict, stack: list[int], lines: Counter, vias: Counter, spans: dict) -> None:
    layer = intent.get("viaLayer")
    if intent and (type(layer) is not int or layer not in stack[1:-1] or not lines[layer]):
        raise ValueError("missing requested inner layer")
    if "manualLayer" in intent:
        allowed = {1, 2, layer}
        if (type(intent["manualLayer"]) is not int or intent["manualLayer"] != layer
                or not lines.keys() <= allowed
                or any(not {spans[name][0], spans[name][-1]} <= allowed for name in vias)):
            raise ValueError("manual layer mismatch")
    if "blindRule" in intent:
        name = intent["blindRule"]
        if not name or vias.keys() != {name} or layer not in (spans[name][0], spans[name][-1]):
            raise ValueError("requested via rule mismatch")


def _review_chain(run: Path, req: dict, plan: dict, stack: list[int], chain: ViaChain) -> dict:
    """Bind the agent's workboards to the controller's recovered endpoint plan."""
    from .planning import _check_audit, _encode

    check_options(chain, blind_rule=req.get("blindRule"), manual_layer=req.get("manualLayer"))
    task = load_request(task_file(run, "agent/request.json", ".json"))
    raw = task_file(run, "agent/result.json", ".json").read_bytes()
    result = parse_object(raw)
    delta = _load(run, "agent/delta")
    audit = delta["report"]
    offline = _load(run, "agent/routing/offline")
    # plan.json spans all traversed copper. Only the endpoints are exchanged with the agent.
    endpoints = [dict(v, layers=[v["layers"][0], v["layers"][-1]]) for v in plan["vias"]]
    if (hashlib.sha256(raw).hexdigest() != _load(run, "agent-receipt")["resultDigest"]
            or result["status"] != "planned" or task.run_id != run.name or task.board_uuid != req["pcb"]
            or list(task.nets) != req["nets"] or task.source_digest != req["files"][req["board"]]
            or any(result[k] != v for k, v in task.identity().items())
            or not _encode(delta["plan"]) == _encode(result["plan"]) == _encode(dict(plan, vias=endpoints))):
        raise ValueError("via chain result or endpoint plan mismatch")
    if (offline.get("viaChain") != list(chain) or _encode(audit["copperLayers"]) != _encode(stack)
            or "manualLayer" in audit or not audit["engine"]["sha256"]
            or audit["engine"]["cpp_hash"] != result["evidence"]["build"]
            or audit["rulesDigest"] != result["evidence"]["files"]["rules.kicad_pro"]):
        raise ValueError("via chain evidence mismatch")
    _check_audit(task, offline, delta)
    entry, exit_layer = check_chain(delta, chain)
    if task.manual_layers is not None:
        expected = {"manualLayers": [entry, exit_layer], "viaChain": list(chain)}
        if (req.get("agent", {}).get("bundled") is not True
                or any(_encode(value) != _encode(req.get(key)) or _encode(value) != _encode(result["config"].get(key))
                       for key, value in expected.items())
                or task.manual_layers != (entry, exit_layer) or task.via_chain != tuple(chain)):
            raise ValueError("frozen chain intent mismatch")
        mapping = _load(run, "agent/conversion/baseline/mapping")
        geometry = task_file(run, "agent/conversion/baseline/board.geometry.json", ".json")
        if (_digest(geometry) != mapping["digests"]["board.geometry.json"]
                or any(_encode(mapping.get(key)) != _encode(value) for key, value in expected.items())):
            raise ValueError("frozen geometry identity mismatch")
        check_pad_order(delta, chain, parse_object(geometry.read_bytes()))
    elif req.get("viaLayer") != entry or result["config"].get("viaLayer") != entry:
        raise ValueError("via chain entry layer mismatch")

    # External agent receipts cover result.json but omit the workboard files.
    baseline = "agent/conversion/baseline/"
    files = {baseline + "board.epcb2": task.source_digest, baseline + "snapshot.json": task.snapshot_digest,
             baseline + "board.kicad_pcb": audit["baselineDigest"], baseline + "board.kicad_pro": audit["rulesDigest"],
             "agent/routing/routed.kicad_pcb": audit["routedDigest"], "agent/routing/routed.kicad_pro": offline["projectDigest"]}
    if "hostDigest" in audit or "template" in audit:
        if not audit.get("template"):
            raise ValueError("missing host rule template")
        files["agent/host.json"] = files[baseline + "host.json"] = audit["hostDigest"]
    for name, digest in files.items():
        if _digest(task_file(run, name, Path(name).suffix)) != digest:
            raise ValueError("via chain workboard changed")
    return dict(viaChain=list(chain), chainInnerLayers=[entry, exit_layer])


def _stack(run: Path, req: dict) -> list[int]:
    frozen = _load(run, "agent/snapshot")
    stack = frozen["copperLayers"]
    if (frozen["boardUuid"] != req["pcb"] or frozen["sourceDigest"] != req["files"][req["board"]]
            or not isinstance(stack, list) or len(stack) not in range(2, 21, 2)
            or any(type(i) is not int for i in stack) or len(set(stack)) != len(stack)
            or stack[0] != 1 or stack[-1] != 2 or any(not 15 <= i <= 46 for i in stack[1:-1])):
        raise ValueError("invalid frozen copper stack")
    return stack


def _multi_layers(run: Path, req: dict, summary: dict, base: dict, after: dict, reopened: dict) -> dict:
    from .planning import _check_audit, _check_net_routes, _check_options, _check_score, _encode

    if req.get("agent", {}).get("bundled") is not True:
        raise ValueError("multinet requires bundled controller")
    task = load_request(task_file(run, "agent/request.json", ".json"))
    expected = task.identity()
    if (not task.net_routes or list(task.nets) != req["nets"] or task.run_id != run.name
            or task.board_uuid != req["pcb"] or task.source_digest != req["files"][req["board"]]
            or _encode(expected["netRoutes"]) != _encode(req.get("netRoutes"))):
        raise ValueError("multinet task identity mismatch")
    raw = task_file(run, "agent/result.json", ".json").read_bytes()
    result = parse_object(raw)
    receipt = _load(run, "agent-receipt")
    delta = _load(run, "agent/delta")
    audit = delta["report"]
    offline = _load(run, "agent/routing/offline")
    plan = _load(run, "plan")
    endpoints = [dict(v, layers=[v["layers"][0], v["layers"][-1]]) for v in plan["vias"]]
    if (_digest(task_file(run, "agent/result.json", ".json")) != receipt["resultDigest"]
            or result["status"] != "planned" or any(_encode(result[k]) != _encode(v) for k, v in expected.items())
            or _encode(result["config"].get("netRoutes")) != _encode(expected["netRoutes"])
            or _encode(receipt.get("netRoutes")) != _encode(expected["netRoutes"])
            or not _encode(delta["plan"]) == _encode(result["plan"]) == _encode(dict(plan, vias=endpoints))):
        raise ValueError("multinet recovered result mismatch")
    _check_audit(task, offline, delta)
    files = {
        "agent/conversion/baseline/board.epcb2": task.source_digest,
        "agent/conversion/baseline/snapshot.json": task.snapshot_digest,
        "agent/conversion/baseline/board.kicad_pcb": audit["baselineDigest"],
        "agent/conversion/baseline/board.kicad_pro": audit["rulesDigest"],
        "agent/routing/routed.kicad_pcb": audit["routedDigest"],
        "agent/routing/routed.kicad_pro": offline["projectDigest"],
    }
    if any(_digest(task_file(run, name, Path(name).suffix)) != digest for name, digest in files.items()):
        raise ValueError("multinet workboard changed")
    stack = _stack(run, req)
    mapping = _load(run, "agent/conversion/baseline/mapping")
    geometry = task_file(run, "agent/conversion/baseline/board.geometry.json", ".json")
    if (_digest(geometry) != mapping["digests"]["board.geometry.json"]
            or _encode(mapping.get("netRoutes")) != _encode(expected["netRoutes"])):
        raise ValueError("multinet frozen geometry mismatch")
    _check_options(expected, req, result, result["config"], receipt, mapping)
    parsed = parse_object(geometry.read_bytes())
    _check_score(task, parsed, offline, delta)
    _check_net_routes(task, delta, parsed)
    spans = _spans(base, stack)
    names = task.nets
    added = _added(base, reopened, names)
    if (_added(base, after, names) != added
            or any(_spans(stage, stack) != spans for stage in (after, reopened))):
        raise ValueError("multinet layer or via drift")
    lines, vias = (Counter(rows.values()) for rows in added)
    if (Counter((row["net"], row["layer"]) for row in plan["lines"]) != lines
            or Counter((row["net"], row.get("blindRule", "")) for row in plan["vias"]) != vias
            or any(row["layers"] != spans[row.get("blindRule", "")] for row in plan["vias"])):
        raise ValueError("multinet host plan mismatch")
    per_net = {}
    all_counts = Counter()
    for name in names:
        by_layer = {str(layer): lines[name, layer] for layer in stack}
        hole_counts = Counter()
        details = []
        for (net, rule), count in sorted(vias.items()):
            if net != name:
                continue
            span = spans[rule]
            kind = "through" if not rule else "blind" if 1 in span or 2 in span else "buried"
            hole_counts[kind] += count
            details.append(dict(kind=kind, layers=span, count=count, **({"blindRule": rule} if rule else {})))
        all_counts.update(hole_counts)
        per_net[name] = dict(linesAdded=sum(by_layer.values()), linesAddedByLayer=by_layer,
                             viasAdded=hole_counts.total(), viaSpans=details,
                             **{kind + "ViasAdded": hole_counts[kind] for kind in ("through", "blind", "buried")})
    totals = dict(linesAdded=lines.total(), viasAdded=vias.total())
    if len(stack) > 2:
        totals.update(copperLayers=len(stack), linesAddedByLayer={
            str(layer): sum(lines[name, layer] for name in names) for layer in stack})
        if len(spans) > 1:
            totals.update({kind + "ViasAdded": all_counts[kind] for kind in ("through", "blind", "buried")})
    if any(summary.get(key) != value for key, value in totals.items()):
        raise ValueError("multinet host totals disagree")
    return dict(copperLayers=len(stack), layerOrder=stack, netRoutes=expected["netRoutes"], perNet=per_net,
                **({"layoutScore": offline["layoutScore"]} if task.electrical_intent else {}),
                fullBoardConnected=reopened["rats"]["total"] == 0,
                **{kind + "ViasAdded": all_counts[kind] for kind in ("through", "blind", "buried")})


def _layers(run: Path, req: dict, summary: dict, base: dict, after: dict, reopened: dict, via_chain: ViaChain | None) -> dict:
    if len(req["nets"]) > 1:
        if via_chain is not None:
            raise ValueError("multinet intent is frozen per network")
        return _multi_layers(run, req, summary, base, after, reopened)
    stack = _stack(run, req)
    intent = {k: req[k] for k in ("viaLayer", "manualLayer", "blindRule") if k in req}
    if len(stack) == 2:
        if intent or via_chain is not None or req.keys() & {"manualLayers", "viaChain"} or summary.get("copperLayers", 2) != 2:
            raise ValueError("unexpected multilayer evidence")
        return {}

    net = req["nets"][0]
    spans = _spans(base, stack)
    added = _added(base, reopened, net)
    if (_added(base, after, net) != added
            or any(_spans(stage, stack) != spans for stage in (after, reopened))):
        raise ValueError("layer or via drift on reopen")
    lines, vias = (Counter(rows.values()) for rows in added)
    plan = _load(run, "plan")
    if (not lines.keys() <= set(stack) or not vias.keys() <= spans.keys()
            or any(row["net"] != net or type(row["layer"]) is not int for row in plan["lines"])
            or Counter(row["layer"] for row in plan["lines"]) != lines
            or Counter(row.get("blindRule", "") for row in plan["vias"]) != vias
            or any(row["net"] != net or row.get("blindRule") == "" or row["layers"] != spans[row.get("blindRule", "")]
                   or any(type(i) is not int for i in row["layers"]) for row in plan["vias"])):
        raise ValueError("host copper disagrees with plan")
    _check_intent(intent, stack, lines, vias, spans)
    if "manualLayers" in req or "viaChain" in req:
        if intent or not {"manualLayers", "viaChain"} <= req.keys():
            raise ValueError("mixed or incomplete chain intent")
        if via_chain is not None and list(via_chain) != req["viaChain"]:
            raise ValueError("chain differs from frozen intent")
        via_chain = req["viaChain"]
        intent["manualLayers"] = req["manualLayers"]
    if via_chain is not None:
        intent.update(_review_chain(run, req, plan, stack, via_chain))
    elif req.get("agent", {}).get("bundled") is False and len(vias) == 3 and "" not in vias:
        raise ValueError("external three-rule route requires --via-chain")

    counts, details = Counter(), []
    for name, count in sorted(vias.items()):
        span = spans[name]
        kind = "through" if not name else "blind" if 1 in span or 2 in span else "buried"
        counts[kind] += count
        item = dict(kind=kind, layers=span, count=count)
        if name:
            item["blindRule"] = name
        details.append(item)
    totals = dict(copperLayers=len(stack), linesAdded=lines.total(), viasAdded=vias.total(),
                  linesAddedByLayer={str(i): lines[i] for i in stack})
    via_totals = {kind + "ViasAdded": counts[kind] for kind in ("blind", "buried", "through")}
    # The controller omits via subtotals on boards without any named rules.
    if len(spans) > 1 or summary.keys() & via_totals.keys():
        totals.update(via_totals)
    if any(summary.get(k) != v for k, v in totals.items()):
        raise ValueError("host layer totals disagree")
    return dict(totals | via_totals | intent, layerOrder=stack, viaSpans=details)


def _diagnostic_refresh(run: Path, req: dict, summary: dict, first: dict, fresh: dict,
                        samples: list[dict]) -> dict | None:
    """Check the controller's verified refresh receipt and independent renderer."""
    if summary.get("diagnosticReload") is not True:
        if (run / "refreshed.json").exists() or (run / "refreshed-intent.json").exists():
            raise ValueError("unexpected diagnostic refresh")
        return None
    if summary["explicitSave"] is not False or (run / "save-intent.json").exists():
        raise ValueError("diagnostic refresh requires editor persistence")
    middle = _load(run, "refreshed-intent")
    if (middle["binding"] != first["binding"]
            or type(middle["session"]) is not str or not middle["session"]
            or type(middle["renderer"]) is not int or middle["renderer"] <= 0
            or any(middle[key] in (first[key], fresh[key]) for key in ("session", "renderer"))):
        raise ValueError("diagnostic renderer not independent")
    receipt = _load(run, "agent-host")
    for name in ("after", "after-intent", "refreshed", "refreshed-intent", "reopened", "reopened-intent", "disk"):
        if _digest(task_file(run, name + ".json", ".json")) != receipt[name]:
            raise ValueError("diagnostic host receipt changed")
    refreshed = _load(run, "refreshed")
    base, after, reopened = samples
    net = tuple(req["nets"]) if len(req["nets"]) > 1 else req["nets"][0]
    states = [_stage(sample, net) for sample in (base, after, refreshed, reopened)]
    retained = {kind: count for kind, count in states[0]["drc"].items() if kind != "Connection Error"}
    # The controller verifies the exact Import Changes leaf, allowing only its
    # regenerated diagnostic index. Independently bind its count at each stage.
    if retained and ("netRoutes" not in req or retained != {"Netlist Error": 1}
                     or any(summary.get(kind + stage) != 1
                            for kind in ("netlistErrors", "importChanges") for stage in ("Before", "After"))):
        raise ValueError("unexpected diagnostic baseline DRC")
    if (states[0]["ratlines"] != states[0]["targetRatlines"]
            or not states[1]["targetRatlines"] or states[1]["ratlines"] != states[1]["targetRatlines"]
            or any(gap["length"] != 0 or gap["start"] != gap["end"] for gap in after["rats"]["items"])
            or {kind: count for kind, count in states[1]["drc"].items() if kind != "Connection Error"} != retained
            or any(state["ratlines"] or state["drc"] != retained for state in states[2:])
            or _added(base, refreshed, net) != _added(base, reopened, net)
            or _spans(refreshed, _load(run, "agent/snapshot")["copperLayers"])
            != _spans(reopened, _load(run, "agent/snapshot")["copperLayers"])):
        raise ValueError("diagnostic refresh evidence incomplete")
    return states[2]


def summarize(run: Path, source: Path, recovery: dict, *, via_chain: ViaChain | None = None) -> dict:
    """Add original-file and per-stage checks to a successful controller recovery."""
    if (recovery.get("ok") is not True or recovery.get("reason") != "verified"
            or recovery.get("retry") is not False or recovery.get("run") != run.name):
        raise ValueError("controller did not verify this run")
    summary = recovery["summary"]
    req = _load(run, "request")
    if (req["engine"] != "pcbrouteagent" or req["run"] != run.name or not 1 <= len(req["nets"]) <= 32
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
    samples = [_load(run, name) for name in ("base", "after", "reopened")]
    targets = tuple(req["nets"]) if len(req["nets"]) > 1 else req["nets"][0]
    base, after, reopened = (_stage(sample, targets) for sample in samples)
    if isinstance(targets, tuple) and any(count < 1 for count in base["targetRatlinesByNet"].values()):
        raise ValueError("missing baseline target ratline")
    refreshed = _diagnostic_refresh(run, req, summary, first, fresh, samples)
    effective_after = after if refreshed is None else refreshed
    if base["targetRatlines"] < 1 or effective_after["targetRatlines"] or effective_after != reopened:
        raise ValueError("inconsistent write or reopen")
    for stage, suffix in ((base, "Before"), (reopened, "After")):
        if (stage["ratlines"] != summary["ratlines" + suffix]
                or sum(stage["drc"].values()) != summary["drc" + suffix]):
            raise ValueError("host totals disagree")
    return {"status": "verified", "run": run.name, "sourceFilesChecked": len(req["files"]),
            "sourceDigest": original, "savedDigest": saved, "independentReopen": True,
            "save": "explicit" if summary["explicitSave"] else "editor-persisted",
            "linesAdded": summary["linesAdded"], "viasAdded": summary["viasAdded"],
            "base": base, "after": after, "reopened": reopened,
            **({"diagnosticReload": True, "refreshed": refreshed} if refreshed is not None else {}),
            **_layers(run, req, summary, *samples, via_chain=via_chain)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("run", "source", "controller", "python", "collector"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--via-chain", nargs=3, metavar=("ENTRY", "BURIED", "EXIT"),
                        help="verify an external agent's ordered via rules and workboard files")
    args = parser.parse_args(argv)
    # No executable or input path comes from the captured request.
    cmd = [args.python.absolute(), "-I", "-B", "-c", _BOOTSTRAP, args.controller.absolute(),
           "--collector", args.collector.absolute(), "--recover", args.run.absolute()]
    try:
        proc = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
        recovery = parse_object(proc.stdout)
        if (recovery.get("ok") is False and recovery.get("retry") is False and recovery.get("run") == args.run.name
                and recovery.get("reason") in ("incomplete", "disk-changed", "write-unknown", "save-unknown", "saved-unverified")):
            print(json.dumps(dict(status="unverified", reason=recovery["reason"], retry=False, run=args.run.name)))
            return 1
        proc.check_returncode()
        result = summarize(args.run.absolute(), args.source.absolute(), recovery, via_chain=args.via_chain)
    except (ValueError, KeyError, IndexError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "unverified", "reason": type(exc).__name__, "retry": False}))
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
