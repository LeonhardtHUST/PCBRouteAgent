"""Build fresh single-net acceptance fixtures from a verified Blink routing receipt.

The exported files are test sources. The controller must still preview, copy,
solve and accept each project independently.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import subprocess
from collections import Counter
from pathlib import Path

COPPER_LAYERS = (4, 6, 8, 10, 12)
HISTORY = "out/routing/synced/linux/project-24b54c33114c43ea8873bb99b1bf0106"
PCB = "pcb/PCB1.epcb2"
NON_TARGET = {"GND", "V_LED"}


def _records(raw):
    for row in raw.splitlines():
        header, body = row.removesuffix("|").split("||", 1)
        yield json.loads(header), json.loads(body) if body else None


def _pcb_records(raw):
    active = False
    for header, body in _records(raw):
        if header["type"] == "DOCHEAD":
            active = body["docType"] == "PCB"
        if active:
            yield header, body


def _key(header):
    return header["type"], header.get("id")


def _copper(raw):
    result = {}
    for header, body in _pcb_records(raw):
        if header["type"] in {"LINE", "VIA"}:
            key = _key(header)
            if key in result or body is None:
                raise ValueError("ambiguous or deleted copper record")
            result[key] = (header, body)
    return result


def _layout(raw):
    """Ignore only the main PCB identity and copper stack records."""
    inventory = Counter()
    doc = None
    for header, body in _records(raw.decode()):
        kind = header["type"]
        if kind == "DOCHEAD":
            doc = (body["docType"], None if body["docType"] == "PCB" else body["uuid"])
        elif not (doc[0] == "PCB" and kind in {"LAYER", "LAYER_PHYS"}):
            inventory[(doc, kind, json.dumps(body, sort_keys=True))] += 1
    return inventory


def _recover(connect, receipt, controller_python, collector):
    script = (connect / "integrations/pcbworld-m1/project_route.py").resolve(strict=True)
    bootstrap = ("import pathlib, runpy, sys; "
                 "p=pathlib.Path(sys.argv.pop(1)).resolve(strict=True); "
                 "sys.path.insert(0,str(p.parent)); runpy.run_path(str(p),run_name='__main__')")
    completed = subprocess.run(
        [str(controller_python), "-I", "-B", "-c", bootstrap, str(script),
         "--collector", str(collector), "--recover", str(receipt)],
        check=True, capture_output=True, timeout=120,
    )
    result = json.loads(completed.stdout)
    summary = result["summary"]
    if (result["ok"] is not True or result["reason"] != "verified"
            or result["retry"] is not False or result["run"] != receipt.name
            or summary["reopened"] is not True or summary["drcAfter"] != 0 or summary["ratlinesAfter"] != 0):
        raise ValueError("historic non-target copper lacks clean host recovery")


def _prewired(receipt, four_pcb):
    request = json.loads((receipt / "request.json").read_bytes())
    original = (receipt / "original.epcb2").read_bytes()
    if (original != four_pcb or request["board"] != PCB
            or request["files"][PCB] != hashlib.sha256(original).hexdigest()
            or request["nets"] != ["GND", "LED_X", "V_LED"]):
        raise ValueError("historical routing source differs from generated four-layer specimen")
    before = _copper(json.loads((receipt / "base.json").read_bytes())["source"])
    after = _copper(json.loads((receipt / "reopened.json").read_bytes())["source"])
    if any(key not in after or body != after[key][1] for key, (_, body) in before.items()):
        raise ValueError("historical routing did not preserve original copper")
    added = [record for key, record in after.items() if key not in before and record[1]["netName"] in NON_TARGET]
    if (len(added) != 21 or sum(header["type"] == "LINE" for header, _ in added) != 17
            or any(body["layerId"] not in (1, 2, 16) for header, body in added if header["type"] == "LINE")
            or any(body["viaType"] != "NORMAL" or body["ruleName"] for header, body in added if header["type"] == "VIA")):
        raise ValueError("unexpected routing delta in verified four-layer specimen")
    return added


def _modify(raw, layers, records, original_layout, via_rules, compact):
    # All geometry and non-stack rules must match the four-layer donor.
    # Existing copper IDs can vary with the generator's ticket allocation.
    if _layout(raw) != original_layout:
        raise ValueError("generated board layout differs from verified donor")
    contents = list(_records(raw.decode()))
    keys = {_key(header) for header, _ in contents}
    ticket = max(header.get("ticket", 0) for header, _ in contents)
    active = False
    updated = set()
    for header, body in contents:
        if header["type"] == "DOCHEAD":
            active = body["docType"] == "PCB"
        elif active and header["type"] == "RULE" and body:
            name = tuple(json.loads(header["id"]))
            if name == ("RULE", "RADIUS", "viaSize"):
                body["ruleContext"].update(defRadius=12, defInner=6)
                updated.add(name)
            elif name == ("RULE", "BLIND", "blindVia"):
                body["ruleContext"]["blinds"]["content"] = via_rules(layers, True)
                updated.add(name)
            elif name == ("RULE", "AUTO_ROUTER", "Common"):
                if body["ruleContext"]["layers"] != [1, 2, 12]:
                    raise ValueError("unexpected default auto-routing layers")
                updated.add(name)
    if len(updated) != 3:
        raise ValueError("required rule inventory missing")
    for header, body in records:
        if _key(header) in keys:
            raise ValueError("historical copper identity collides with new project")
        ticket += 1
        keys.add(_key(header))
        contents.append((dict(header, ticket=ticket), body))
    return "|\n".join(compact(header) + "||" + (compact(body) if body is not None else "")
                      for header, body in contents).encode()


def build(connect, layers, receipt, controller_python, collector):
    generator = runpy.run_path(str(connect / "scripts/prepare-routing-multilayer.py"))
    four, _ = generator["build"](barrier=True, layers=4)
    _recover(connect, receipt, controller_python, collector)
    additions = _prewired(receipt, four[PCB])
    original_layout = _layout(four[PCB])
    files, notice = generator["build"](barrier=True, layers=layers)
    files[PCB] = _modify(files[PCB], layers, additions, original_layout, generator["via_rules"],
                         generator["prepare"].compact)
    index, pcb = generator["identity"](layers)
    return {**files, "LICENSE": notice}, index, pcb


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connect-root", required=True, type=Path)
    parser.add_argument("--layers", required=True, type=int, choices=COPPER_LAYERS)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--receipt", type=Path, help="override the registered clean four-layer receipt")
    runtime = Path.home() / ".local/share/lceda-connect/routing"
    parser.add_argument("--controller-python", type=Path, default=runtime / "venv/bin/python")
    parser.add_argument("--collector", type=Path, default=runtime / "collector")
    args = parser.parse_args()
    connect = args.connect_root.resolve(strict=True)
    receipt = (args.receipt or connect / HISTORY).resolve(strict=True)
    files, index, pcb = build(connect, args.layers, receipt, args.controller_python.absolute(), args.collector.absolute())
    args.output.mkdir(mode=0o700)
    for name, data in files.items():
        destination = args.output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(data)
    print(json.dumps(dict(project=str(args.output.resolve() / index), pcb=pcb, net="LED_X",
                          manualLayers=[15, args.layers + 12],
                          viaChain=["TopInner1", f"Inner1Inner{args.layers - 2}", f"TopInner{args.layers - 2}"],
                          nonTargetSource=receipt.name)))


if __name__ == "__main__":
    main()
