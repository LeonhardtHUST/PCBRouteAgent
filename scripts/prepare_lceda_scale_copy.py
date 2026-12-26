"""Create an isolated LCEDA project with precisely declared target copper cuts."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or (not path.is_dir() and not path.is_file()):
            raise ValueError(f"unsafe project entry: {path}")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = digest(path.read_bytes())
    return files


def select_cuts(manifest, count, active):
    if manifest["version"] != 1 or not 2 <= count <= 32:
        raise ValueError("unsupported cut manifest or target count")
    routes = manifest["cutRoutes"][:count]
    if len(routes) != count:
        raise ValueError("not enough declared targets")
    names, removed = [], {}
    for route in routes:
        net = route["net"]
        if not isinstance(net, str) or not net or net in names or not route["remove"]:
            raise ValueError("invalid cut target")
        names.append(net)
        for item in route["remove"]:
            key = (item["type"], item["id"])
            body = item["body"]
            if (key[0] not in {"LINE", "VIA"} or key in removed
                    or key not in active or active[key] != body or body["netName"] != net):
                raise ValueError(f"cut differs from exact target copper: {key}")
            removed[key] = body
    return names, removed


def insert_tombstones(raw, pcb, removed):
    """Append deletion records within the selected document without rewriting it."""
    rows = raw.splitlines(keepends=True)
    start = end = None
    max_ticket = -1
    for index, row in enumerate(rows):
        header, body = row.decode("utf-8-sig").split("||", 1)
        head = json.loads(header)
        max_ticket = max(max_ticket, head["ticket"])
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
    for offset, (kind, identity) in enumerate(removed, 1):
        head = dict(type=kind, ticket=max_ticket + offset, id=identity)
        additions.append((json.dumps(head, ensure_ascii=False, separators=(",", ":")) + "|||\n").encode())
    return b"".join([prefix, *additions, *rows[end:]])


def active_documents(documents):
    from pcb_world.lceda.eprj3 import effective_records

    return {(doc.doc_type, doc.uuid): {(row.type, row.id): row.body for row in effective_records(doc.records)}
            for doc in documents}


def prepare(source, manifest, count, output):
    from route_agent.engines.kicad.paths import require_pcbworld

    require_pcbworld()
    from pcb_world.lceda.eprj3 import parse_container

    source = source.resolve(strict=True)
    if source.suffix != ".eprj3" or output.exists() or output.is_symlink():
        raise ValueError("expected a project index and a new output directory")
    if output.resolve().is_relative_to(source.parent):
        raise ValueError("output must be outside the source project")
    original = inventory(source.parent)
    pcb = manifest["pcb"]
    doc = ("PCB", pcb)
    index = json.loads(source.read_bytes())
    if index["format"] != "folder" or index["profile"]["pcbs"][pcb]["uuid"] != pcb:
        raise ValueError("PCB identity differs from project index")
    candidates = []
    for board in sorted((source.parent / "pcb").glob("*.epcb2")):
        data = board.read_bytes()
        docs = parse_container(board, source_bytes=data)
        if any((r.doc_type, r.uuid) == doc for r in docs):
            candidates.append((board, data))
    if len(candidates) != 1:
        raise ValueError("missing or ambiguous PCB")
    board, data = candidates[0]
    if digest(data) != manifest["sourceDigest"]:
        raise ValueError("cut manifest is for different source bytes")
    expected = active_documents(parse_container(board, source_bytes=data, strict=True))
    names, removed = select_cuts(manifest, count, expected[doc])
    updated = insert_tombstones(data, pcb, removed)
    active = active_documents(parse_container(board, source_bytes=updated, strict=True))
    if any(active[doc].get(key) is not None for key in removed):
        raise ValueError("target copper survived deletion")
    expected[doc] = {key: body for key, body in expected[doc].items() if key not in removed}
    if active != expected:
        raise ValueError("unintended active record change")
    output.mkdir(mode=0o700, parents=True)
    folder = output / "project"
    shutil.copytree(source.parent, folder)
    relative = board.relative_to(source.parent)
    (folder / relative).write_bytes(updated)
    expected_files = {**original, relative.as_posix(): digest(updated)}
    if inventory(folder) != expected_files or inventory(source.parent) != original:
        raise ValueError("source or unrelated design file changed")
    proof = dict(status="prepared", project=str((folder / source.name).resolve()), pcb=pcb,
                 sourceFiles=original, preparedFiles=expected_files,
                 removed=[dict(type=k[0], id=k[1], body=v) for k, v in removed.items()],
                 nets=names, netRoutes=[dict(net=name) for name in names],
                 preservedCopper=sum(key[0] in {"LINE", "VIA"} for key in expected[doc]))
    (output / "cut-proof.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n")
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--nets", type=int, choices=range(2, 33), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    proof = prepare(args.source, json.loads(args.manifest.read_bytes()), args.nets, args.output)
    print(json.dumps({key: proof[key] for key in ("status", "project", "pcb", "nets", "netRoutes",
                                                "preservedCopper")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
