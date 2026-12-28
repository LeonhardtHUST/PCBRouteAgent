"""Bind RFSoC DFE BOM properties to reopened copper and solve passive loads.

Run as python -m scripts.lceda_load in the benchmark environment. The controller
separately attests the save, independent reopen and protected-copper delta.
"""

import argparse
import json
import math
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from . import lceda_board_sweep as sweep
from . import lceda_load_pdn as pdn
from . import prepare_lceda_rfsoc as source
from .lceda_board_sweep import circuit, field, geometry
from .lceda_coupon_sim import digest, read, require


def nominal(ref, props):
    """Require agreement with the source part description, including units."""
    kind = ref.rstrip("0123456789")
    patterns = {"C": ("CAP Ceramic ", r"(pF|uF)"), "R": ("RES SMD ", r"(K|M|)"),
                "L": ("IND Fixed ", r"(uH)")}
    if kind not in patterns:
        return None, "no supported passive model"
    prefix, unit = patterns[kind]
    pattern = r"([0-9]+(?:\.[0-9]+)?)" + unit
    label = props.get("ALTIUM_VALUE", "")
    value = re.fullmatch(pattern, label)
    desc = re.match(prefix + pattern + r"\s", props.get("PART DESC", "").replace("µ", "u"))
    if not value or not desc or not props.get("PART_NUMBER"):
        return None, "missing part number or unverified value"
    if value.groups() != desc.groups() or not props.get("Description", "").endswith(" " + label):
        return None, "conflicting values"
    size = re.search(r"Type (\d{4})\b", props["PART DESC"])
    if size and props["Value"].startswith(("CC", "CR")) and not props["Value"].endswith(size[1]):
        return None, "conflicting package"
    scales = {"pF": 1e-12, "uF": 1e-6, "uH": 1e-6, "": 1, "K": 1e3, "M": 1e6}
    return float(value[1])*scales[value[2]], None


def bind(board, saved, data, stack, order):
    """Replay the pinned importer's footprint IDs and pad merges for every component."""
    pcb, docs = geometry.documents(saved)
    require(pcb == source.uid(source.PCB_HASH) and order[::2] == list(source.COPPER.values())
            and order[1::2] == list(range(361, 380)), "wrong RFSoC PCB or stack order")
    setup, = source.nodes(board, "setup")
    layers, = source.nodes(setup, "stackup")
    ids = {**source.COPPER, "F.Mask": 5, "B.Mask": 6, **{f"dielectric {i}": 360+i for i in range(1, 20)}}
    for layer in source.nodes(layers, "layer"):
        if layer[1] in ids:
            row = stack[ids[layer[1]]]
            require(source.mil(source.value(layer, "thickness")) == row["thickness"] and
                    all(row.get(k) == source.value(layer, name, None) for k, name in
                        (("material", "material"), ("permittivity", "epsilon_r"), ("lossTangent", "loss_tangent"))),
                    "changed source stack")
    rows, libraries, inventory = {}, {}, {}
    functions = defaultdict(set)
    for fp in source.nodes(board, "footprint"):
        source.place(fp, {"FOOTPRINT": {}}, rows, libraries)
        props = {p[1]: p[2] for p in source.nodes(fp, "property")}
        ref = props["Reference"]
        for pad in source.nodes(fp, "pad"):
            functions[ref, pad[1]].add(source.value(pad, "pinfunction", None))
        require(ref not in inventory and props.get("REFDES", ref) == ref, "ambiguous designator")
        value, reason = nominal(ref, props)
        keep = ("Value", "Description", "ALTIUM_VALUE", "MFG.#1", "PART_NUMBER", "PART DESC")
        inventory[ref] = dict(uuid=source.value(fp, "uuid"), footprint=fp[1], nominalSI=value, excluded=reason,
                              properties={k: props.get(k) for k in keep}, pads=[])
    disk = docs[pcb]
    for kind in ("ATTR", "PAD_NET", "COMPONENT"):
        expected = {i: x for (k, i), x in rows.items() if k == kind}
        if kind == "COMPONENT":
            # The accepted rf14 repair moves U3 inwards by 6 mil.
            key = "d53b614a8c10aacd"
            expected[key]["x"] += 6
        require(expected == {i: x for (k, i), x in disk.items() if k == kind}, "changed " + kind)
    for uid, (kind, expected) in libraries.items():
        if kind == "FOOTPRINT":
            require({i: v for i, v in expected.items() if i[0] == "PAD"} ==
                    {i: v for i, v in docs[uid].items() if i[0] == "PAD"}, "changed footprint lands")
    terminals = defaultdict(dict)
    pin_functions = {}
    for (kind, key), record in rows.items():
        if kind != "PAD_NET":
            continue
        _, cid, num, pid = json.loads(key)
        ref = rows["ATTR", cid + "a1"]["value"]
        net = record["padNet"]
        labels = functions[ref, num]
        function = next(iter(labels)) if len(labels) == 1 else None
        pin_functions[cid+pid] = function
        inventory[ref]["pads"].append(dict(id=cid+pid, number=num, net=net, pinFunction=function))
        if net:
            terminals[net][cid+pid] = ref + "." + num
    require(terminals == {net: {p["PrimitiveId"]: p["pin"] for p in d["pads"]} for net, d in data.items()},
            "different source net or pad inventory")
    positions = {}
    for net in data.values():
        for pad in net["pads"]:
            pad["pinFunction"] = pin_functions[pad["PrimitiveId"]]
            positions[pad["PrimitiveId"]] = dict(layer=pad["Layer"], xyMil=[pad["X"], pad["Y"]])
            if pad["diskHole"]:
                cid, key = pad["PrimitiveId"][:16], pad["PrimitiveId"][16:]
                fid = rows["ATTR", cid + "a0"]["value"]
                pad["unused"] = docs[fid]["PAD", key].get("unusedInnerLayers", [])
    for part in inventory.values():
        for terminal in part["pads"]:
            terminal.update(positions.get(terminal["id"], {}))
    return inventory


def sections(path, stack, order, expected, inputs):
    require(digest(path) == expected, "unverified section archive")
    info = read(path)
    require(info.get("evidence") == {k: inputs[k] for k in ("saved", "reopened")}, "wrong section board")
    for module in (sweep, geometry, geometry.native, field, circuit, field.native, field.native.model, field.native.lceda_microstrip):
        code = Path(module.__file__)
        require(info["programs"][code.name] == digest(code), "changed section solver")
    require(info["summary"]["numericalAgreement"] and info["layerOrder"] == order
            and info["stack"] == {str(k): v for k, v in stack.items()}, "different section stack")
    profiles = {layer: field.section(stack, order, layer) for layer in order[::2]}
    require(info["profiles"] == {str(k): v for k, v in profiles.items()}, "different section materials")
    grids = {(g["layer"], g["widthMil"]): g for g in info["sections"] if g["passed"]}
    require(len(grids) == len(info["sections"]) and grids, "duplicate or unverified sections")
    return grids, circuit.parameters(grids, profiles, False)


def loaded(s, ohms):
    """Input reflection and load voltage per unit incident wave at the source pad."""
    require(0 < ohms < np.inf and np.isfinite(s).all(), "invalid termination or scattering matrix")
    gamma = (ohms-50)/(ohms+50)
    forward = s[..., 1]/(1-gamma*s[..., 3])
    result = np.stack((s[..., 0] + gamma*s[..., 2]*forward, (1+gamma)*forward), axis=-1)
    require(np.isfinite(result).all(), "nonfinite loaded response")
    return result


def signal_path(net, start, pin):
    links, nodes = geometry.graph(net)
    if net["pours"] or len(nodes) != len(net["pads"]) or len(set(nodes.values())) != len(nodes):
        return None
    # A very short line inside a single via can appear as a self-loop. Bound
    # both caps in the same land before collapsing its ideal contact.
    enclosed = set()
    for via in net["vias"]:
        key = via["PrimitiveId"]
        for end, line in links.get(key, []):
            if key == end and line["layer"] not in via["unused"] and all(
                math.dist(point, (via["X"], via["Y"])) + line["widthMil"]/2 < via["Diameter"]/2
                for point in line["xyMil"]
            ):
                enclosed.add(line["id"])
        if key in links:
            links[key] = [(end, line) for end, line in links[key] if line["id"] not in enclosed]
    tree = geometry.route(links, nodes[start], nodes[pin])
    return (*tree, sorted(enclosed)) if tree else None


def finer_cells(edges):
    # The shared pi solver takes 0.5 / 0.25 mm steps. Use a half-metre
    # length unit with half the per-metre Z and Y for 0.25 / 0.125 mm.
    return [(a, b, key, length*2) for a, b, key, length in edges]


def signals(data, parts, planes, grids, params, curves, out):
    """Single shunt resistor to a verified return rail. Keep all open receiver stubs."""
    results, skipped = {}, {}
    per_half_metre = {k: v/2 for k, v in params.items()}
    for name, net in data.items():
        pins = sorted(p["pin"] for p in net["pads"])
        resistors = [p for p in pins if p.startswith("R")]
        devices = [p for p in pins if p.startswith(("U", "J"))]
        if name in planes:
            continue
        if len(resistors) != 1 or len(devices) != len(pins)-1 or not devices:
            skipped[name] = "requires one resistor and at least one U or J, with no other pads"
            continue
        pin, = resistors
        ref, number = pin.split(".")
        part = parts[ref]
        other = [p for p in part["pads"] if p["number"] != number]
        if len(other) != 1 or other[0]["net"] not in planes:
            skipped[name] = "no plane termination"
            continue
        rail = other[0]["net"]
        far = ref + "." + other[0]["number"]
        if not part["nominalSI"] or other[0]["id"] not in planes[rail].contacts:
            skipped[name] = part["excluded"] or "jumper or unconfirmed rail contact"
            continue
        start = min(devices, key=lambda p: (not p.startswith("U9."), p))
        tree = signal_path(net, start, pin)
        if not tree or any((line["layer"], line["widthMil"]) not in grids for line in net["lines"]):
            skipped[name] = "unknown section" if tree else "unverified endpoint tree"
            continue
        main, stubs, enclosed = tree
        path, branches = circuit.compact(main, stubs)
        args = finer_cells(path), finer_cells(branches), per_half_metre, False
        scattering = np.stack((circuit.distributed(path, branches, params, False),
                               circuit.nodal(*args, False), circuit.nodal(*args, True)))
        v = loaded(scattering, part["nominalSI"])
        key = f"si{len(results)}"
        curves[key] = v
        delta = float(np.max(abs(v[0]-v[2])))
        refinement = float(np.max(abs(v[1]-v[2])))
        peak = int(np.argmax(abs(v[0, :, 0])))
        spice = circuit.spice(*args, peak, out/key)
        error = float(np.max(abs(loaded(spice, part["nominalSI"])-v[2, peak])))
        results[name] = dict(source=start, resistorPin=pin, returnPin=far, rail=rail, ohm=part["nominalSI"],
                             openPads=[p for p in devices if p != start], curve=key, peakReflection=abs(v[0, peak, 0]),
                             peakHz=circuit.FS[peak], maxAbs=delta, refinement=refinement, ngspiceAbs=error,
                             main=[l["id"] for a, b, l in main], branches=[l["id"] for a, b, l in stubs],
                             viaIds=[p["PrimitiveId"] for p in net["vias"]], enclosed=enclosed,
                             numericalAgreement=delta <= .02 and refinement <= .01 and error <= 1e-6)
    return results, skipped


def simulate(saved, reopened, sections_path, sections_sha256, out):
    def hashes():
        return dict(saved=digest(saved), reopened=digest(reopened), sections=digest(sections_path),
                    kicad=digest(source.SOURCE / "bpm_dfe.kicad_pcb"))

    def programs():
        return {p.name: digest(p) for p in [Path(__file__), *(Path(m.__file__) for m in
                (source, geometry, geometry.native, geometry.readback, field, circuit, pdn, sweep, field.native,
                 field.native.model, field.native.lceda_microstrip))]}

    code, inputs = programs(), hashes()
    text = saved.read_text()
    data, stack, order, pours, proof = geometry.extract(text, read(reopened))
    require(not proof["ratlines"] and not proof["drcCategories"], "open ratlines or DRC errors")
    parts = bind(source.source_board(), text, data, stack, order)
    grids, params = sections(sections_path, stack, order, sections_sha256, inputs)
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    print("Matched KiCad parts, reopened terminals, copper and stack", flush=True)
    planes = {name: pdn.Plane(net, stack, order, pours, name == "GND") for name, net in data.items()
              if net["pours"] and (name == "GND" or sweep.POWER.match(name.split("/")[-1]))}
    curves = dict(signalHz=circuit.FS, pdnHz=pdn.FREQ)
    power, omitted = pdn.solve(data, planes, parts, curves, out)
    print(f"Solved {len(power)} decoupling networks", flush=True)
    si, skipped = signals(data, parts, planes, grids, params, curves, out)
    np.savez_compressed(out/"curves.npz", **curves)
    (out/"parts.json").write_text(json.dumps(parts, indent=2, allow_nan=False) + "\n")
    require(inputs == hashes() and code == programs(), "source changed during solve")
    require(len(si)+len(skipped)+len(planes) == len(data), "incomplete net inventory")
    report = dict(inputs=inputs, board=proof, signal=si, excludedSignalCandidates=skipped, pdn=power,
                  tolerances=dict(maxSignalAbs=.02, signalRefinement=.01, spiceSignalAbs=1e-6, spicePdnRelative=1e-6),
                  excludedDecoupling=omitted, planes={name: p.info for name, p in planes.items()},
                  programs=code,
                  outputs={str(p.relative_to(out)): digest(p) for p in out.rglob("*") if p.is_file()},
                  ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  productAcceptance=None, assumptions=[
                      "Pinned KiCad ALTIUM_VALUE, Description and PART DESC agree. Population and effective values unknown.",
                      "SI rows are FEM distributed, FD pi with 0.25 and 0.125 mm step limits. Columns give input reflection and load voltage per 50 ohm incident wave.",
                      "Test port U9 first then alphabetic. Ideal AC rail at the resistor. Other receiver pads open. Via nodes ideal.",
                      "Same-board uniform sections, smooth copper at 20 C, assumed mask Dk 3.5 and Df 0.02. No 3D returns or coupling.",
                      "ngspice checks SI two-port at peak sampled input reflection with the same load transform.",
                      *pdn.ASSUMPTIONS,
                      "No package, IC input, regulator, switching current, budget or same-board measurement. Controller verifies protected copper."
                  ])
    report["summary"] = dict(parts=len(parts), terminals=sum(len(p["pads"]) for p in parts.values()), nets=len(data),
        verifiedNominals=Counter(k[0] for k, p in parts.items() if p["nominalSI"] is not None),
        exclusions=Counter(p["excluded"] for p in parts.values() if p["excluded"]), signals=len(si),
        signalExclusions=Counter(skipped.values()), maxSignalRefinement=max((m["refinement"] for m in si.values()), default=None),
        maxSignalAbs=max((m["maxAbs"] for m in si.values()), default=None),
        maxSignalSpiceAbs=max((m["ngspiceAbs"] for m in si.values()), default=None),
        powerNetworks=len(power), powerRails=sum(len(m["rails"]) for m in power.values()),
        directDecouplingCaps=sum(len(m["capacitors"]) for m in power.values()),
        additionalPassives=Counter(e[3] for m in power.values() for e in m["extraBranches"]),
        powerPorts=sum(len(m["ports"]) for m in power.values()),
        powerPortGroups=Counter(info["group"] for m in power.values() for info in m["portInfo"]),
        distinctPowerPortNodes={name: sum(m["models"][index]["uniqueNodePairs"] for m in power.values())
                                for index, name in enumerate(("20um", "ideal"))},
        pdnSpicePoints=sum(len(pdn.FREQ)*model["ngspiceChecks"] for m in power.values() for model in m["models"]),
        maxPdnSpiceRelative=max((m["ngspiceRelative"] for m in power.values()), default=None),
        numericalAgreement=bool(si and power and all(m["numericalAgreement"] for m in [*si.values(), *power.values()])))
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report["summary"]))
    return 0 if report["summary"]["numericalAgreement"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("saved", "reopened", "sections", "out"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--sections-sha256", required=True, help="Reviewed digest of this board's sweep report")
    args = parser.parse_args()
    raise SystemExit(simulate(args.saved, args.reopened, args.sections, args.sections_sha256, args.out))
