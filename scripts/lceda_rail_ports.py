"""Check a local antipad prediction against the reopened VCC_1.8V distribution.

DC test ports go from R239.2 to one U9 supply ball at a time. The bypass
tests use a different boundary condition, from the ball to a GND return.
"""

import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
from shapely import LineString, Point, get_parts, union_all

from . import lceda_gtr_pins as pins
from . import lceda_rail_sheet as field
from . import lceda_shared_geometry as geometry
from . import lceda_transition_supply as supply
from .lceda_coupon_sim import digest, require
from .lceda_native_short_routes import pad

RAIL = field.RAIL


def feed(parts):
    """Stop at the downstream side of the current shunt, before any active model."""
    device, shunt = parts["U2"], parts["R239"]
    terminals = {p["number"]: p["pinFunction"] for p in device["pads"] if p["net"] == "LTM2_VOUT3"}
    require(device["properties"]["PART_NUMBER"] == "LTM4644IY#PBF"
            and terminals == dict(F1="VOUT3_1_F1", G1="VOUT3_2_G1", G2="VOUT3_3_G2")
            and shunt["properties"]["PART_NUMBER"] == "KRL2012E-M-R010-F-T5"
            and shunt["nominalSI"] == .01 and not shunt["excluded"]
            and sorted((p["number"], p["net"], p["layer"]) for p in shunt["pads"])
            == [("1", "LTM2_VOUT3", 1), ("2", RAIL, 1)], "unconfirmed R239 supply boundary")
    return next(p["id"] for p in shunt["pads"] if p["number"] == "2")


def remote_island(net, fills):
    """Find every via in the additional connected top copper, including its fanouts."""
    require(sorted(l for _, l in net["pours"]) == [1, 22], "unexpected auxiliary pours")
    top = geometry.filled_copper([fills[k] for k, layer in net["pours"] if layer == 1])
    vias = {v["PrimitiveId"]: Point(v["X"], v["Y"]).buffer(v["Diameter"]/2)
            for v in net["vias"] if 1 not in v["unused"]}
    land = {}
    for p in net["pads"]:
        if p["Layer"] == 1:
            shape, radius, error = pad(p)
            land[p["pin"]] = shape.buffer(radius + error)
    tracks = [LineString(r["xyMil"]).buffer(r["widthMil"]/2) for r in net["lines"] if r["layer"] == 1]
    copper = union_all([top, *vias.values(), *land.values(), *tracks])
    island, = [p for p in get_parts(copper) if p.intersects(top)]
    contacts = sorted(k for k, p in vias.items() if island.intersects(p))
    require(len(contacts) == 3 and {k for k, p in land.items() if island.intersects(p)}
            == {"U33.1", "U33.4", "C279.1"}, "unexpected top bypass")
    return contacts


def paths(edges, source, sinks):
    """Identify the two parallel fanouts and the individual ball barrels."""
    require(len(set([source, *sinks])) == 1+len(sinks), "coincident DC terminals")
    vias = {a: (key, r) for a, b, r, kind, key in edges if kind == "via" and b == 0}
    lines = [(b if a == source else a, r) for a, b, r, kind, _ in edges if kind == "line" and source in (a, b)]
    require(len(lines) == 2 and len(vias) == len(sinks)+2 and len(edges) == len(sinks)+4
            and set(vias) == {*sinks, *(k for k, _ in lines)}
            and len({uid for uid, _ in vias.values()}) == len(vias), "unexpected DC fanout topology")
    return [(vias[k][0], r+vias[k][1]) for k, r in lines], [vias[k] for k in sinks]


def energy(z, order, arms, sinks, short=()):
    """Minimize dissipated power for 1 A through the two feeds and optional floating short.

    Use the first via as a potential datum. Each free column transfers one
    ampere between a pair of electrodes, preserving total injected current.
    """
    matrix = np.asarray(z)
    require(len(set(order)) == len(order) and matrix.shape == (len(order)-1,)*2
            and np.isfinite(matrix).all() and np.allclose(matrix, matrix.T, atol=1e-12, rtol=1e-9),
            "invalid sheet impedance")
    basis = dict(zip(order, np.eye(len(order))[:, 1:], strict=True))
    (a, ra), (b, rb) = arms
    require(len({a, b, *short, *(p for p, _ in sinks)}) == len(short)+len(sinks)+2
            and all(k in basis and r > 0 for k, r in [*arms, *sinks]) and set(short) <= basis.keys(),
            "ambiguous sheet terminals")
    base = np.column_stack([basis[b]-basis[p] for p, _ in sinks])
    free = np.column_stack([basis[a]-basis[b], *(basis[k]-basis[short[0]] for k in short[1:])])
    gram, linear = free.T @ matrix @ free, free.T @ matrix @ base
    gram[0, 0] += ra+rb
    linear[0] -= rb
    split = np.linalg.solve(gram, -linear)
    current = base + free @ split
    power = np.sum(current*(matrix @ current), axis=0)
    result = power + ra*split[0]**2 + rb*(1-split[0])**2 + [r for _, r in sinks]
    require(np.all((split[0] >= 0) & (split[0] <= 1)) and np.all(power > 0), "invalid port power")
    return result, split[0]


def dc(plane, positive, tests, sheet, info, remote, out):
    terminals = [p["ids"][0] for p in tests]
    edges, nodes, size = plane.subset([positive, *terminals], 0, False)
    source, sinks = nodes[positive], [nodes[k] for k in terminals]
    arms, barrels = paths(edges, source, sinks)
    fine, order = info["fine"], info["viaOrder"]
    minimum, _ = energy(fine["lowerImpedanceOhm"], order, arms, barrels, remote)
    maximum, _ = energy(fine["upperImpedanceOhm"], order, arms, barrels)
    value, split = energy(fine["lowerImpedanceOhm"], order, arms, barrels)
    require(np.all(minimum <= value+1e-12) and np.all(value <= maximum+1e-12), "inconsistent energy bounds")
    copper, size = supply.spread(plane, 0, edges, nodes, size, sheet)
    # An all-resistive deck has exactly the DC response at 1 Hz.
    args = copper, [], [(source, k) for k in sinks]
    empty = np.empty((0, 1), complex)
    nodal = supply.driving_point(*args, size, empty, frequencies=[1.])[:, 0]
    spice = supply.spice(*args, empty, out, frequencies=[1.])[:, 0]
    error = float(max(abs(nodal/value-1).max(), abs(spice/value-1).max()))
    require(error <= supply.SPICE_TOLERANCE, "DC nodal or ngspice discrepancy")
    return dict(source="R239.2", sourceId=positive, branchesOhm=arms, remoteVias=remote,
                maxRelative=error, ngspicePoints=len(spice), ports=[
                    dict(pin=test["pins"][0], via=barrels[i][0], firstArmFraction=split[i], ohm=value[i],
                         lowerShortOhm=minimum[i], upperOpenOhm=maximum[i])
                    for i, test in enumerate(tests)])


def simulate(root, folder, models, out, **evidence):
    def stage():
        return supply.stage(root, **evidence)

    modules = (pins, field, supply, geometry, supply.native, supply.pdn, supply.device, supply.source,
               supply.load, supply.load.geometry, supply.load.geometry.readback)
    programs = [Path(__file__), *(Path(m.__file__) for m in modules)]
    hashes = {p.name: digest(p) for p in programs}
    text, raw, inputs = stage()
    data, stack, order, fills, proof = supply.load.geometry.extract(text.decode(), json.loads(raw))
    require(inputs["pcb"] == proof["pcb"] and not proof["ratlines"] and not proof["drcCategories"],
            "unverified supply board")
    parts = supply.load.bind(supply.source.source_board(), text.decode(), data, stack, order)
    upstream = pins._schematic(parts, folder, "regs2.kicad_sch", {"U2", "R239", "C73", "R208", "R170"})
    pinout = pins._pinout(parts["U9"], folder)
    positive = feed(parts)
    planes = {k: supply.pdn.Plane(data[k], stack, order, fills, k == "GND") for k in ("GND", RAIL)}
    plane = planes[RAIL]
    remote = remote_island(data[RAIL], fills)
    caps, bulk, excluded = supply.capacitors(parts, RAIL, planes)
    tests, missing = supply.ports(parts["U9"], RAIL, planes)
    require(len(tests) == 22 and not missing and len(caps) == 9 and planes["GND"].info["layer"] == 15
            and positive in plane.contacts and len(plane.contacts) == len(data[RAIL]["pads"]), "incomplete rail ports")
    samples, models_used = {}, {}
    for part in sorted({c["partNumber"] for c in caps.values()}):
        f, z, _ = supply.vendor(models/(part+".zip"), part)
        samples[part] = supply.device.sample(f, z, supply.pdn.FREQ)
        models_used[part] = supply.MODELS[part][0]
    del parts, data["GND"]
    sheet, info = field.solve(plane, data[RAIL], stack, fills)
    require(info["numericalAgreement"] and info["net"] == RAIL, "unresolved rail reduction")
    out.mkdir(parents=True, exist_ok=False)
    series = dc(plane, positive, tests, sheet, info, remote, out/"dc")
    ideal = supply.network(RAIL, planes, caps, tests, samples, out/"ideal")
    spread = supply.network(RAIL, planes, caps, tests, samples, out/"spread", sheet=sheet)
    require(ideal["numericalAgreement"] and spread["numericalAgreement"], "unresolved bypass comparison")
    require(stage() == (text, raw, inputs), "changed rail board")
    require(hashes == {p.name: digest(p) for p in programs}, "changed rail solver")
    sources = {k: pins.HASHES[k] for k in ("amd-package-pinouts.zip", "regs2.kicad_sch")}
    require(all(digest(models/(k+".zip")) == v for k, v in models_used.items())
            and all(digest(folder/k) == v for k, v in sources.items()), "changed rail models")
    summary = dict(ports=len(tests), contactPairs=len(sheet),
                   maxCopperOhm=max(p["ohm"] for p in series["ports"]),
                   maxSpanOhm=max(p["upperOpenOhm"]-p["lowerShortOhm"] for p in series["ports"]),
                   ngspicePoints=sum(r["ngspicePoints"] for r in (series, ideal, spread)),
                   maxRelative=max(series["maxRelative"], ideal["maxNgspiceRelative"], spread["maxNgspiceRelative"]))
    report = dict(inputs=dict(inputs, kicad=supply.source.PCB_HASH, **{k: v for k, v in evidence.items() if k.endswith("sha256")}),
                  schematic=upstream, pinout=pinout, sourceHashes=sources, models=models_used, programs=hashes,
                  ngspice=subprocess.check_output(["ngspice", "-v"], text=True).splitlines()[1],
                  outputs={str(p.relative_to(out)): digest(p) for p in sorted(out.rglob("*")) if p.is_file()},
                  summary=summary, sheet=info, dc=series, frequenciesHz=supply.pdn.FREQ.tolist(),
                  tests=tests, bypasses=caps, excluded=sorted([*bulk, *excluded]), ideal=ideal, spread=spread,
                  assumedWallUm=20, loadCurrentA=None, productAcceptance=None,
                  assumptions=["DC transfer uses one R239.2 to U9 positive-copper test at a time. No return or shunt.",
                               "DC interval combines the sheet discretization with open or ideal bypass between three remote vias.",
                               "Interval excludes stack, material, temperature, arcs, pad contacts and hole-wall uncertainty.",
                               "AC ports go from individual U9 balls to their nearest verified U9 GND function.",
                               "AC omits the top island, VRM, bulk, interconnect reactance and GND spreading."])
    (out/"report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "folder", "models", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    for key in ("verified", "terminal"):
        parser.add_argument("--"+key, type=Path)
        parser.add_argument("--"+key+"-sha256")
    print(simulate(**vars(parser.parse_args())))
