"""Derive an explicitly authorized multilayer project from a frozen real source."""
from __future__ import annotations

import argparse
import json
import runpy
import shutil
from decimal import Decimal
from pathlib import Path


def _append_records(raw, pcb, replacements):
    rows = raw.splitlines(keepends=True)
    start = end = None
    ticket = -1
    for index, row in enumerate(rows):
        head, body = row.decode("utf-8-sig").split("||", 1)
        head = json.loads(head)
        ticket = max(ticket, head["ticket"])
        if head["type"] == "DOCHEAD":
            if start is not None and end is None:
                end = index
            doc = json.loads(body.rstrip("\r\n").removesuffix("|"))
            if (doc["docType"], doc["uuid"]) == ("PCB", pcb):
                if start is not None:
                    raise ValueError("ambiguous PCB section")
                start = index
    if start is None:
        raise ValueError("missing PCB section")
    end = len(rows) if end is None else end
    prefix = b"".join(rows[:end])
    if not prefix.endswith(b"\n"):
        prefix += b"\n"
    additions = []
    for offset, ((kind, identity), body) in enumerate(replacements.items(), 1):
        header = dict(type=kind, id=identity, ticket=ticket + offset)
        additions.append((_compact(header) + "||" + _compact(body) + "|\n").encode())
    return b"".join([prefix, *additions, *rows[end:]])


def _compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _layer_key(kind, layer):
    return kind, _compact([kind, layer])


def _stack_changes(active, layers, source_order):
    if source_order != [1, 2]:
        raise ValueError("expected the two-layer source stack")
    # Preserve total physical thickness and all existing outer copper material.
    if layers not in range(4, 21, 2):
        raise ValueError("expected an even stack of 4–20 layers")
    changes = {}
    inner = list(range(15, 13 + layers))
    for layer in inner:
        key = _layer_key("LAYER", layer)
        body = active[key]
        if body["layerType"] != "SIGNAL" or body["use"] or body["locked"]:
            raise ValueError("expected unused original inner signal layer")
        modified = dict(body, use=True, show=True)
        # The native source has one malformed display colour on inactive Inner10.
        # The earlier accepted twelve-layer donor used the valid equivalent.
        if layer == 24 and body["inactiveColor"] == "#a.492f":
            modified["inactiveColor"] = "#15492f"
        changes[key] = modified
    substrate = active[_layer_key("LAYER", 361)]
    physical = active[_layer_key("LAYER_PHYS", 361)]
    foil = active[_layer_key("LAYER_PHYS", 1)]
    # Thinner finished foil for the high-layer test vehicle.
    inner_thickness = Decimal("0.6" if layers > 12 else "1.378")
    room = Decimal(str(physical["thickness"])) - inner_thickness * len(inner)
    if layers == 4:
        dielectric = [Decimal("7.874"), room - Decimal("15.748"), Decimal("7.874")]
    else:
        # Whole micromil units, with the remainder in the central gap.
        units = int(room * 1000)
        thickness, remainder = divmod(units, layers - 1)
        dielectric = [Decimal(thickness) / 1000] * (layers - 1)
        dielectric[layers // 2 - 1] += Decimal(remainder) / 1000
    if any(thickness <= 0 for thickness in dielectric) or sum(dielectric) != room:
        raise ValueError("invalid dielectric thickness")
    changes[_layer_key("LAYER_PHYS", 361)] = dict(physical, thickness=float(dielectric[0]))
    for index, layer in enumerate(inner):
        for kind, lid, body in (
            ("LAYER", 362 + index, dict(substrate, layerId=362 + index, layerName=f"Dielectric{index + 2}")),
            ("LAYER_PHYS", layer, dict(foil, thickness=float(inner_thickness), zIndex=1002 + index * 2)),
            ("LAYER_PHYS", 362 + index, dict(physical, thickness=float(dielectric[index + 1]),
                                            zIndex=1003 + index * 2)),
        ):
            key = _layer_key(kind, lid)
            if key in active:
                raise ValueError("unexpected earlier dielectric or inner physical record")
            changes[key] = body
    blind_key = ("RULE", '["RULE","BLIND","blindVia"]')
    blind = active[blind_key]
    if blind["ruleContext"]["blinds"]["content"] or blind["ruleState"] != "DEFAULT":
        raise ValueError("expected an original empty blind rule")
    if layers > 12:
        return changes, [1, *inner, 2], []
    last = layers - 2
    chain = [
        ("TopInner1", 1, inner[0]),
        (f"Inner1Inner{last}", inner[0], inner[-1]),
        (f"TopInner{last}", 1, inner[-1]),
    ]
    rows = [dict(name=name, staLayerId=a, endLayerId=b, viaSizeRule="viaSize")
            for name, a, b in chain]
    changes[blind_key] = dict(blind, ruleContext={**blind["ruleContext"], "blinds": {"content": rows}})
    return changes, [1, *inner, 2], [item[0] for item in chain]


def _target_routes(original, active, count, chain_net, manual_net):
    if type(count) is not int or not 2 <= count <= 32:
        raise ValueError("expected 2–32 target nets")
    # The chain requires zero target copper. Manual and ordinary nets
    # retain all original geometry except their authorized bridge cuts.
    indexed = {route["net"]: route for route in original}
    if (len(indexed) != len(original) or chain_net == manual_net
            or chain_net not in indexed or manual_net not in indexed):
        raise ValueError("distinct chain and manual-layer targets required")
    chain_copper = [dict(type=kind, id=identity, body=body)
                    for (kind, identity), body in active.items()
                    if kind in ("LINE", "VIA") and body["netName"] == chain_net]
    if not chain_copper:
        raise ValueError("expected existing chain copper to remove")
    adjusted = [dict(net=chain_net, remove=chain_copper), indexed[manual_net]]
    adjusted.extend(route for route in original if route["net"] not in (chain_net, manual_net))
    if len(adjusted) < count:
        raise ValueError("insufficient target nets")
    return adjusted


def prepare(source, manifest, count, layers, chain_net, manual_net, output):
    from route_agent.engines.kicad.paths import require_pcbworld

    require_pcbworld()
    from pcb_world.lceda.effective_rules import effective_rules
    from pcb_world.lceda.eprj3 import parse_container
    from pcb_world.lceda.stack import source_stack
    from pcb_world.lceda.strict_source import load_strict

    common = runpy.run_path(str(Path(__file__).with_name("prepare_lceda_scale_copy.py")))
    active_docs, digest = common["active_documents"], common["digest"]
    source = source.resolve(strict=True)
    pcb = manifest["pcb"]
    document = ("PCB", pcb)
    board_candidates = []
    for board in sorted((source.parent / "pcb").glob("*.epcb2")):
        if any((d.doc_type, d.uuid) == document for d in parse_container(board)):
            board_candidates.append(board)
    if len(board_candidates) != 1:
        raise ValueError("missing or ambiguous original board")
    original_board, = board_candidates
    original_bytes = original_board.read_bytes()
    relative = original_board.relative_to(source.parent).as_posix()
    if layers > 12:
        # Reuse the authorized bridge cuts, changing only the physical stack.
        files = common["inventory"](source.parent)
        nets = manifest["nets"]
        if (files != manifest["preparedFiles"] or len(nets) != count or not 2 <= count <= 32
                or len(set(nets)) != count or manual_net not in nets
                or manifest["netRoutes"] != [dict(net=n) for n in nets]
                or output.resolve().is_relative_to(source.parent)):
            raise ValueError("expected an inventoried through-via source and target")
        source_digest = files[relative]
    else:
        source_digest = manifest["sourceDigest"]
    if digest(original_bytes) != source_digest:
        raise ValueError("stack manifest differs from the frozen original board")
    initial = load_strict(original_board, pcb, source_digest)
    original_docs = active_docs(parse_container(original_board, source_bytes=original_bytes, strict=True))
    active = original_docs[document]
    initial_rules = effective_rules(initial)
    changes, order, chain = _stack_changes(active, layers, source_stack(initial))
    if chain:
        original = manifest["cutRoutes"]
        common["select_cuts"](manifest, len(original), active)
        adjusted = _target_routes(original, active, count, chain_net, manual_net)
        proof = common["prepare"](source, {**manifest, "cutRoutes": adjusted}, count, output)
        routes = [dict(net=chain_net, manualLayers=[order[1], order[-2]], viaChain=chain),
                  dict(net=manual_net, manualLayer=16),
                  *[dict(net=name) for name in proof["nets"][2:]]]
    else:
        output.mkdir(mode=0o700, parents=True)
        folder = output / "project"
        shutil.copytree(source.parent, folder)
        proof = dict(status="prepared", project=str((folder / source.name).resolve()), pcb=pcb, nets=nets,
                     sourceFiles=files, preparedFiles=files,
                     preservedCopper=sum(k[0] in {"LINE", "VIA"} for k in active))
        routes = [dict(net=n, manualLayer=order[-2]) if n == manual_net else dict(net=n) for n in nets]
    copied = Path(proof["project"]).parent / original_board.relative_to(source.parent)
    raw = copied.read_bytes()
    before = active_docs(parse_container(copied, source_bytes=raw, strict=True))
    after_bytes = _append_records(raw, pcb, changes)
    after = active_docs(parse_container(copied, source_bytes=after_bytes, strict=True))
    expected = {**before, document: {**before[document], **changes}}
    if after != expected or set(changes) & {key for key in before[document] if key[0] in ("LINE", "VIA")}:
        raise ValueError("unexpected active geometry change")
    copied.write_bytes(after_bytes)
    frozen = load_strict(copied, pcb, digest(after_bytes))
    if source_stack(frozen) != order:
        raise ValueError("stack order failed strict source validation")
    # All dimensions continue to use the original metric default and minimum
    # from the named RADIUS rule, including the existing normal through vias.
    rules = effective_rules(frozen)
    via_keys = ("via_diameter_mm", "via_drill_mm", "min_via_diameter_mm", "min_via_drill_mm")
    via_dimensions = {key: rules[key] for key in via_keys}
    if via_dimensions != {key: initial_rules[key] for key in via_keys}:
        raise ValueError("existing via size rule changed")
    prepared_files = {**proof["preparedFiles"], relative: digest(after_bytes)}
    if (common["inventory"](copied.parent.parent) != prepared_files
            or common["inventory"](source.parent) != proof["sourceFiles"]):
        raise ValueError("unrelated project source file changed")
    proof.update(preparedFiles=prepared_files, copperLayers=order, netRoutes=routes,
                 originalCopperLayers=[1, 2], viaDimensionsMm=via_dimensions,
                 stackChanges=[dict(type=key[0], id=key[1], before=before[document].get(key), after=body)
                               for key, body in changes.items()])
    (output / "stack-proof.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n")
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--nets", type=int, choices=range(2, 33), default=4)
    parser.add_argument("--layers", type=int, choices=range(4, 21, 2), required=True)
    parser.add_argument("--chain-net", default="$1N139")
    parser.add_argument("--manual-net", default="$1N138")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    proof = prepare(args.source, json.loads(args.manifest.read_bytes()), args.nets, args.layers,
                    args.chain_net, args.manual_net, args.output)
    print(json.dumps({key: proof[key] for key in ("status", "project", "pcb", "copperLayers", "nets",
                                                "netRoutes", "preservedCopper")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
