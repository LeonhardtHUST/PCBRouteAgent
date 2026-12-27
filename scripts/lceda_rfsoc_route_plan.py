"""Generate and check a planar PLL pair and oscillator escape on a frozen RFSoC copy."""
import hashlib
import json
import math
from pathlib import Path

if __package__:
    from .lceda_native_sim_geometry import BOARD, MIL, PINS, XA, N, P
    from .lceda_rfsoc_readback import readback, short_lines
    from .prepare_lceda_rfsoc import documents, uid
else:
    from lceda_native_sim_geometry import BOARD, MIL, PINS, XA, N, P
    from lceda_rfsoc_readback import readback, short_lines
    from prepare_lceda_rfsoc import documents, uid


def center(pin):
    x, y = pin
    return round(x / MIL, 4), round(-y / MIL, 4)


def lines(net, width, path):
    return [dict(net=net, width=width, layer=1, x1=x, y1=y, x2=u, y2=v)
            for (x, y), (u, v) in zip(path, path[1:])]


def candidates(pitch):
    """Match the two vertical legs about the IC pin midpoint. Use 45 degree fanouts."""
    pads = {k: list(map(center, PINS[k].values())) for k in (P, N, XA)}
    axis = sum(pads[k][0][0] for k in (P, N)) / 2
    pair = []
    for net, sign in ((P, 1), (N, -1)):
        (x, y), (u, v) = pads[net]
        a = round(axis + sign * pitch / 2, 4)
        pair += lines(net, 4.2, [(x, y), (a, round(y - abs(a - x), 4)),
                                 (a, round(v + abs(u - a), 4)), (u, v)])
    (x, y), (u, v) = pads[XA]
    shift = abs(v - y)
    for launch in range(32, 45):
        bend = round(x - launch, 4)
        yield pair + lines(XA, 6, [(x, y), (bend, y), (round(bend - shift, 4), v), (u, v)])


def cut(full, proof):
    """Remove only the ten authorized routes, after the complete board was poured."""
    if proof["sourceSha256"] != BOARD or proof["nets"] != [P, N, XA] or proof["removed"] != 10:
        raise ValueError("unexpected original board or net selection")
    originals = {}
    for row in proof["originalRoutes"]:
        if row["net"] not in proof["nets"]:
            continue
        for item in row["original"]:
            body = item["body"]
            if (item["type"] != "LINE" or body["netName"] != row["net"] or body["layerId"] != 1
                    or body["locked"] is not False or item["id"] in originals):
                raise ValueError("unauthorized trace")
            originals[item["id"]] = body
    if len(originals) != 10 or {r["netName"] for r in originals.values()} != set(proof["nets"]):
        raise ValueError("incomplete cut authorization")
    result = []
    pcb = False
    for raw in full.splitlines(keepends=True):
        h, data = raw.rstrip().removesuffix("|").split("||", 1)
        tag = json.loads(h)
        if tag["type"] == "DOCHEAD":
            doc = json.loads(data)
            pcb = doc["docType"] == "PCB" and doc["uuid"] == proof["pcb"]
        if pcb and tag["type"] == "LINE" and tag["id"] in originals:
            if originals.pop(tag["id"]) != json.loads(data):
                raise ValueError("changed original trace")
        else:
            result.append(raw)
    if originals:
        raise ValueError("missing original traces")
    return "".join(result)


def score(path, obstacles):
    """Rank matched pairs by skew, then worst foreign-copper clearance."""
    from shapely import LineString

    lengths = {name: 0. for name in [P, N, XA]}
    checks = list(obstacles)
    margin = math.inf
    for row in path:
        name = row["net"]
        axis = LineString([(row["x1"], row["y1"]), (row["x2"], row["y2"])])
        lengths[name] += axis.length
        for net, shape, radius in checks:
            if net != name:
                margin = min(margin, axis.distance(shape) - radius - row["width"]/2)
        checks.append((name, axis, row["width"]/2))
    return abs(lengths[P] - lengths[N]), margin, lengths


def obstacles_in_window(state, window):
    """Conservative obstacle geometry for this component neighbourhood in mil."""
    from shapely import LineString, Point, box

    for r in state["Line"]:
        if r["Layer"] != 1 or r["Net"] in (P, N, XA):
            continue
        line = LineString([(r["StartX"], r["StartY"]), (r["EndX"], r["EndY"])])
        if line.distance(window) < r["LineWidth"]/2 + 20:
            yield r["Net"], line, r["LineWidth"]/2
    for r in state["Via"]:
        pt = Point(r["X"], r["Y"])
        if pt.distance(window) < r["Diameter"]/2 + 20:
            yield r["Net"], pt, r["Diameter"]/2
    for r in state["Pad"]:
        x, y = r["X"], r["Y"]
        if r["Layer"] not in (1, 12):
            continue
        if r["Pad"][0] == "POLYGON":
            extent = [q for q in r["Pad"][1] if q != "L"]
            poly = box(min(extent[::2]), min(extent[1::2]), max(extent[::2]), max(extent[1::2]))
            if poly.distance(window) < 20:
                raise ValueError("unsupported custom pad in routing window")
            continue
        w, h = r["Pad"][1:3]
        if Point(x, y).distance(window) > math.hypot(w, h)/2 + 20:
            continue
        if r["Rotation"] % 90 or r["SpecialPad"]:
            raise ValueError("unsupported pad in routing window")
        if r["Rotation"] % 180:
            w, h = h, w
        yield r["Net"], box(x-w/2, y-h/2, x+w/2, y+h/2), .15


def bind_obstacles(board, snap):
    """Only the 23 fully covered stubs may be missing from the getter list."""
    disk = documents(board)[uid(BOARD)]
    source = documents(snap["source"])[uid(BOARD)]
    lines = short_lines(disk, snap["state"])
    if (lines["diskLines"], lines["absent"]) != (28493, 23):
        raise ValueError("unexpected disk line inventory")
    readback(disk, source, snap["state"])
    for kind in ("ARC", "POURED"):
        if ({k: v for k, v in disk.items() if k[0] == kind}
                != {k: v for k, v in source.items() if k[0] == kind}):
            raise ValueError("disk and exported copper differ")


def generate(snap, board, proof):
    from shapely import Polygon, box

    if __package__:
        from .lceda_native_sim_geometry import path_points, records, terminals
    else:
        from lceda_native_sim_geometry import path_points, records, terminals

    bind_obstacles(board, snap)
    prepared = cut(board, proof)
    rows = records(snap["source"])
    if rows["PCB"]["uuid"] != proof["pcb"] or len(rows["POURED"]) != 89:
        raise ValueError("wrong board or incomplete pours")
    ids = terminals(rows)
    pads = {p["PrimitiveId"]: p for p in snap["state"]["Pad"]}
    for name in (P, N, XA):
        for pin, position in PINS[name].items():
            pad = pads[ids[pin][1]]
            if pad["Net"] != name or pad["Layer"] != 1 or math.dist(center(position), (pad["X"], pad["Y"])) > .072:
                raise ValueError("source pad mismatch")

    window = box(-2460, -1320, -2170, -1010)
    objects = list(obstacles_in_window(snap["state"], window))
    for key, row in rows["POUR"].items():
        if row["layerId"] != 1:
            continue
        path, = row["path"]
        outline = Polygon([(x / 10, y / 10) for x, y in path_points(path)])
        # Parent outlines are used only as exclusion bounds, never as a return path.
        if not outline.is_valid or outline.distance(window) <= 25:
            raise ValueError("unverified top-layer copper in route window")
    best = None
    for lineset in candidates(12):
        skew, gap, lengths = score(lineset, objects)
        if gap >= 3.5 and (best is None or gap > best[0]):
            best = gap, skew, lengths, lineset
    if not best:
        raise ValueError("no safe escape")
    gap, skew, lengths, chosen = best
    return prepared, dict(unit="mil", lines=chosen, vias=[]), dict(
        minGapMil=gap, skewMil=skew, lengthsMil=lengths, obstacles=len(objects),
        preparedSha256=hashlib.sha256(prepared.encode()).hexdigest())


if __name__ == "__main__":
    import argparse
    import shutil

    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("run", "proof", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    full = args.run / "project/pcb/RFSoC.epcb2"
    snapshot = args.run / "evidence/snapshot.json"
    prepared, proposal, report = generate(json.loads(snapshot.read_bytes()), full.read_text(), json.loads(args.proof.read_bytes()))
    report.update(fullSha256=hashlib.sha256(full.read_bytes()).hexdigest(), snapshotSha256=hashlib.sha256(snapshot.read_bytes()).hexdigest())
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    shutil.copytree(args.run / "project", args.output / "project")
    (args.output / "project/pcb/RFSoC.epcb2").write_text(prepared)
    (args.output / "plan.json").write_text(json.dumps(proposal, indent=2))
    (args.output / "proof.json").write_text(json.dumps(report, indent=2))
    print(report)
