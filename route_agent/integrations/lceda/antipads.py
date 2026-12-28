"""Enlarge existing circular plane clearances identified by large-board host DRC.

POURED coordinates use 10 mil. Preserve untouched curve commands, including
those on rings shared with other antipads. Reject ambiguous intersections.
"""
import cmath
import math
from collections import defaultdict

from .repair import _require


def _segments(path):
    """Return start/end, signed sweep, centre and endpoint token index."""
    a = complex(*path[:2])
    i = 2
    while i < len(path):
        if path[i] == "ARC":
            angle = math.radians(path[i+1])
            _require(0 < abs(angle) < math.tau, "bad arc")
            i += 2
        else:
            angle = 0.
            i += int(path[i] == "L")
        b = complex(*path[i:i+2])
        centre = (a+b)/2 + .5j*(b-a)/math.tan(angle/2) if angle else None
        yield a, b, angle, centre, i
        a = b
        i += 2
    _require(abs(a-complex(*path[:2])) < 1e-7, "open pour ring")


def _xy(z):
    return [z.real, z.imag]


def _intersections(a, b, centre, radius):
    direction = (b-a)/abs(b-a)
    normal = 1j*((a-centre)/direction).imag
    if abs(normal) >= radius:
        return ()
    chord = math.sqrt(radius**2-abs(normal)**2)
    return tuple(centre+(normal+d)*direction for d in (-chord, chord))


def _arc(a, b, centre):
    """Travel counterclockwise around the removed disk, with no reflex arcs."""
    angle = cmath.phase((b-centre)/(a-centre)) % math.tau
    _require(0 < angle < math.tau, "invalid clearance arc")
    if angle <= math.pi:
        return ["ARC", math.degrees(angle), *_xy(b)]
    mid = centre + (a-centre)*cmath.exp(.5j*angle)
    half = math.degrees(angle/2)
    return ["ARC", half, *_xy(mid), "ARC", half, *_xy(b)]


def _bridge(path, centre, radius):
    """Merge an enlarged internal hole with a straight portion of the outer ring."""
    updated = None
    for a, b, angle, _, i in _segments(path):
        if angle:
            continue
        roots = _intersections(a, b, centre, radius)
        if not roots or any(not 0 < ((r-a)/(b-a)).real < 1 for r in roots):
            continue
        _require(updated is None, "multiple boundary crossings")
        start, end = roots
        updated = [*path[:i], *_xy(start), *_arc(start, end, centre), "L", *path[i:]]
    return updated


def _expand(path, centre, radius, old):
    edges = list(_segments(path))
    hits = [i for i, (a, b, angle, origin, _) in enumerate(edges)
            if angle > 0 and abs(origin-centre) < 1e-6 and abs(abs(a-origin)-old) < 1e-6]
    _require(hits and hits == list(range(hits[0], hits[-1]+1)), "ambiguous clearance")
    if len(hits) == len(edges):
        _require(abs(sum(e[2] for e in edges)-math.tau) < 1e-7, "not a circular hole")
        return [*_xy(centre-radius), "ARC", 180, *_xy(centre+radius), "ARC", 180, *_xy(centre-radius)]
    _require(hits[0] > 0 and hits[-1]+1 < len(edges), "wrapped clearance")
    a, b, first, _, i = edges[hits[0]-1]
    c, d, last, _, _ = edges[hits[-1]+1]
    _require(not first and not last and abs(a-centre) > radius, "unsupported flanks")
    start = _intersections(a, b, centre, radius)[0]
    if abs(d-centre) > radius:
        end = _intersections(c, d, centre, radius)[1]
        tail = path[edges[hits[-1]][4]+2:]
    else:
        # The short outgoing straight is now inside the disk. Trim the next fillet
        # at its true circle intersection, preserving its centre and far endpoint.
        _, finish, angle, other, j = edges[hits[-1]+2]
        _require(0 < angle <= math.pi and abs(finish-centre) > radius, "unsupported outgoing fillet")
        delta = other-centre
        offset = (radius**2 + abs(delta)**2 - abs(finish-other)**2)/(2*abs(delta))
        _require(abs(offset) < radius, "missing fillet intersection")
        height = math.sqrt(radius**2-offset**2)
        roots = [centre + complex(offset, h)*delta/abs(delta) for h in (-height, height)]
        sweeps = [cmath.phase((finish-other)/(point-other)) for point in roots]
        trim, = (sweep for sweep in sweeps if 0 < sweep < angle)
        end = other+(finish-other)*cmath.exp(-1j*trim)
        tail = ["ARC", math.degrees(trim), *path[j:]]
    return [*path[:i], *_xy(start), *_arc(start, end, centre), *tail]


def _cut(fill, targets):
    rings = fill["path"]
    candidates = defaultdict(set)
    for idx, path in enumerate(rings):
        for _, _, angle, origin, _ in _segments(path):
            if angle > 0:
                candidates[round(origin.real, 6), round(origin.imag, 6)].add(idx)
    modified = {}
    owners = defaultdict(list)
    for key, centre, radius, old in sorted(targets):
        idx, = candidates[round(centre.real, 6), round(centre.imag, 6)]
        path = modified.get(idx, rings[idx])
        grown = _expand(path, centre, radius, old)
        if idx and len(grown) == 10 and grown[2] == "ARC" and grown[3] == 180:
            boundary = _bridge(modified.get(0, rings[0]), centre, radius)
            if boundary is not None:
                modified[0] = boundary
                owners[0].append(key)
                grown = None
        modified[idx] = grown
        owners[idx].append(key)
    for idx, path in sorted(modified.items()):
        yield dict(fill=fill["id"], index=idx, path=path, vias=owners[idx])


def clearance_cuts(disk, drills, feedback):
    """Only use the observed host offset when it agrees with the actual arc and drill.

    On these padless layers the host reports arc radius minus *diameter*.
    This check is specific to the feedback, not a general drill clearance rule.
    """
    targets = defaultdict(dict)
    vias = {v["PrimitiveId"]: v for v in feedback["state"]["Via"]}
    for group in feedback["drc"]:
        for category in group["list"]:
            for leaf in category["list"]:
                if leaf["errorType"] == "Connection Error":
                    continue
                d = leaf["explanation"]["errData"]
                fill, pid = leaf["objs"]
                _require(leaf["errorObjType"] == "Copper Region(Filled) to Hole"
                         and d["obj1"] == fill and d["obj2"] == pid and pid in drills and pid not in targets[fill],
                         "unrelated clearance")
                via = disk["VIA"][pid]
                centre = complex(via["centerX"], via["centerY"])/10
                layer, through = d["layerIds"]
                _require(through == 12 and layer in via["unusedInnerLayers"] and
                         vias[pid]["HoleDiameter"] == drills[pid] and 0 < d["minDistance"] < d["clearance"]
                         and abs(d["clearance"]-.5) < 1e-8, "unsupported drill clearance")
                old = drills[pid]/10 + d["minDistance"]
                new = drills[pid]/10 + d["clearance"] + .01
                targets[fill][pid] = (centre, new, old, layer)
    changes = []
    for parent, zone in disk["POURED"].items():
        for fill in zone["pourFill"]:
            if fill["id"] not in targets:
                continue
            cuts = targets.pop(fill["id"])
            pour = disk["POUR"][parent]
            _require(fill["fill"] and not fill["strokeWidth"] and not pour["locked"] and all(
                data[3] == pour["layerId"] and disk["VIA"][pid]["netName"] != pour["netName"]
                for pid, data in cuts.items()), "wrong plane")
            parts = _cut(fill, [(pid, *data[:3]) for pid, data in cuts.items()])
            changes.extend(dict(pour=parent, **p) for p in parts)
    _require(changes and not targets, "incomplete clearance coverage")
    return changes
