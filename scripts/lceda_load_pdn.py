"""Low-frequency RC networks from verified RFSoC rail and return pad contacts."""

import math
import re
import subprocess
from collections import defaultdict

import numpy as np
import shapely as sh
from scipy.cluster.hierarchy import DisjointSet
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu

from .lceda_board_sweep_geometry import MIL, ground, pad_geometry
from .lceda_coupon_sim import require

FREQ = np.geomspace(1e3, 1e5, 21)
RHO = 1.724e-8
ASSUMPTIONS = [
    "Rows are physical pad pairs, not independent loads. One ampere AC test from 1 to 100 kHz to the nearest same-device pad on the GND net.",
    "Supply pairs require an input supply function and an explicit ground function. Sense labels describe the positive pad only.",
    "The negative pad can be a grounded signal. Proximity does not identify a matched sense channel. Unconfirmed pairs stay unknown.",
    "Each distinct node pair is solved once per model. Different roles can share a pair. Neither population nor operating current is known.",
    "RC model only. Nominal bypass caps, rail shunts and two-resistor loads with equipotential midpoints and open IC pins.",
    "No ESR, ESL, DC bias, tolerance, skin effect or plane spreading. Regulator outputs are open.",
    "One equipotential actual island per rail and L2 GND. Exterior trace centre lines and ideal pad contacts.",
    "Hole wall unknown. Conditional trial uses 20 um wall inward from the disk drill and layer centre distances. Compare ideal barrels.",
    "ngspice checks all frequencies at the largest sampled impedance in each populated group. Equal node pairs share one check."
]


def pin_role(pad, device):
    """Match KiCad signal names, stripping only copies of this physical pin's suffix."""
    label = pad.get("pinFunction")
    if not isinstance(label, str) or not label:
        return "unknown"
    suffix = "_" + pad["pin"].split(".")[-1]
    name = label.removesuffix(suffix).removesuffix(suffix).upper()
    # LTC2991 data sheet p. 8 and LTC2977 block diagram p. 15. A V1 label
    # on a different device is insufficient evidence of a monitor input.
    if (re.fullmatch(r"VSENSE[PM]\d+|VIN_SNS|VOSNS", name)
            or (device == "LTC2991CMS" and re.fullmatch(r"V[1-8]", name))):
        return "sense"
    if re.fullmatch(r"VSSQ?\d*|[APS]?GND\d*|GND(?:ADC|_PSADC|[A-D])|(?:ADC|DAC)(?:_SUB)?_GND", name):
        return "ground"
    if re.fullmatch(r"VO|VOUT\d+(?:_\d+)?|REFOUT|(?:DVDD|AVDD18)_OUT", name):
        return "output"
    # Only observed supply names. In particular VDDO_SEL, VOUT_EN and
    # ADC_VIN are not classified from a generic voltage prefix.
    if name in {
        "VCC", "VCCA", "VCCB", "VCC1B", "VCC2B", "VCCADC", "VCCAUX", "VCCAUX_IO", "VCCBRAM",
        "VCCINT", "VCCINT_AMS", "VCCINT_IO", "VCCSDFEC", "VCC_PSADC", "VCC_PSAUX", "VCC_PSBATT",
        "VCC_PSDDR_PLL", "VCC_PSINTFP", "VCC_PSINTFP_DDR", "VCC_PSINTLP", "MGTAVCC_L", "MGTAVTT_L",
        "MGTVCCAUX_L", "PS_MGTRAVCC", "PS_MGTRAVTT", "ADC_AVCC", "ADC_AVCCAUX", "DAC_AVCC",
        "DAC_AVCCAUX", "DAC_AVTT", "VDD", "VDDA", "VDDS", "VIN", "VLDOIN", "VPWR", "REG_IN",
    } or re.fullmatch(r"VCCO_(?:PSIO[0-3]_|PSDDR_)?\d+|VDD(?:Q|O_?)?\d+|VPP[12]|(?:AVDD18|DVDD)_\d+|S?VIN\d+(?:_\d+)?", name):
        return "supply"
    return "unknown"


def port_info(positive, negative, device):
    roles = [pin_role(p, device) for p in (positive, negative)]
    group = "supply" if roles == ["supply", "ground"] else "sense" if roles[0] == "sense" else "unknown"
    return dict(group=group, pinRoles=roles, pins=[positive["pin"], negative["pin"]],
                pinFunctions=[positive.get("pinFunction"), negative.get("pinFunction")])


def main_island(net, pours, reference):
    # ground() accepts L2 records. Remap each already matched same-net fill to
    # that layer for polygon reconstruction only. Never union different layers.
    layers = defaultdict(dict)
    for key, layer in net["pours"]:
        if not reference or layer == 15:
            layers[layer][key] = pours[key]
    require(layers, "missing physical reference fill")
    islands = []
    for layer, rows in layers.items():
        area = ground(dict(POUR={k: dict(netName="GND", layerId=15) for k in rows}, POURED=rows))
        islands.extend((layer, p) for p in sh.get_parts(area))
    layer, region = max(islands, key=lambda item: item[1].area)
    sh.prepare(region)
    return layer, region, dict(layer=layer, areaMm2=region.area*MIL**2, pours=list(layers[layer]))


def reachable(links, start, stop=None):
    seen, todo = set(start), list(start)
    while todo:
        node = todo.pop()
        if node == stop:
            continue
        for endpoint in links[node]:
            if endpoint not in seen:
                todo.append(endpoint)
                seen.add(endpoint)
    return seen


class Plane:
    """Keep vias and both outer surface fanouts. Merge only proven ideal contacts."""

    def __init__(self, net, stack, order, pours, reference):
        layer, region, self.info = main_island(net, pours, reference)
        thickness = np.array([stack[i]["thickness"] for i in order])
        z = dict(zip(order, (np.cumsum(thickness)-thickness/2)*MIL))
        root = "plane"
        joints = DisjointSet([root])
        edges = []
        endpoints = {1: {}, 2: {}}
        for line in net["lines"]:
            side = line["layer"]
            if side not in endpoints or "coincidentWith" in line:
                continue
            a, b = [(side, *xy) for xy in line.get("nodesMil", line["xyMil"])]
            for key in (a, b):
                joints.add(key)
                endpoints[side][key] = sh.Point(key[1:])
            resistance = RHO*1e3*line["lengthMm"]/(line["widthMil"]*stack[side]["thickness"]*MIL**2)
            edges.append((a, b, resistance, "line", line["id"]))
        vias = []
        # Circular PTHs also carry return current, e.g. the paired holes
        # inside the TPS51200 thermal pad. The importer verifies the stack.
        holes = [dict(p, Diameter=p["Pad"][1], diskDrillMil=p["diskHole"]["width"])
                 for p in net["pads"] if p["Layer"] == 12 and p["diskHole"] and p["Metallization"]
                 and not p["SpecialPad"] and p["Pad"][0] == "ELLIPSE" and p["Pad"][1] == p["Pad"][2]]
        for via in net["vias"] + holes:
            uid = via["PrimitiveId"]
            center = sh.Point(via["X"], via["Y"])
            bore = via["diskDrillMil"]
            ring = center.buffer(via["Diameter"]/2-.1).difference(center.buffer(bore/2+.1))
            touches = layer not in via["unused"] and not ring.is_empty and region.relate_pattern(ring, "2********")
            # Match lceda_return: disk drill is the cylinder OD before plating.
            wall_mm = .020
            require(bore*MIL > 2*wall_mm, "drill too small for assumed plating")
            ohm_mm = RHO*1e3/(math.pi*wall_mm*(bore*MIL-wall_mm))
            for side in endpoints:
                key = side, uid
                joints.add(key)
                endpoints[side][key] = center
                if touches:
                    if side == layer:
                        joints.merge(key, root)
                    else:
                        edges.append((key, root, ohm_mm*abs(z[side]-z[layer]), "via", uid))
            if not touches:
                edges.append(((1, uid), (2, uid), ohm_mm*abs(z[1]-z[2]), "via", uid))
            vias.append((uid, center.buffer(via["Diameter"]/2-.1)))
        for side, locations in endpoints.items():
            nodes = list(locations)
            tree = sh.STRtree(list(locations.values()))
            for uid, shape in vias:
                for i in tree.query(shape, predicate="contains"):
                    joints.merge((side, uid), nodes[i])
            for pad in net["pads"]:
                if pad["Layer"] != side or pad["SpecialPad"] or pad["diskHole"]:
                    continue
                uid = pad["PrimitiveId"]
                shape, radius, tol = pad_geometry(pad)
                if pad["Pad"][0] == "RECT" and pad["Pad"][3]:
                    shape = sh.Point(pad["X"], pad["Y"])
                    radius = min(pad["Pad"][1:3])/2
                land = shape.buffer(radius-tol)
                joints.add(uid)
                if side == layer and region.intersects(land):
                    joints.merge(uid, root)
                for i in tree.query(land, predicate="contains"):
                    joints.merge(uid, nodes[i])
        self.root = joints[root]
        self.links = defaultdict(set)
        self.edges = []
        for a, b, r, kind, uid in edges:
            a, b = joints[a], joints[b]
            if a != b:
                self.links[a].add(b)
                self.links[b].add(a)
                self.edges.append((a, b, r, kind, uid))
        live = reachable(self.links, [self.root])
        self.contacts = {uid: joints[uid] for pad in net["pads"] if (uid := pad["PrimitiveId"]) in joints and joints[uid] in live}
        self.info.update(contactPads=sorted(self.contacts), pads=len(net["pads"]))

    def subset(self, pins, offset, ideal):
        required = {self.contacts[p] for p in pins}
        active = reachable(self.links, required, self.root)
        # Open ends carry no current in this resistance-only subnetwork.
        keep = required | {self.root}
        pending = list(active - keep)
        while pending:
            key = pending.pop()
            neighbors = self.links[key] & active
            if key in active and len(neighbors) == 1:
                active.remove(key)
                pending.extend(neighbors - keep)
        edges = [e for e in self.edges if e[0] in active and e[1] in active]
        joints = DisjointSet(active)
        if ideal:
            for a, b, _, kind, _ in edges:
                if kind == "via":
                    joints.merge(a, b)
        ids = {joints[self.root]: offset}

        def node(key):
            return ids.setdefault(joints[key], offset+len(ids))

        result = [(node(a), node(b), r, kind, uid) for a, b, r, kind, uid in edges if joints[a] != joints[b]]
        return result, {p: node(self.contacts[p]) for p in pins}, offset+len(ids)


def frequency_grid(values):
    grid = np.asarray(values)
    require(grid.dtype.kind in "iuf" and grid.ndim == 1 and len(grid) and np.isfinite(grid).all()
            and grid[0] > 0 and (grid[1:] > grid[:-1]).all(), "invalid frequency grid")
    return grid


def impedance(edges, ports, size, *, frequencies=FREQ):
    """One independent differential unit current per RHS. GND plane is node 0."""
    pin, ret = np.asarray(ports).T
    excitation = np.zeros((size, len(ports)), dtype=complex)
    excitation[pin, np.arange(len(ports))] = 1
    excitation[ret, np.arange(len(ports))] = -1
    rhs = excitation[1:]
    a, b = np.asarray([(u, v) for u, v, *_ in edges]).T
    g = np.asarray([0 if kind == "C" else 1/value for _, _, value, kind, _ in edges])
    c = np.asarray([value if kind == "C" else 0 for _, _, value, kind, _ in edges])
    result = []
    for f in frequency_grid(frequencies):
        y = g + 2j*np.pi*f*c
        k = coo_matrix((np.r_[y, y, -y, -y], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=(size, size))
        voltages = splu(k.tocsc()[1:, 1:]).solve(rhs)
        result.append(np.sum(rhs*voltages, axis=0))
    z = np.array(result).T
    require(np.isfinite(z).all() and (z.real > -1e-8).all() and (z.imag < 0).all(), "invalid passive RC response")
    return z


def spice(edges, pair, out):
    """Use a voltage source and its branch current to avoid a floating DC solution."""
    lines = ["* Passive RFSoC rail load", f"Vtest {pair[0]} {pair[1]} DC 0 AC 1"]
    for i, (u, v, value, kind, uid) in enumerate(edges):
        name = "C" if kind == "C" else "R"
        lines.append(f"{name}{i} {u} {v} {value}")
    lines.extend([".control", "set numdgt=16", "set wr_singlescale", "ac dec 10 1k 100k",
                  "wrdata result.dat i(vtest)", "quit", ".endc", ".end"])
    out.mkdir()
    (out/"network.cir").write_text("\n".join(lines) + "\n")
    with (out/"ngspice.log").open("w") as log:
        subprocess.run(["ngspice", "-n", "-b", "network.cir"], stdout=log, stderr=subprocess.STDOUT,
                       check=True, cwd=out, timeout=60)
    rows = np.loadtxt(out/"result.dat")
    require(rows.shape == (len(FREQ), 3) and np.isfinite(rows).all() and
            np.allclose(rows[:, 0], FREQ, rtol=1e-12, atol=0), "invalid ngspice frequencies or current")
    current = rows[:, 1]+1j*rows[:, 2]
    require((abs(current) > 0).all(), "open ngspice port")
    return -1/current


def check_ports(edges, pairs, size, info, name, curves, out):
    """Keep physical row indices stable when a trial merges electrical contacts."""
    unique = list(dict.fromkeys(pairs))
    lookup = {pair: i for i, pair in enumerate(unique)}
    z = curves[name] = impedance(edges, unique, size)[[lookup[pair] for pair in pairs]]
    checks = {}

    def peak(indices, directory):
        row, i = np.unravel_index(abs(z[indices]).argmax(), (len(indices), len(FREQ)))
        p = indices[row]
        pair = pairs[p]
        if pair not in checks:
            measured = spice(edges, pair, out/directory)
            error = float(np.max(abs(measured/z[p]-1)))
            require(math.isfinite(error), "nonfinite ngspice comparison")
            checks[pair] = directory, error
        folder, error = checks[pair]
        return dict(ngspicePort=p, peakHz=FREQ[i], peakOhm=abs(z[p, i]), ngspiceDirectory=folder, ngspiceRelative=error)

    overall = peak(list(range(len(pairs))), name)
    groups = {}
    for role in ("supply", "sense", "unknown"):
        rows = [i for i, port in enumerate(info) if port["group"] == role]
        group = dict(physicalPairs=len(rows), uniqueNodePairs=len({pairs[i] for i in rows}))
        if rows:
            group.update(peak(rows, name+"_"+role))
        groups[role] = group
    return dict(curve=name, **overall, edges=edges, portNodes=pairs, nodes=size, groups=groups,
                uniqueNodePairs=len(unique), ngspiceChecks=len(checks), maxNgspiceRelative=max(err for _, err in checks.values()))


def simulate_network(planes, gnd, caps, ports, key, curves, out, extra, info=None):
    """The connected rails share their return. A leading @ names a divider tap."""
    models = []
    if info is None:
        info = [dict(group="unknown") for _ in ports]
    require(len(info) == len(ports) == len(set(ports)) and ports
            and all(row["group"] in ("supply", "sense", "unknown") for row in info), "invalid physical ports")
    parts = [(a, b, c, "C", ref) for ref, (a, b, c) in caps.items()] + extra
    pins = {uid for pair in ports for uid in pair} | {uid for p in parts for uid in p[:2]}
    for ideal in (False, True):
        nodes, edges, size = {}, [], 0
        for plane in [gnd, *planes.values()]:
            copper, mapping, size = plane.subset(sorted(pins & plane.contacts.keys()), size, ideal)
            nodes.update(mapping)
            edges.extend(copper)
        for tap in sorted(pins - nodes.keys()):
            require(tap.startswith("@"), "unconfirmed plane terminal")
            nodes[tap] = size
            size += 1
        edges.extend((nodes[a], nodes[b], value, kind, ref) for a, b, value, kind, ref in parts)
        pairs = [(nodes[p], nodes[n]) for p, n in ports]
        name = key+("_ideal" if ideal else "_20um")
        models.append(check_ports(edges, pairs, size, info, name, curves, out))
    delta = max(m["maxNgspiceRelative"] for m in models)
    return dict(models=models, ngspiceRelative=delta, numericalAgreement=delta <= 1e-6, ports=ports,
                portInfo=info, physicalPairs=len(ports),
                rails=list(planes), capacitors=caps, extraBranches=extra, nominalF=sum(c[2] for c in caps.values()),
                maxBarrelDeltaOhm=float(np.max(abs(curves[key+"_20um"]-curves[key+"_ideal"]))))


def passive_links(data, planes, parts):
    """Keep complete rail-to-rail resistors and unambiguous R-R or R-(R||C) loads."""
    connected = DisjointSet(sorted(set(planes)-{"GND"}))
    extra = defaultdict(list)
    taps = defaultdict(list)
    for ref, part in parts.items():
        value = part["nominalSI"]
        if not value or ref[0] not in "RC" or len(part["pads"]) != 2:
            continue
        a, b = part["pads"]
        if a["net"] not in planes:
            a, b = b, a
        left, right = a["net"], b["net"]
        if left not in planes or a["id"] not in planes[left].contacts or left == right:
            continue
        if right in planes:
            if ref[0] == "R" and "GND" not in (left, right) and b["id"] in planes[right].contacts:
                connected.merge(left, right)
                extra[left].append((a["id"], b["id"], value, "R", ref))
        elif right:
            taps[right].append((left, (a["id"], "@"+right, value, ref[0], ref)))
    for net, taps_on_net in taps.items():
        # Every non-IC terminal must have a verified component and rail contact.
        other = {p["pin"].split(".")[0] for p in data[net]["pads"] if not p["pin"].startswith("U")}
        if data[net]["pours"] or other != {edge[4] for _, edge in taps_on_net}:
            continue
        high = [name for name, edge in taps_on_net if name != "GND"]
        low = [edge[3] for name, edge in taps_on_net if name == "GND"]
        if len(high) == 1 and sorted(low) in (["R"], ["C", "R"]) and all(
                edge[3] == "R" for name, edge in taps_on_net if name != "GND"):
            extra[high[0]].extend(edge for _, edge in taps_on_net)
    return sorted(sorted(names) for names in connected.subsets()), extra


def solve(data, planes, parts, curves, out):
    gnd = planes["GND"]
    returns = defaultdict(list)
    for p in data["GND"]["pads"]:
        if p["PrimitiveId"] in gnd.contacts:
            returns[p["pin"].split(".")[0]].append(p)
    groups, skipped = defaultdict(dict), {}
    for ref, part in parts.items():
        if not ref.startswith("C"):
            continue
        terminals = {p["net"]: p["id"] for p in part["pads"]}
        if len(part["pads"]) != 2 or len(terminals) != 2 or "GND" not in terminals:
            skipped[ref] = "not a two-terminal capacitor to GND"
            continue
        negative = terminals.pop("GND")
        (name, positive), = terminals.items()
        if part["excluded"]:
            skipped[ref] = part["excluded"]
        elif name not in planes:
            skipped[ref] = "no candidate supply plane"
        elif positive not in planes[name].contacts or negative not in gnd.contacts:
            skipped[ref] = "unverified supply or return contact"
        else:
            groups[name][ref] = positive, negative, part["nominalSI"]
    networks, extra = passive_links(data, planes, parts)
    pairs = defaultdict(list)
    info = {}
    for name in planes.keys() - {"GND"}:
        for p in data[name]["pads"]:
            ref = p["pin"].split(".")[0]
            if ref.startswith("U") and returns[ref] and p["PrimitiveId"] in planes[name].contacts:
                def distance(q):
                    return math.hypot(p["X"]-q["X"], p["Y"]-q["Y"]), q["PrimitiveId"]

                nearest = min(returns[ref], key=distance)
                pair = p["PrimitiveId"], nearest["PrimitiveId"]
                pairs[name].append(pair)
                info[pair] = port_info(p, nearest, parts[ref]["properties"].get("Value"))
    results = {}
    for rails in networks:
        caps = {k: v for name in rails for k, v in groups[name].items()}
        if not caps:
            continue
        ports = sorted(p for name in rails for p in pairs[name])
        if not ports:
            skipped.update({ref: "no confirmed IC pad pair" for ref in caps})
            continue
        branches = [e for name in rails for e in extra[name]]
        for *_, kind, ref in branches:
            if kind == "C":
                skipped.pop(ref)
        selected = {name: planes[name] for name in rails}
        results[" + ".join(rails)] = simulate_network(selected, gnd, caps, ports, f"power{len(results)}", curves, out,
                                                     branches, [info[pair] for pair in ports])
    return results, skipped
