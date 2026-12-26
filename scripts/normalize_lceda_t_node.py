"""Freeze a witnessed native T-node split in a new, isolated LCEDA copy."""
from __future__ import annotations

import argparse
import json
import runpy
import shutil
from decimal import Decimal
from fractions import Fraction
from pathlib import Path, PurePosixPath, PureWindowsPath

_COORDINATES = ("startX", "startY", "endX", "endY")
_LINE_FIELDS = {"partitionId", "groupId", "netName", "layerId", "width", "locked", "zIndex", *_COORDINATES}
_GETTER_FIELDS = {"PrimitiveId", "PrimitiveType", "Net", "Layer", "StartX", "StartY", "EndX", "EndY",
                  "LineWidth", "PrimitiveLock"}


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _same(a, b):
    return _json(a) == _json(b)


def _exact(value):
    if type(value) not in (int, float):
        raise ValueError("line dimension is not numeric")
    result = Decimal(str(value))
    if not result.is_finite() or abs(result) > 100000:
        raise ValueError("invalid line dimension")
    return result


def _endpoints(body):
    return ((_exact(body["startX"]), _exact(body["startY"])),
            (_exact(body["endX"]), _exact(body["endY"])))


def _properties(body):
    if set(body) != _LINE_FIELDS:
        raise ValueError("unrecognized source line attributes")
    if (type(body["netName"]) is not str or not body["netName"]
            or type(body["layerId"]) is not int or type(body["locked"]) is not bool
            or _exact(body["width"]) <= 0 or body["partitionId"] != ""
            or type(body["groupId"]) is not int or body["groupId"] != 0
            or type(body["zIndex"]) is not int or body["zIndex"] != -1):
        raise ValueError("invalid source line attributes")
    if len(set(_endpoints(body))) != 2:
        raise ValueError("zero-length source line")
    return {key: value for key, value in body.items() if key not in _COORDINATES}


def _edge(points):
    return tuple(sorted(points))


def _cross(a, b, p):
    # Exact rational arithmetic avoids rounding a nearly collinear point
    # onto a line when multiplying coordinates of different precision.
    ax, ay, bx, by, px, py = (Fraction(value) for value in (*a, *b, *p))
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def _inside(a, b, p):
    return _cross(a, b, p) == 0 and p not in (a, b) and all(
        min(i, j) <= k <= max(i, j) for i, j, k in zip(a, b, p, strict=True))


def prove_t_node(original, branch, split):
    """Prove exact two-edge coverage of the original segment at a real branch."""
    props = _properties(original)
    if len(split) != 2 or any(not _same(_properties(row), props) for row in split):
        raise ValueError("split changes protected line attributes")
    branch_props = _properties(branch)
    if any(branch_props[key] != props[key] for key in ("layerId", "netName")):
        raise ValueError("branch is on a different copper net or layer")
    a, b = _endpoints(original)
    c, d = _endpoints(branch)
    matches = [point for point in (c, d) if _inside(a, b, point)]
    if len(matches) != 1:
        raise ValueError("branch must have one strictly interior endpoint")
    junction, = matches
    tail = d if junction == c else c
    if _cross(a, b, tail) == 0:
        raise ValueError("branch must leave the original line")
    expected = {_edge((a, junction)), _edge((junction, b))}
    if {_edge(_endpoints(row)) for row in split} != expected:
        raise ValueError("split does not exactly cover the original line")
    return [str(coordinate) for coordinate in junction]


def _ticks(value):
    number = _exact(value)
    rounded = number.quantize(Decimal("0.000000001"))
    # Match the collector's integer-grid proof, allowing only binary float noise.
    if abs(number - rounded) > Decimal("0.000000000001"):
        raise ValueError("off-grid native getter geometry")
    return rounded


def _getter_line(identity, body, row):
    if (set(row) != _GETTER_FIELDS or row["PrimitiveType"] != "Line"
            or row["PrimitiveId"] != identity or row["Net"] != body["netName"]
            or not _same(row["Layer"], body["layerId"]) or not _same(row["PrimitiveLock"], body["locked"])):
        raise ValueError("native line getter identity or attributes differ")
    for api, key in (("StartX", "startX"), ("StartY", "startY"), ("EndX", "endX"),
                     ("EndY", "endY"), ("LineWidth", "width")):
        if _ticks(row[api]) != _ticks(body[key]):
            raise ValueError("native line getter geometry differs")


def _getter_map(snapshot, kind):
    rows = snapshot["state"][kind]
    result = {row["PrimitiveId"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("duplicate native primitive identity")
    return result


def _maps_same(actual, expected):
    return actual.keys() == expected.keys() and all(_same(actual[key], expected[key]) for key in actual)


def prove_observations(active, before, after, before_getter, after_getter, old, branch, ids):
    """Check both native captures authorize exactly the requested source change."""
    if len({old, branch, *ids}) != 4:
        raise ValueError("duplicate normalization identities")
    original_key, branch_key = ("LINE", old), ("LINE", branch)
    added_keys = [("LINE", identity) for identity in ids]
    if any(key not in active or key not in before for key in (original_key, branch_key)):
        raise ValueError("original line or branch missing")
    if any(key in before or key not in after for key in added_keys):
        raise ValueError("new observations must name two newly observed lines")
    # Disk and native capture agree on all effective copper before the split.
    copper = {"LINE", "VIA"}
    if not _maps_same({key: value for key, value in active.items() if key[0] in copper},
                      {key: value for key, value in before.items() if key[0] in copper}):
        raise ValueError("native baseline differs from original disk copper")
    expected = {key: body for key, body in before.items() if key != original_key}
    expected.update({key: after[key] for key in added_keys})
    if not _maps_same(after, expected):
        raise ValueError("native observations contain unrelated record changes")
    rows = [after[key] for key in added_keys]
    junction = prove_t_node(before[original_key], before[branch_key], rows)
    first = _getter_map(before_getter, "Line")
    second = _getter_map(after_getter, "Line")
    if set(first) != {key[1] for key in before if key[0] == "LINE"}:
        raise ValueError("native baseline getter line inventory differs")
    if old not in first or set(second) != set(first) - {old} | set(ids):
        raise ValueError("native split getter line inventory differs")
    if not _maps_same({key: row for key, row in first.items() if key != old},
                      {key: row for key, row in second.items() if key not in ids}):
        raise ValueError("native split changed a protected line getter")
    for identity, row in first.items():
        _getter_line(identity, before["LINE", identity], row)
    for identity, row in second.items():
        _getter_line(identity, after["LINE", identity], row)
    for kind in ("Via", "Arc", "Pad", "Pour", "Poured", "Fill", "Region", "Polyline"):
        if not _maps_same(_getter_map(before_getter, kind), _getter_map(after_getter, kind)):
            raise ValueError("native split changed other observed geometry")
    if any(not _same(before_getter[key], after_getter[key]) for key in ("layers", "rules", "rats", "drc")):
        raise ValueError("native split changed observed connectivity or rules")
    return {
        "junctionMil": junction, "removed": {"id": old, "body": before[original_key]},
        "branch": {"id": branch, "body": before[branch_key]},
        "added": [{"id": identity, "body": after["LINE", identity]} for identity in ids],
    }


def _load_observation(run, digest):
    req = json.loads((run / "request.json").read_bytes())
    intent = json.loads((run / "base-intent.json").read_bytes())
    raw = (run / "original.epcb2").read_bytes()
    snapshot_raw = (run / "base.json").read_bytes()
    path = PureWindowsPath if PureWindowsPath(req["root"]).drive else PurePosixPath
    directory = path(req["root"]) / req["run"] / "project"
    project = digest(str(directory).encode())
    binding = dict(project=project, pcb=req["pcb"], tab=req["pcb"] + "@" + project)
    claim = req["run"][8:] + digest(json.dumps(req, sort_keys=True, separators=(",", ":")).encode())[:32]
    if (req["run"] != run.name or req["files"][req["board"]] != digest(raw)
            or json.loads((run / "claim.json").read_bytes()) != claim
            or intent["binding"] != binding or type(intent["renderer"]) is not int
            or intent["renderer"] <= 0 or not isinstance(intent["session"], str) or not intent["session"].strip()):
        raise ValueError("native observation does not bind to original source")
    return req, intent, raw, snapshot_raw, json.loads(snapshot_raw)


def _native_records(path, snapshot, pcb, parse_container, active_documents):
    raw = snapshot["source"]
    header = '{"type":"DOCHEAD"}||'
    if not raw.startswith(header):
        raise ValueError("unexpected native observation source header")
    docs = parse_container(path, source_bytes=('{"type":"DOCHEAD","ticket":0}||' + raw[len(header):]).encode(),
                           strict=True)
    active = active_documents(docs)
    if active.keys() != {("PCB", pcb)}:
        raise ValueError("native observation PCB identity differs")
    return active["PCB", pcb]


def prepare(source, source_proof, before_run, split_run, old, branch, ids, output):
    from route_agent.engines.kicad.paths import require_pcbworld

    require_pcbworld()
    from pcb_world.lceda.eprj3 import parse_container

    helpers = runpy.run_path(str(Path(__file__).with_name("prepare_lceda_scale_copy.py")))
    append_records = runpy.run_path(str(Path(__file__).with_name("prepare_lceda_stack_scale.py")))["_append_records"]
    digest, inventory = helpers["digest"], helpers["inventory"]
    active_documents = helpers["active_documents"]
    source = source.resolve(strict=True)
    if source.suffix != ".eprj3" or output.exists() or output.is_symlink():
        raise ValueError("expected a project index and a new output directory")
    if output.resolve().is_relative_to(source.parent):
        raise ValueError("output must be outside the source project")
    files = inventory(source.parent)
    if files != source_proof["preparedFiles"]:
        raise ValueError("project differs from frozen preparation proof")
    first, first_intent, native, first_raw, first_snapshot = _load_observation(before_run, digest)
    second, second_intent, later, second_raw, second_snapshot = _load_observation(split_run, digest)
    pcb = source_proof["pcb"]
    if (first["pcb"] != pcb or second["pcb"] != pcb or first["board"] != second["board"]
            or any(not _same(first[key], second[key]) for key in ("engine", "index", "nets", "netRoutes", "files"))
            or native != later or first_intent["session"] == second_intent["session"]):
        raise ValueError("native observations are not distinct captures of the same source")
    index = json.loads(source.read_bytes())
    if index["format"] != "folder" or index["profile"]["pcbs"][pcb]["uuid"] != pcb:
        raise ValueError("PCB identity differs from project index")
    relative = Path(first["board"])
    if relative.as_posix() not in files or relative.suffix != ".epcb2" or relative.parts[0] != "pcb":
        raise ValueError("observed PCB file absent from frozen project")
    board = source.parent / relative
    raw = board.read_bytes()
    doc = ("PCB", pcb)
    native_docs = parse_container(board, source_bytes=native, strict=True)
    before = _native_records(board, first_snapshot, pcb, parse_container, active_documents)
    after = _native_records(board, second_snapshot, pcb, parse_container, active_documents)
    proof = prove_observations(active_documents(native_docs)[doc], before, after,
                               first_snapshot, second_snapshot, old, branch, ids)
    docs = parse_container(board, source_bytes=raw, strict=True)
    expected = active_documents(docs)
    active = expected[doc]
    for identity in (old, branch):
        if not _same(active["LINE", identity], before["LINE", identity]):
            raise ValueError("frozen input has a different original line or branch")
    for document in [*native_docs, *docs]:
        if any(row.id in ids for row in document.records):
            raise ValueError("split identity collides with record history")
    removed = {("LINE", old): active["LINE", old]}
    added = {("LINE", item["id"]): item["body"] for item in proof["added"]}
    updated = append_records(helpers["insert_tombstones"](raw, pcb, removed), pcb, added)
    expected[doc] = {key: body for key, body in active.items() if key not in removed} | added
    actual = active_documents(parse_container(board, source_bytes=updated, strict=True))
    if actual.keys() != expected.keys() or any(not _maps_same(actual[key], expected[key]) for key in expected):
        raise ValueError("unintended active record change")
    output.mkdir(mode=0o700, parents=True)
    folder = output / "project"
    shutil.copytree(source.parent, folder)
    (folder / relative).write_bytes(updated)
    prepared = files | {relative.as_posix(): digest(updated)}
    if inventory(folder) != prepared or inventory(source.parent) != files:
        raise ValueError("source or unrelated design file changed")
    result = dict(status="prepared", project=str((folder / source.name).resolve()), pcb=pcb,
                  sourceFiles=files, preparedFiles=prepared,
                  nets=source_proof["nets"], netRoutes=source_proof["netRoutes"],
                  preservedCopper=sum(key[0] in {"LINE", "VIA"} for key in actual[doc]),
                  nativeSourceDigest=digest(native), mergedBaseDigest=digest(first_raw),
                  splitBaseDigest=digest(second_raw), normalization=proof)
    if "copperLayers" in source_proof:
        result["copperLayers"] = source_proof["copperLayers"]
    (output / "normalization-proof.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--source-proof", type=Path, required=True)
    parser.add_argument("--before-run", type=Path, required=True)
    parser.add_argument("--split-run", type=Path, required=True)
    parser.add_argument("--old", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--split", nargs=2, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.source, json.loads(args.source_proof.read_bytes()), args.before_run,
                     args.split_run, args.old, args.branch, args.split, args.output)
    print(json.dumps({key: result[key] for key in ("status", "project", "pcb", "nets", "netRoutes",
                                                  "preservedCopper")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
