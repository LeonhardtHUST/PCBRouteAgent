"""Prepare a documented SI/PDN test coupon from the pinned Blink 20L fixture."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

BOARD = "pcb/PCB1.epcb2"
EXPECTED = "6a402c0ee17f496aa9e1812cacbd731098c7597a04eb48db264cf0c444cb974b"
D1 = "1bdaba32cf3d9251"
D2 = "d25d21fa20eccfb2"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def coupon(data, outer_um, short_rail):
    if hashlib.sha256(data).hexdigest() != EXPECTED:
        raise ValueError("expected the unmodified 20-layer Blink control")
    rows = []
    active = False
    for raw in data.decode().splitlines():
        head, value = raw.removesuffix("|").split("||")
        meta = json.loads(head)
        kind = meta["type"]
        obj = json.loads(value) if value else {}
        if kind == "DOCHEAD":
            active = obj["docType"] == "PCB"
        if not active or not obj:
            rows.append(raw.removesuffix("|"))
            continue
        if kind == "LAYER_PHYS":
            layer = json.loads(meta["id"])[1]
            if 361 <= layer <= 379:
                obj.update(thickness=round((outer_um if layer in (361, 379) else 60) / 25.4, 5),
                           permittivity=4.2, lossTangent=.017)
            elif 15 <= layer <= 32:
                obj["thickness"] = .6
        elif kind in ("COMPONENT", "ATTR"):
            component = meta["id"] if kind == "COMPONENT" else obj.get("parentId")
            if component == D2 and obj.get("x") is not None:
                obj.update(x=obj["x"] + 600, y=round(obj["y"] - 96.698, 6))
            elif short_rail and component == D1 and obj.get("x") is not None:
                obj["x"] = round(obj["x"] + 310, 6)
            else:
                rows.append(raw.removesuffix("|"))
                continue
        elif kind == "LINE" and obj["netName"] == "GND":
            # Terminate the fixture's two return leads on plated through holes.
            if meta["ticket"] == 207:
                obj["endX"] = 1412.2
            if meta["ticket"] == 208:
                obj.update(startX=1412.2, endX=1412.2, endY=167.008)
        else:
            rows.append(raw.removesuffix("|"))
            continue
        rows.append(head + "||" + compact(obj))

    def add(kind, key, obj):
        meta = dict(type=kind, ticket=500 + len(rows), id=key)
        rows.append(compact(meta) + "||" + compact(obj))

    # Solid overlapping GND strips retain their widths and network in the
    # editor. The return path can be verified without a polygon refill.
    for i, y in enumerate((145, 185, 225, 265, 305)):
        add("LINE", f"b92044000000000{i}", dict(partitionId="", groupId=0, netName="GND", layerId=15,
            startX=120, startY=y, endX=1480, endY=y, width=98, locked=False, zIndex=-1))
    for i, (x, y) in enumerate([(384.3, 167.7), (1412.2, 167.008)]):
        add("LINE", f"b92050000000000{i}", dict(partitionId="", groupId=0, layerId=1, netName="GND",
            startX=x, startY=y, endX=x, endY=230, width=10, locked=False, zIndex=-1))
        add("VIA", f"b92060000000000{i}", dict(partitionId="", groupId=0, netName="GND", ruleName="",
            centerX=x, centerY=230, holeDiameter=12, viaDiameter=24, viaType="NORMAL",
            topSolderExpansion=None, bottomSolderExpansion=None, locked=False,
            unusedInnerLayers=[], propagationDelay=0))
    return "|\n".join(rows).encode()


def prepare(source, dest, outer_um, short_rail):
    board = coupon((source / BOARD).read_bytes(), outer_um, short_rail)
    dest.mkdir(mode=0o700)
    project = dest / "project"
    shutil.copytree(source, project)
    (project / BOARD).write_bytes(board)
    ref = dict(referenceNet="GND", referenceLayers=[15])
    # Declared laboratory excitations for the interconnect. They do not
    # describe the electrical requirements of the original LED circuit.
    intent = dict(nets=dict(
        LED_X=dict(role="highSpeed", impedanceOhm=50, delayPsPerMm=6, maxDelayPs=150, **ref),
        V_LED=dict(role="power", voltageV=3.3, rippleV=.05, stepA=.1, bandHz=[1e4, 3e7],
                   resistivityOhmM=1.724e-8, **ref)))
    nets = list(intent["nets"])
    hashes = {str(p.relative_to(project)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in project.rglob("*") if p.is_file()}
    proof = dict(pcb="2014c469efa64a1b", nets=nets, netRoutes=[dict(net=n) for n in nets],
                 electricalIntent=intent, preparedFiles=hashes, sourceBoard=EXPECTED)
    (dest / "stack-proof.json").write_text(json.dumps(proof, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--outer-um", type=int, choices=[100, 148], default=148)
    parser.add_argument("--short-rail", action="store_true")
    args = parser.parse_args()
    prepare(args.source, args.dest, args.outer_um, args.short_rail)
