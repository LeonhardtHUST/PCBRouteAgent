"""Match the saved, exported and sampled copper before extracting line models."""

import cmath
import json
import math
from collections import Counter, defaultdict
from functools import lru_cache

from shapely import LineString, Point, STRtree, box, clip_by_rect
from shapely.affinity import affine_transform

if __package__:
    from . import lceda_rfsoc_readback as readback
    from .lceda_coupon_sim import require
    from .lceda_native_short_routes import pad as pad_geometry
    from .lceda_native_short_routes import polygon
    from .lceda_native_sim_geometry import MIL, ground
else:
    import lceda_rfsoc_readback as readback
    from lceda_coupon_sim import require
    from lceda_native_short_routes import pad as pad_geometry
    from lceda_native_short_routes import polygon
    from lceda_native_sim_geometry import MIL, ground


def documents(text):
    """Resolve appended revisions in document order, including tombstones."""
    pcb, docs = None, {}
    for row in text.splitlines():
        head, data = row.removesuffix("|").split("||", 1)
        header = json.loads(head)
        kind, key = header["type"], header.get("id")
        if kind == "DOCHEAD":
            doc = json.loads(data)
            current = doc["uuid"]
            require(current and current not in docs, "duplicate document")
            docs[current] = {}
            if doc["docType"] == "PCB":
                require(not pcb, "multiple PCB documents")
                pcb = current
        elif data:
            docs[current][kind, key] = json.loads(data)
        else:
            docs[current].pop((kind, key), None)
    require(pcb, "missing PCB document")
    return pcb, docs


def keyed(rows, tag):
    items = {}
    for (kind, key), body in rows.items():
        if kind == tag:
            name, i = json.loads(key)
            require(name == tag and i not in items, "ambiguous " + tag)
            items[i] = body
    return items


def stackup(saved, export):
    """Recover physical layer IDs from the alternating copper/dielectric stack."""
    mask = {5, 6}
    ids = sorted((i for i in saved if saved[i]["thickness"] and i not in mask), key=lambda i: saved[i]["zIndex"])
    require(set(saved) == set(export) and len(ids) >= 3 and ids[0] == 1 and ids[-1] == 2
            and len(ids) % 2 == 1 and all(15 <= i <= 46 for i in ids[2:-1:2])
            and all(i >= 361 for i in ids[1::2]), "invalid stack order")
    order = [saved[k]["zIndex"] for k in ids]
    require(order == sorted(set(order)), "ambiguous layer order")
    for i, a in saved.items():
        b = export[i]
        require(a["zIndex"] == b["zIndex"] and abs(a["thickness"] - b["thickness"]) <= .000500001
                and all((a.get(k) or 0) == (b.get(k) or 0) for k in ("permittivity", "lossTangent", "material")),
                "changed stack")
        require(not a["thickness"] or 0 < a["thickness"] < math.inf, "bad layer thickness")
    return ids


def index(state, name):
    rows = {x["PrimitiveId"]: x for x in state[name]}
    require(len(rows) == len(state[name]), "duplicate getter for " + name)
    return rows


def verify_pours(disk, export, state):
    fills = keyed(disk, "POURED")
    source = keyed(export, "POURED")
    getters, owners = index(state, "Poured"), index(state, "Pour")
    require(fills.keys() == source.keys() == getters.keys() == owners.keys() == {i for k, i in disk if k == "POUR"},
            "incomplete pours")
    for i, row in fills.items():
        owner, layer = disk["POUR", i], owners[i]["Layer"]
        require(owner["layerId"] == layer == getters[i]["Layer"] and owner["netName"] == owners[i]["Net"]
                and owner["locked"] == owners[i]["PrimitiveLock"] and getters[i]["PourPrimitiveId"] == i and row["pourFill"]
                and len(row["pourFill"]) == len({a["id"] for a in row["pourFill"]}), "different pour binding or missing fill")
        for a, b, c in zip(row["pourFill"], source[i]["pourFill"], getters[i]["PourFills"], strict=True):
            require(a["id"] == b["id"] == c["id"] and a["fill"] == b["fill"] == c["fill"]
                    and a["strokeWidth"] == b["strokeWidth"] == c["lineWidth"]
                    and b["path"] == c["path"]["complexPolygon"], "changed poured copper")
            for x, y in zip(a["path"], b["path"], strict=True):
                if x != y:
                    require(all(u == v or (isinstance(u, (float, int)) and isinstance(v, (float, int))
                                           and abs(u-v) <= 1e-10) for u, v in zip(x, y, strict=True)),
                            "different fill path")
    return fills


def pins(disk, export, docs, state):
    """Reconstruct footprint transforms. The source export omits footprint documents."""
    pads, components = index(state, "Pad"), index(state, "Component")
    attrs = {(r["parentId"], r["key"]): r["value"] for (k, _), r in disk.items() if k == "ATTR"}
    require(attrs == {(r["parentId"], r["key"]): r["value"] for (k, _), r in export.items() if k == "ATTR"},
            "changed attributes")
    require(components.keys() == {i for k, i in disk if k == "COMPONENT"}, "changed components")
    result = {}
    for (kind, key), row in disk.items():
        if kind != "PAD_NET":
            continue
        tag, cid, number, pin = json.loads(key)
        uid = cid + pin
        part, sample = disk["COMPONENT", cid], components[cid]
        fp = attrs[cid, "Footprint"]
        local, pad = docs[fp]["PAD", pin], pads[uid]
        require(tag == kind and uid not in result and sample["Footprint"]["uuid"] == fp
                and math.dist((part["x"], part["y"]), (sample["X"], sample["Y"])) < 1e-8
                and sample["Designator"] == attrs[cid, "Designator"] and sample["PrimitiveLock"] == part["locked"]
                and (part["layerId"], part["angle"] % 360) == (sample["Layer"], sample["Rotation"] % 360)
                and number == pad["PadNumber"] == local["num"] and pad["Net"] == row["padNet"], "changed pad binding")
        origin = complex(part["x"], part["y"])
        rotation = cmath.rect(1, math.radians(part["angle"]))
        sign = 1 if part["layerId"] == 1 else -1
        center = origin + rotation * complex(local["centerX"], sign * local["centerY"])
        shape, values = local["defaultPad"], pad["Pad"]
        require(abs(center - complex(pad["X"], pad["Y"])) <= .072
                and (part["angle"] + sign * local["padAngle"] - pad["Rotation"]) % 360 == 0
                and pad["Layer"] == (12 if local["layerId"] == 12 else part["layerId"])
                and shape["padType"] == values[0] and bool(pad["SpecialPad"]) == bool(local["specialPad"])
                and pad["Metallization"] == local["plated"], "changed pad position or shape")
        hole = local["hole"]
        # 4.1.128 shows a synthetic round Hole even on undrilled polygon SMDs.
        synthetic = values[0] == "POLYGON" and pad["Layer"] in (1, 2) and not hole and pad["Hole"] is not None
        if hole:
            match = (pad["Hole"] and hole["holeType"] == pad["Hole"][0] == "ROUND"
                     and abs(pad["Hole"][1] - hole["width"]) <= 1e-8 and hole["width"] == hole["height"])
        else:
            match = pad["Hole"] is None or (synthetic and pad["Hole"][0] == "ROUND" and pad["Hole"][1] > 0)
        require(match
                and pad["HoleOffsetX"] == pad["HoleOffsetY"] == local["padOffsetX"] == local["padOffsetY"] == 0,
                "changed pad drill or unsupported offset")
        if values[0] == "POLYGON":
            a, b = rotation.real, rotation.imag
            land = affine_transform(polygon(shape["path"]), [a, -sign*b, b, sign*a, origin.real, origin.imag])
            require(land.hausdorff_distance(polygon(values[1])) < .0001, "changed polygon pad")
        else:
            require(abs(shape["width"] - values[1]) <= .050001 and abs(shape["height"] - values[2]) <= .050001
                    and (values[0] != "RECT" or values[3] == shape["radius"]),
                    "changed pad dimensions")
        result[uid] = dict(pad, pin=attrs[cid, "Designator"] + "." + number, diskHole=hole)
    require(pads.keys() == result.keys() | {i for k, i in disk if k == "PAD"}
            and all(not p["Net"] for i, p in pads.items() if i not in result), "unbound getter pad")
    return result


def extract(saved, reopened):
    pcb, docs = documents(saved)
    other, live = documents(reopened["source"])
    require(pcb == other, "disk and reopened PCB differ")
    disk, export = docs[pcb], live[pcb]
    state = reopened["state"]
    require(not any(state[k] for k in ("Arc", "Fill", "Region"))
            and all(not p["Net"] for p in state["Polyline"])
            and not any(k in {"ARC", "FILL", "REGION"} for k, i in disk.keys() | export.keys()), "unsupported copper")
    nets = set(keyed(disk, "NET")) - {""}
    require(nets and len(nets) == len(set(map(str.upper, nets))) and set(map(str.upper, nets)) == set(keyed(export, "NET")) - {""}, "different net inventory")
    stack = keyed(disk, "LAYER_PHYS")
    order = stackup(stack, keyed(export, "LAYER_PHYS"))
    copper = order[::2]
    active = [p["id"] for p in reopened["layers"] if p["type"] in ("SIGNAL", "PLANE") and p["layerStatus"]]
    require(sorted(active) == sorted(copper), "active layers differ from stack")
    proof = readback.readback(disk, export, state)
    proof.update(readback.short_lines(disk, state))
    proof.update(pcb=pcb, ratlines=reopened["rats"]["total"], drcCategories=Counter(
        leaf["errorObjType"] for group in reopened["drc"] for category in group["list"] for leaf in category["list"]))
    require(not reopened["rats"]["hasMore"] and proof["ratlines"] == len(reopened["rats"]["items"]), "incomplete ratlines")
    pours = verify_pours(disk, export, state)
    pads = pins(disk, export, docs, state)
    proof["undrilledSmdGetterHoles"] = {uid: p["Hole"] for uid, p in pads.items() if p["Hole"] and not p["diskHole"]}
    vias = index(state, "Via")
    require({i for k, i in disk if k == "LINE"} - proof["lines"].keys() == {i for k, i in export if k == "LINE"}, "different trace IDs")
    data = {net: dict(lines=[], pads=[], vias=[], pours=[]) for net in sorted(nets)}
    open_nets = Counter(r["net"].upper() for r in reopened["rats"]["items"])
    require(open_nets.keys() <= set(map(str.upper, nets)), "undeclared ratline net")
    for name, net in data.items():
        net["ratlines"] = open_nets[name.upper()]
    for pad in pads.values():
        if pad["Net"]:
            data[pad["Net"]]["pads"].append(pad)
    for (kind, key), a in disk.items():
        if kind not in ("LINE", "VIA", "POUR", "COMPONENT"):
            continue
        b = a if kind == "LINE" and key in proof["lines"] else export[kind, key]
        xy = dict(LINE=("width", "startX", "startY", "endX", "endY"), VIA=("centerX", "centerY"),
                  COMPONENT=("x", "y"), POUR=())[kind]
        require(all(abs(a[k] - b[k]) <= .000050001 for k in xy) and a["locked"] == b["locked"],
                "changed " + kind + " geometry")
        if kind == "COMPONENT":
            continue
        net = a["netName"]
        require(net in nets and net == b["netName"], "undeclared or changed net")
        if kind == "VIA":
            v = vias[key]
            # Observed 4.1.128 getter rounding is up to +0.1 mil.
            require(a["viaType"] == b["viaType"] == "NORMAL" and v["ViaType"] == 0
                    and -.000001 <= v["HoleDiameter"] - a["holeDiameter"] <= .100001
                    and v["PrimitiveLock"] == a["locked"] and 0 < a["holeDiameter"] < a["viaDiameter"], "unsupported via")
            data[net]["vias"].append(dict(v, unused=a["unusedInnerLayers"], diskDrillMil=a["holeDiameter"]))
            continue
        layer = a["layerId"]
        require(layer == b["layerId"] and layer in copper, "changed or unknown layer")
        if kind == "POUR":
            data[net]["pours"].append((key, layer))
            continue
        points = ((a["startX"], a["startY"]), (a["endX"], a["endY"]))
        require(points[0] != points[1] and a["width"] > 0, "degenerate line")
        data[net]["lines"].append(dict(id=key, layer=layer, enclosed=key in proof["lines"], widthMil=a["width"], xyMil=points,
                                      lengthMm=math.dist(*points)*MIL))
    for net in data.values():
        bind_nodes(net["lines"], export)
    return data, stack, order, pours, proof


def bind_nodes(lines, export):
    """Keep disk lengths and IDs. Only simplify the electrical graph after readback."""
    copper = {}
    ends = defaultdict(list)
    for line in lines:
        key = line["layer"], line["widthMil"], tuple(sorted(line["xyMil"]))
        if key in copper:
            line["coincidentWith"] = copper[key]
            continue
        copper[key] = line["id"]
        if not line["enclosed"]:
            observed = export["LINE", line["id"]]
            for i, side in enumerate(("start", "end")):
                point = observed[side+"X"], observed[side+"Y"]
                ends[line["layer"], point].append((line, i))
    for (_, point), members in ends.items():
        if len(members) != 2:
            continue
        (a, i), (b, j) = members
        x, y = a["xyMil"][i], b["xyMil"][j]
        if a is b or x == y or point not in (x, y):
            continue
        # A new editor endpoint can meet an older high-precision one. The ends
        # must coincide in the export and each centre must lie inside both caps.
        if max(abs(u-v) for u, v in zip(x, y)) <= .000050001 and math.dist(x, y) < min(a["widthMil"], b["widthMil"])/2:
            line, index = (b, j) if x == point else (a, i)
            line.setdefault("nodesMil", list(line["xyMil"]))[index] = point


def references(data, order, pours, reference="GND"):
    """Adjacent ground fill only. Tile clips keep the 38k-hole board tractable."""
    copper = order[::2]
    layers = defaultdict(dict)
    for key, layer in data.get(reference, {}).get("pours", []):
        layers[layer][key] = pours[key]
    planes = {}
    for layer, rows in layers.items():
        # ground() reconstructs every closed ring, cutout and thermal stroke.
        planes[layer] = ground(dict(POUR={k: dict(netName="GND", layerId=15) for k in rows}, POURED=rows))

    @lru_cache(maxsize=256)
    def tile(layer, i, j, a, b):
        bounds = (i*500-30, j*500-30, a*500+530, b*500+530)
        region = clip_by_rect(planes[layer], *bounds)
        return region if region.is_valid else planes[layer].intersection(box(*bounds))

    grouped = defaultdict(list)
    for net in data.values():
        for line in net["lines"]:
            i = copper.index(line["layer"])
            adjacent = copper[max(0, i-1):i] + copper[i+1:i+2]
            axis = LineString(line["xyMil"])
            radius = line["widthMil"]/2
            x, y, u, v = axis.bounds
            line["adjacent"] = {}
            for layer in adjacent:
                if layer not in planes:
                    line["adjacent"][layer] = None
                    continue
                pad = max(0, radius-29)
                key = (layer, (x-pad)//500, (y-pad)//500, (u+pad)//500, (v+pad)//500, radius)
                grouped[key].append((axis, line))
    for key in sorted(grouped):
        region = tile(*key[:-1]).buffer(-key[-1])
        for axis, line in grouped[key]:
            gap = axis.difference(region)
            line["adjacent"][key[0]] = dict(gapMm=gap.length*MIL,
                longestGapMm=max((s.length*MIL for s in getattr(gap, "geoms", [gap])), default=0))
    return {k: p.area*MIL**2 for k, p in planes.items()}


def graph(net):
    """Join exact track endpoints and via centres. Pin centres are rounded by the editor."""
    links = defaultdict(list)
    pins, vias = {}, {}
    lines = [line for line in net["lines"] if "coincidentWith" not in line]
    degree = Counter((line["layer"], *xy) for line in lines for xy in line.get("nodesMil", line["xyMil"]))
    for via in net["vias"]:
        for line in lines:
            layer = line["layer"]
            if layer in via["unused"]:
                continue
            for point in line.get("nodesMil", line["xyMil"]):
                radius = via["Diameter"]/2 if degree[layer, *point] == 1 else .01
                if math.dist(point, (via["X"], via["Y"])) < radius:
                    require((layer, *point) not in vias or vias[layer, *point] == via["PrimitiveId"], "ambiguous via contact")
                    vias[layer, *point] = via["PrimitiveId"]
    for line in lines:
        start, end = [(line["layer"], *xy) for xy in line.get("nodesMil", line["xyMil"])]
        a, b = vias.get(start, start), vias.get(end, end)
        links[a].append((b, line))
        links[b].append((a, line))
    locations = list(degree) + [(12, v["X"], v["Y"]) for v in net["vias"] if v["PrimitiveId"] in links]
    use = {**vias, **{(12, v["X"], v["Y"]): v["PrimitiveId"] for v in net["vias"]}}
    tree = STRtree([Point(x, y) for _, x, y in locations])
    for pad in net["pads"]:
        if pad["SpecialPad"]:
            continue
        # An inset polygon or inscribed disk suffices to establish endpoint contact.
        # A rectangular pad can also be contacted off-centre along its long axis.
        shape, radius, tolerance = pad_geometry(pad)
        if pad["Pad"][0] == "RECT" and pad["Pad"][3]:
            shape = Point(pad["X"], pad["Y"])
            radius = min(pad["Pad"][1:3])/2
        region = shape.buffer(radius-tolerance)
        matches = {use.get(locations[i], locations[i]) for i in tree.query(region, predicate="contains")
                   if pad["Layer"] == 12 or locations[i][0] in (12, pad["Layer"])}
        ends = {node for node in matches if len(links[node]) == 1}
        if len(ends) == 1:
            matches = ends
        if len(matches) == 1:
            pins[pad["pin"]] = matches.pop()
    return links, pins


def route(links, start, end):
    """Find the unique path on a tree. Return the off-path edges as open branches."""
    seen, pending, edges = {start: None}, [start], []
    while pending:
        a = pending.pop()
        for b, line in links[a]:
            if b in seen:
                if seen[a] is None or seen[a][1] != line:
                    return None
                continue
            seen[b] = a, line
            pending.append(b)
            edges.append((a, b, line))
    if start == end or end not in seen or len(seen) != len(links):
        return None
    path = []
    while end != start:
        previous, line = seen[end]
        path.append((previous, end, line))
        end = previous
    used = {line["id"] for _, _, line in path}
    return list(reversed(path)), [edge for edge in reversed(edges) if edge[2]["id"] not in used]


def branches(net, links, pins):
    """Single-layer supply legs, from an actual pin up to a via or another pad."""
    via_ids = {v["PrimitiveId"] for v in net["vias"]}
    excluded = {layer for _, layer in net["pours"]}
    terminals = {node: pin for pin, node in pins.items()}
    done = set()
    for a, pin in terminals.items():
        if len(links[a]) != 1 or a in via_ids:
            continue
        node, parent, path = a, None, []
        while True:
            next_edges = [(b, line) for b, line in links[node] if b != parent]
            if len(next_edges) != 1:
                break
            b, line = next_edges[0]
            if line["layer"] in excluded or line["enclosed"] or line["id"] in done:
                break
            path.append((node, b, line))
            done.add(line["id"])
            if b in via_ids or b in terminals:
                yield (pin, terminals.get(b, b)), path
                break
            parent, node = node, b
