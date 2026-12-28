"""Native EPCB2 geometry for saved copies and independent editor exports.

Maintained in PCBWorld-LCEDA. Synchronize the standalone PCBRouteAgent copy
from the Agent root with
cp "$PCBWORLD_ROOT/pcb_world/lceda/native_geometry.py" scripts/lceda_shared_geometry.py

Keep LCEDA's Y-up mil coordinates and record IDs throughout. This inspection
API does not authorize edits or quantize paths for KiCad serialization.
"""

import cmath
import json
import math

API_VERSION = 1
MIL = 0.0254


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs), "duplicate JSON field")
    return fields


def _number(value):
    _require(type(value) in (int, float) and math.isfinite(value), "expected finite number")
    return value


_JSON = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_number,
                         parse_float=lambda value: _number(float(value)))


def documents(text, *, pcb_only=False):
    """Resolve records independently within each document, including deletions.

    Native revisions use increasing ticket priority. Ticketless exports use
    append order. An explicit empty object is still an active record.
    """
    pcb, docs, current = None, {}, None
    skip = False
    for row in text.removeprefix("\ufeff").splitlines():
        head, payload = row.removesuffix("|").split("||", 1)
        header = _JSON.decode(head)
        kind = header.get("type")
        _require(isinstance(kind, str) and kind and kind != "DELETE_DOC", "invalid record type")
        if kind == "DOCHEAD":
            doc = _JSON.decode(payload)
            skip = pcb_only and doc["docType"] != "PCB"
            if skip:
                continue
            if doc["docType"] == "PCB":
                _require(pcb is None, "multiple PCBs")
                pcb = doc["uuid"]
            current = doc["uuid"]
            _require(isinstance(current, str) and current and current not in docs, "duplicate document")
            docs[current] = {}
            versions, history = {}, {}
            continue
        if skip:
            continue
        _require(current is not None, "record before DOCHEAD")
        key = header.get("id")
        _require(isinstance(key, str) and key, "invalid record identity")
        body = _JSON.decode(payload) if payload else None
        _require(not payload or isinstance(body, dict), "invalid record body")
        identity = kind, key
        ticket = header.get("ticket")
        if "ticket" in header:
            _require(type(ticket) is int and ticket >= 0, "invalid record ticket")
        previous = versions.get(identity, ticket)
        _require((ticket is None) == (previous is None), "mixed record history")
        if ticket is not None:
            version = identity, ticket
            _require(history.setdefault(version, body) == body, "conflicting record ticket")
            if ticket < previous:
                continue
        versions[identity] = ticket
        if payload:
            docs[current][identity] = body
        else:
            docs[current].pop(identity, None)
    _require(pcb, "missing PCB document")
    for (kind, _), record in docs[pcb].items():
        if kind == "CANVAS":
            _require(record.get("unit") == "mil", "unknown canvas units")
    return pcb, docs


def keyed(rows, tag):
    """Decode composite source keys without merging aliases of the same ID."""
    items = {}
    for (kind, key), body in rows.items():
        if kind == tag:
            pair = _JSON.decode(key)
            _require(isinstance(pair, list) and len(pair) == 2 and pair[0] == tag, "wrong keyed record")
            i = pair[1]
            _require(type(i) in (int, str) and i not in items, "ambiguous " + tag)
            items[i] = body
    return items


def stackup(saved, export):
    """Return alternating copper and dielectric IDs in physical order."""
    _require(saved.keys() == export.keys(), "different physical layers")
    for layer, a in saved.items():
        b = export[layer]
        for row in (a, b):
            _require(type(layer) is int and type(row.get("zIndex")) is int
                     and row.get("layerId", layer) == layer, "invalid physical layer")
            _require(_number(row.get("thickness")) >= 0, "bad layer thickness")
        _require(a["zIndex"] == b["zIndex"] and bool(a["thickness"]) == bool(b["thickness"])
                 and abs(a["thickness"] - b["thickness"]) <= .000500001
                 and all((a.get(k) or 0) == (b.get(k) or 0) for k in ("permittivity", "lossTangent", "material")),
                 "changed stack")
    ids = sorted((i for i in saved if saved[i]["thickness"] and i not in (5, 6)),
                 key=lambda i: saved[i]["zIndex"])
    _require(len(ids) >= 3 and ids[0] == 1 and ids[-1] == 2 and len(ids) % 2 == 1
             and all(15 <= i <= 46 for i in ids[2:-1:2]) and all(361 <= i <= 391 for i in ids[1::2]),
             "invalid stack order")
    _require(len({saved[i]["zIndex"] for i in ids}) == len(ids), "ambiguous layer order")
    return ids


def index(state, name):
    rows = {x["PrimitiveId"]: x for x in state[name]}
    _require(len(rows) == len(state[name]), "duplicate getter for " + name)
    return rows


def verify_pours(disk, export, state):
    """Bind every saved POURED path to its owner, export and getter."""
    fills = keyed(disk, "POURED")
    source = keyed(export, "POURED")
    getters, owners = index(state, "Poured"), index(state, "Pour")
    _require(fills.keys() == source.keys() == getters.keys() == owners.keys()
             == {i for k, i in disk if k == "POUR"} == {i for k, i in export if k == "POUR"},
             "incomplete pours")
    for i, row in fills.items():
        owner, layer = disk["POUR", i], owners[i]["Layer"]
        _require(all(owner[k] == export["POUR", i][k] for k in ("netName", "layerId", "locked", "order"))
                 and owner["layerId"] == layer == getters[i]["Layer"] and owner["netName"] == owners[i]["Net"]
                 and owner["locked"] == owners[i]["PrimitiveLock"] and getters[i]["PourPrimitiveId"] == i
                 and row["pourFill"] and len(row["pourFill"]) == len({a["id"] for a in row["pourFill"]}),
                 "different pour binding or missing fill")
        for a, b, c in zip(row["pourFill"], source[i]["pourFill"], getters[i]["PourFills"], strict=True):
            _require(a["id"] == b["id"] == c["id"] and a["fill"] is b["fill"] is c["fill"]
                     and a["strokeWidth"] == b["strokeWidth"] == c["lineWidth"]
                     and b["path"] == c["path"]["complexPolygon"], "changed poured copper")
            for x, y in zip(a["path"], b["path"], strict=True):
                if x != y:
                    _require(all(u == v or (type(u) in (float, int) and type(v) in (float, int)
                                            and abs(u-v) <= 1e-10) for u, v in zip(x, y, strict=True)),
                             "different fill path")
    return fills


def path_points(path):
    """Convert POURED's 10 mil coordinates and signed arc angles to mil."""
    def point(i):
        _require(i + 1 < len(path), "incomplete pour edge")
        return complex(_number(path[i]), _number(path[i + 1]))

    start = point(0)
    points = [start]
    i = 2
    while i < len(path):
        if path[i] in ("ARC", "CARC"):
            _require(i + 3 < len(path), "incomplete pour arc")
            angle = math.radians(_number(path[i + 1]))
            end = point(i + 2)
            _require(start != end and 0 < abs(angle) < 2 * math.pi, "invalid pour arc")
            center = (start + end) / 2 + .5j * (end - start) / math.tan(angle / 2)
            # Bound sagitta to 0.02 mil, with at least two chords per arc.
            step = 2 * math.acos(1 - min(1, .002 / abs(start - center)))
            _require(step > 0 and abs(angle) / step < 1000000, "invalid pour arc")
            count = max(2, math.ceil(abs(angle) / step))
            points.extend(center + (start - center) * cmath.exp(1j * angle * j / count) for j in range(1, count))
            i += 4
        else:
            i += int(path[i] == "L")
            end = point(i)
            i += 2
        points.append(end)
        start = end
    return [(p.real * 10, p.imag * 10) for p in points]


def fill_parts(paths, fill, width):
    """Yield solid polygons or thermal centrelines and their radii in mil."""
    from shapely import LineString, Polygon

    _require(paths and type(fill) is bool and _number(width) >= 0 and (fill or width > 0),
             "unsupported pour fill")
    rings = [path_points(path) for path in paths]
    if fill:
        for ring in rings:
            _require(len(ring) >= 4 and math.dist(ring[0], ring[-1]) < 1e-9, "open pour ring")
            ring[-1] = ring[0]
        polygon = Polygon(rings[0], rings[1:])
        _require(polygon.is_valid and polygon.area > 0, "invalid pour polygon")
        yield polygon, 0
    if width > 0:
        for ring in rings:
            _require(len(ring) >= 2, "missing thermal stroke")
            line = LineString(ring)
            _require(line.is_valid and line.length > 0, "invalid thermal stroke")
            yield line, 5 * width


def filled_copper(fills):
    """Union actual islands and round-ended spokes from selected POURED rows."""
    from shapely import union_all

    shapes = []
    for row in fills:
        _require(row["pourFill"], "missing pour fill")
        for part in row["pourFill"]:
            for shape, radius in fill_parts(part["path"], part["fill"], part["strokeWidth"]):
                shapes.append(shape.buffer(radius) if radius else shape)
    _require(shapes, "no filled copper")
    return union_all(shapes)
