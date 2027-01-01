"""Offline openEMS experiment for the reopened LED_X coupon. No route or host actions."""
import argparse
import hashlib
import json
import math
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

from route_agent.integrations.lceda.joint import input_digest

ORDER = [1, *range(15, 33), 2]
FREQ = np.arange(1, 11) * 1e8
CENTER, CUTOFF = .6e9, 1.3e9
STEPS = 64000


def check(test, message):
    if not test:
        raise ValueError(message)


def pinned(path, sha256):
    data = path.read_bytes()
    check(hashlib.sha256(data).hexdigest() == sha256, "evidence digest")
    return json.loads(data)


def read_inputs(args):
    report = pinned(args.report, args.report_sha256)
    receipt = report["receipt"]
    run = args.run
    agent = run / "agent"
    delta = json.loads((agent / "delta.json").read_bytes())
    plan = delta["plan"]
    g = json.loads((agent / "conversion/baseline/board.geometry.json").read_bytes())
    candidate = report["reopenedCandidate"]
    check(receipt["run"] == run.name and receipt["status"] == "verified"
          and receipt["independentReopen"] and receipt["fullBoardConnected"]
          and receipt["reopened"]["drc"] == {} and receipt["layerOrder"] == ORDER
          and receipt["sourceDigest"] == delta["report"]["sourceDigest"]
          and receipt["blindViasAdded"] == 2 and receipt["buriedViasAdded"] == 1
          and isinstance(candidate, str) and candidate.isdecimal() and candidate == report["decision"]["winner"], "reopened receipt")
    original = input_digest(plan, g)
    check(original == report["decision"]["inputDigests"][candidate]
          and delta["report"]["protected"] == dict(lines=len(g["lines"]), vias=len(g["vias"]))
          and json.loads((args.report.parent / candidate / "result.json").read_bytes())["plan"] == plan,
          "changed frozen plan or protected copper")
    if args.geometry or args.repair or args.repair_sha256:
        check(args.geometry and args.repair and args.repair_sha256, "incomplete repair")
        repair = pinned(args.repair, args.repair_sha256)
        updated = json.loads(args.geometry.read_bytes())
        n = len(g["lines"])
        check(repair["originalInputDigest"] == original
              and repair["originalSavedDigest"] == receipt["savedDigest"]
              and repair["receiptSha256"] == report["receiptSha256"]
              and repair["unit"] == "mil" and repair["net"] == "LED_X"
              and repair["inputDigest"] == input_digest(plan, updated)
              and {**updated, "lines": updated["lines"][:n]} == g
              and len(updated["lines"]) > n
              and all(r["layer"] in (16, 31) and r["net"] == "GND" for r in updated["lines"][n:]),
              "repair binding or scope")
        for line, r in zip(repair["lines"], updated["lines"][n:], strict=True):
            check(line["net"] == "GND" and line["layer"] == r["layer"]
                  and line["width"]*.0254 == r["width"]
                  and line["x1"] < line["x2"] and line["y1"] == line["y2"]
                  and all(r[k] == {"x": line["x"+i]*.0254, "y": -line["y"+i]*.0254}
                          for i, k in (("1", "start"), ("2", "end"))), "repair coordinates")
        g = updated
    return plan, g


def model(plan, g):
    stack = g["stackup"]
    intent = g["electricalIntent"]["nets"]["LED_X"]
    check(plan["unit"] == "mil" and g["units"] == "mm"
          and intent["referenceLayers"] == [16, 31] and intent["referenceNet"] == "GND"
          and intent["impedanceOhm"] == 50 and len(stack) == 39
          and [r["id"] for r in stack[::2]] == [r["id"] for r in g["copper_layers"]] == ORDER
          and [r["zIndex"] for r in stack] == sorted({r["zIndex"] for r in stack})
          and all(math.isfinite(r["thickness_mm"]) and r["thickness_mm"] > 0 for r in stack)
          and all(r["type"] == "copper" for r in stack[::2])
          and all(r["type"] == "dielectric" and r["permittivity"] == 4.5 and r["lossTangent"] == 0
                  for r in stack[1::2]), "unsupported stack or ports")
    z = {r["id"]: -round(sum(t["thickness_mm"] for t in stack[:2*i]) + r["thickness_mm"]/2, 7)
         for i, r in enumerate(stack[::2])}
    vias = [dict(net=v["net"], span=v["layers"], xy=[v["x"]*.0254, -v["y"]*.0254],
                 radius=v["drill"]*.0127, land=v["diameter"]*.0127) for v in plan["vias"]]
    check(sorted(v["span"] for v in vias) == [[1, 15], [15, 32], [32, 2]]
          and all(v["net"] == "LED_X" for v in vias)
          and len(g["vias"]) == 1 and g["vias"][0]["net"] == "GND"
          and g["vias"][0].get("layers", [1, 2]) == [1, 2], "via chain")
    v, = g["vias"]
    vias.append(dict(net="GND", span=[1, 2], xy=[v["x"], v["y"]],
                     radius=v["drill"]/2, land=v["diameter"]/2))
    tracks = [dict(layer=r["layer"], width=r["width"]*.0254,
                   ends=[[r["x"+k]*.0254, -r["y"+k]*.0254] for k in "12"])
              for r in plan["lines"] if r["net"] == "LED_X"]
    pads = sorted([p for p in g["pads"] if p["net"] == "LED_X"], key=lambda p: p["layer"])
    check([(p["reference"], p["number"], p["layer"]) for p in pads] == [("R1", "2", 1), ("D2", "1", 2)]
          and all(p["shape"] == "RECT" and p["rotation"] == 0 for p in pads)
          and len(tracks) == 11 and all(t["width"] > 0 and t["layer"] in (1, 2, 15, 32) for t in tracks),
          "LED_X terminals")
    check(all(0 < v["radius"] < v["land"] for v in vias)
          and all(any(t["layer"] == layer and v["xy"] in t["ends"] for t in tracks)
                  for v in vias[:-1] for layer in v["span"]), "missing via landing")
    strips = [dict(layer=r["layer"], width=r["width"],
                   ends=[[r[k]["x"], r[k]["y"]] for k in ("start", "end")])
              for r in g["lines"] if r["layer"] in (16, 31) and r["net"] == "GND"]
    check(all(s["ends"][0][1] == s["ends"][1][1] and s["ends"][0][0] < s["ends"][1][0]
              and s["width"] > 0 for s in strips), "unsupported reference strip")
    for layer, p in zip((16, 31), pads, strict=True):
        check(gap(strips, layer, (p["x"], p["y"])) < 0 and gap(strips, layer, vias[-1]["xy"]) < 0,
              "unreferenced port or return")
        buried, = (v for v in vias if v["span"] == [15, 32])
        distance = gap(strips, layer, buried["xy"])
        check(distance >= max(g["rules"]["safe_clearance_mm"]+buried["land"],
                              g["rules"]["hole_clearance_mm"]+buried["radius"]), "antipad clearance")
    return dict(inputDigest=input_digest(plan, g), z=z, tracks=tracks, vias=vias, strips=strips, pads=pads)


def gap(strips, layer, xy):
    """Signed projected distance to horizontal round-ended strips, negative inside a strip."""
    x, y = xy
    return min(math.hypot(max(0, a-x, x-b), y-height) - s["width"]/2
               for s in strips if s["layer"] == layer for (a, height), (b, _) in [s["ends"]])


def outline(ends, radius):
    a, b = np.array(ends)
    angle = math.atan2(*(b-a)[::-1])
    t = angle + np.linspace(-np.pi/2, np.pi/2, 17)
    offsets = radius*np.column_stack((np.cos(t), np.sin(t)))
    return np.vstack((b+offsets, a-offsets)).T.tolist()


def ground_strips(m):
    for strip in m["strips"]:
        a, b = strip["ends"]
        if max(a[0], b[0]) < 14 - strip["width"]/2:
            continue
        ends = [[max(14.4, x), y] for x, y in (a, b)]
        yield strip["layer"], outline(ends, strip["width"]/2)


def check_ground(doc, m):
    """Same grid and ports can hide different ground openings. Check the actual CSXCAD polygons."""
    expected = [(10, layer, points) for layer, points in ground_strips(m)]
    for via in m["vias"]:
        if via["net"] == "GND":
            points = outline([via["xy"]]*2, via["land"])
            expected.extend((20, layer, points) for layer in ORDER)
    metal, = doc.findall(".//Properties/Metal[@Name='GND']")
    actual = metal.findall("Primitives/Polygon")
    check(len(actual) == len(expected) > 0, "GND polygon count")
    # XML floats have seven significant digits.
    for polygon, (priority, layer, points) in zip(actual, expected, strict=True):
        xy = [[float(vertex.get(key)) for vertex in polygon.findall("Vertex")] for key in ("X1", "X2")]
        check(polygon.get("NormDir") == "2" and int(polygon.get("Priority")) == priority
              and math.isclose(float(polygon.get("Elevation")), m["z"][layer], rel_tol=5e-7)
              and int(polygon.get("QtyVertices")) == len(xy[0]) == len(points[0])
              and np.allclose(xy, points, rtol=5e-7, atol=1e-12), "GND polygon mismatch")


def geometry(cs, m, fine):
    z = m["z"]
    board = cs.AddMaterial("FR4", epsilon=4.5)
    board.AddBox([14, -18, z[2]], [24, -1, z[1]], priority=1)
    ground = cs.AddMetal("GND")
    signal = cs.AddMetal("LED_X")
    for layer, points in ground_strips(m):
        ground.AddPolygon(points, "z", z[layer], priority=10)
    for i, trace in enumerate(m["tracks"]):
        cs.AddMetal(f"trace_{i}").AddPolygon(outline(trace["ends"], trace["width"]/2), "z", z[trace["layer"]], priority=21)
    for via in m["vias"]:
        prop = ground if via["net"] == "GND" else signal
        xy = via["xy"]
        a, b = via["span"]
        prop.AddCylinder([*xy, z[a]], [*xy, z[b]], radius=via["radius"], priority=20)
        for layer in ORDER[ORDER.index(a):ORDER.index(b)+1]:
            prop.AddPolygon(outline([xy, xy], via["land"]), "z", z[layer], priority=20)
    axes = [{12, 14, 16.5, 20.5, 24, 26}, {-20, -18, -16, -4, -1, 1}, {*z.values(), z[2]-2, z[1]+2}]
    for p in m["pads"]:
        x, y, h = p["x"], p["y"], z[p["layer"]]
        w, d = p["width"]/2, p["height"]/2
        signal.AddBox([x-w, y-d, h], [x+w, y+d, h], priority=10)
        axes[0].add(x)
        axes[1].add(y)
    for via in m["vias"]:
        for i, c in enumerate(via["xy"]):
            if min(abs(c-q) for q in axes[i]) > .04:
                axes[i].add(c)
    for r in m["tracks"]:
        for end in r["ends"]:
            for i, c in enumerate(end):
                if min(abs(c-q) for q in axes[i]) > .08:
                    axes[i].add(c)
    if fine:
        for i in (0, 1, 17, 18):
            axes[2].add((z[ORDER[i]]+z[ORDER[i+1]])/2)
    grid = cs.GetGrid()
    grid.SetDeltaUnit(1e-3)
    for i, axis in enumerate(axes):
        if i < 2:
            points = sorted(v for v in axis if (16.5 <= v <= 20.5 if i == 0 else -16 <= v <= -4))
            for a, b in zip(points, points[1:]):
                axis.update(np.linspace(a, b, 1+math.ceil((b-a)/(.10 if fine else .144))))
        grid.SetLines(i, sorted(axis))
        grid.SmoothMeshLines(i, .65, ratio=1.55, check_symmetry=False)
    lines = [list(grid.GetLines(i)) for i in range(3)]
    check(math.prod(map(len, lines)) <= 650000 and min(min(np.diff(x)) for x in lines) > .03,
          "mesh outside budget")
    check(not cs.Update(), "invalid CSXCAD")
    for via in m["vias"]:
        # A solid barrel must occupy at least one axial edge, including both laser vias.
        x, y = [min(lines[i], key=lambda a: abs(c-a)) for i, c in enumerate(via["xy"])]
        levels = [z[k] for k in via["span"]]
        prop = cs.GetPropertyByCoordPriority([x, y, sum(levels)/2])
        check(prop and prop.GetName() == via["net"], "unresolved via barrel")
    for layer, pad in zip((16, 31), m["pads"], strict=True):
        prop = cs.GetPropertyByCoordPriority([pad["x"], pad["y"], z[layer]])
        check(prop and prop.GetName() == "GND", "missing port ground")
    return list(map(len, lines))


def solve(m, out, fine, drive):
    from CSXCAD import ContinuousStructure
    from openEMS import openEMS

    out.mkdir()
    cs = ContinuousStructure()
    sim = openEMS(NrTS=STEPS, EndCriteria=1e-8, OverSampling=60)
    sim.SetCSX(cs)
    sim.SetGaussExcite(CENTER, CUTOFF)
    sim.SetBoundaryCond(["MUR"]*6)
    size = geometry(cs, m, fine)
    ports = []
    for i, p in enumerate(m["pads"]):
        x, y = p["x"], p["y"]
        start = [x, y, m["z"][[16, 31][i]]]
        stop = [x, y, m["z"][p["layer"]]]
        ports.append(sim.AddLumpedPort(i+1, 50, start, stop, "z", excite=int(i == drive), priority=5))
    sim.Write2XML(str(out/"geometry.xml"))
    print(out, size, flush=True)
    cwd = Path.cwd()
    with (out/"solver.log").open("xb") as log:
        fds = [os.dup(1), os.dup(2)]
        try:
            os.chdir(out)
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
            status = sim.Run(str(out), engine="sse-compressed", numThreads=1, exact_endcriteria=True,
                             disable_dumps=True, dump_statistics=True)
        finally:
            os.chdir(cwd)
            for i, fd in enumerate(fds, 1):
                os.dup2(fd, i)
                os.close(fd)
    check(not status, "openEMS failed")
    return size


def recorded_samples(root, m, drive):
    log = (root/"solver.log").read_text()
    check(not re.search(r"unused primitive|fallback to PEC|\berror\b|aborting simulation", log, re.I),
          "geometry or solver error")
    stats = (root/"openEMS_stats.txt").read_text().splitlines()
    cells, dt, steps, _, seconds = [float(r.split()[0]) for r in stats[:5]]
    doc = ElementTree.parse(root/"geometry.xml")
    check_ground(doc, m)
    size = [int(doc.find(f".//{axis}Lines").get("Qty")) for axis in "XYZ"]
    check(math.prod(size) == cells and 0 < dt < 1e-9 and 0 < steps <= STEPS, "inconsistent mesh")
    pulse = doc.find("./FDTD/Excitation")
    check(float(pulse.get("f0")) == CENTER and float(pulse.get("fc")) == CUTOFF, "unexpected pulse")
    source, = doc.findall(".//Properties/Excitation")
    check(source.get("Name") == f"port_excite_{drive+1}", "incorrect drive")
    length = re.search(r"Excitation signal length is: (\d+) timesteps", log)
    duration = 9 / (math.pi*CUTOFF)
    check(length and int(length[1]) == math.ceil(duration/dt) and steps*dt > duration,
          "incomplete Gaussian excitation")
    stopped = re.search(r"RunFDTD: end-criteria of .* reached after (\d+) timesteps", log)
    check((stopped and steps == int(stopped[1])) or steps == STEPS, "unknown stop")
    readings, tail = [], []
    stride = None
    for i, p in enumerate(m["pads"]):
        for kind, shift in (("ut", 0), ("it", .5)):
            path = root/f"port_{kind}_{i+1}"
            text = path.read_text()
            points = re.findall(r"coordinates: \(([^)]+)\) m", text)
            check(len(points) == 2, "missing probe coordinates")
            start, stop = [np.fromstring(x, sep=",")*1e3 for x in points]
            xy = [p["x"], p["y"]]
            z = [m["z"][layer] for layer in ([16, 31][i], p["layer"])]
            if kind == "ut":
                check(np.allclose([start, stop], [[*xy, z[0]], [*xy, z[1]]], rtol=5e-6),
                      "voltage probe coordinates")
            else:
                # Current probe headers describe the lower mesh line of a staggered cell.
                check(np.allclose(stop[:2], xy, rtol=5e-6) and np.all(start[:2] < stop[:2])
                      and start[2] == stop[2] and min(z)-5e-6 <= stop[2] <= max(z)+5e-6,
                      "current probe coordinates")
            t, v = np.loadtxt(path, comments="%").T
            check(v.ndim == 1 and len(t) >= 2, "short probe")
            if stride is None:
                stride = round(t[1]/dt)
            check(stride > 0 and len(t) == steps//stride+1 and t[-1] >= duration
                  and np.isfinite(v).all() and max(abs(v)) > 0
                  and np.allclose(t, (np.arange(len(t))*stride + shift)*dt, rtol=1e-8, atol=0),
                  "incomplete or invalid port sampling")
            readings.append((t, v))
            tail.append(float(max(abs(v[-len(v)//10:]))/max(abs(v))))
    return readings, dict(size=size, cells=int(cells), timestepS=dt, steps=int(steps), seconds=seconds,
                          excitationSteps=int(length[1]), durationS=steps*dt, energyDecayed=bool(stopped),
                          maxTailRatio=max(tail), sampleStride=stride)


def scattering(incident, reflected):
    """Recover B=SA from two independent excitations, indexed by frequency, receiver, driver."""
    check(incident.shape == reflected.shape == (len(FREQ), 2, 2)
          and np.isfinite(incident).all() and np.isfinite(reflected).all(), "invalid port waves")
    driven = np.diagonal(incident, axis1=1, axis2=2)
    check(np.min(abs(driven)) > 1e-20, "vanishing wave")
    ratio = np.min(abs(driven/driven[FREQ == CENTER]), axis=1)
    check(min(ratio) >= .1, "weak excitation")
    a, b = incident/driven[:, None, :], reflected/driven[:, None, :]
    check(abs(a-np.eye(2)).max() < .5, "nonisolated drives")
    s = np.linalg.solve(a.transpose(0, 2, 1), b.transpose(0, 2, 1)).transpose(0, 2, 1)
    check(np.isfinite(s).all() and abs(s@a-b).max() < 1e-12, "wave residual")
    return s, ratio


def transform(drives, fraction):
    columns = []
    for readings in drives:
        waves = []
        for t, v in readings:
            # Retain the actual staggered E and H timestamps in both transforms.
            n = int(len(t)*fraction)
            check(t[n-1] >= 9/(math.pi*CUTOFF), "short analysis window")
            waves.append((t[1]-t[0]) * (np.exp(-2j*np.pi*np.outer(FREQ, t[:n])) @ v[:n]))
        voltage, current = np.asarray(waves).reshape(2, 2, -1).transpose(1, 2, 0)
        columns.append(((voltage+50*current)/2, (voltage-50*current)/2))
    return scattering(*np.stack(columns, axis=-1))


def network(root, m, name):
    waves, stats = zip(*(recorded_samples(root/f"{name}-{i+1}", m, i) for i in range(2)), strict=True)
    check(stats[0]["size"] == stats[1]["size"] and stats[0]["timestepS"] == stats[1]["timestepS"],
          "drive mesh mismatch")
    s, ratios = transform(waves, 1.)
    partial, _ = transform(waves, .8)
    rows = []
    for i, f in enumerate(FREQ):
        sample = dict(frequencyHz=f, incidentRatio=ratios[i], maxSingularValue=np.linalg.svd(s[i], compute_uv=False)[0],
                      reciprocityResidual=abs(s[i, 0, 1]-s[i, 1, 0]), windowDelta=abs(s[i]-partial[i]).max())
        for (r, c), value in np.ndenumerate(s[i]):
            sample[f"s{r+1}{c+1}"] = [value.real, value.imag]
        rows.append(sample)
    return dict(drives=stats, samples=rows), s


def summarize(root, m, args):
    check(model(*read_inputs(args)) == m and json.loads((root/"model.json").read_bytes()) == json.loads(json.dumps(m)),
          "input changed during simulation")
    coarse, s0 = network(root, m, "coarse")
    fine, s1 = network(root, m, "fine")
    check(coarse["drives"][0]["cells"] < fine["drives"][0]["cells"], "no mesh refinement")
    results = coarse["samples"]+fine["samples"]
    diagnostics = {k: max(r[k] for r in results) for k in ("windowDelta", "maxSingularValue", "reciprocityResidual")}
    diagnostics.update(meshDelta=abs(s1-s0).max(), minIncidentRatio=min(r["incidentRatio"] for r in results),
                       sampledPassive=bool(diagnostics["maxSingularValue"] <= 1),
                       energyDecayed=all(d["energyDecayed"] for d in coarse["drives"]+fine["drives"]))
    repair = pinned(args.repair, args.repair_sha256) if args.repair else {}
    distances = []
    for v in m["vias"][:-1]:
        for layer in (16, 31):
            d = gap(m["strips"], layer, v["xy"])
            crosses = v["span"] == [15, 32]
            distances.append(dict(layer=layer, span=v["span"], projectedCenterToGroundMm=max(0, d),
                                  landClearanceMm=d-v["land"] if crosses else None,
                                  drillClearanceMm=d-v["radius"] if crosses else None))
    raw = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
           for p in sorted(root.glob("*/*")) if p.is_file()}
    record = dict(status="HOLD", productAcceptance=None, inputDigest=m["inputDigest"], rawSha256=raw,
                  reportSha256=args.report_sha256, repairSha256=args.repair_sha256,
                  repairReadbackSha256=repair.get("readbackSha256"), distances=distances,
                  pulseHz=dict(center=CENTER, cutoff=CUTOFF), maxSteps=STEPS, refinements=1,
                  ports=["50 ohm R1.2 to GND 16", "50 ohm D2.1 to GND 31"],
                  assumptions=["LED_X only, PEC strips and solid drills, all lands retained, lossless FR4 Dk 4.5",
                               "Sheet levels use copper centers. Laser via radii remain below the local mesh pitch",
                               "Local FR4 box x=14..24, y=-18..-1 mm. GND strips x=14.4..23.876 mm plus round caps",
                               "One return via. External ground leads, other nets, components and mask omitted",
                               "2 mm air, MUR boundaries. No boundary refinement, de-embedding or measured calibration",
                               "Sij=[real,imag], port j driven. Window sensitivity compares full and first 80 percent",
                               "No error bounds, broadband passivity, causality or product qualification"],
                  coarse=coarse, fine=fine, diagnostics=diagnostics)
    with (root/"summary.json").open("x") as stream:
        json.dump(record, stream, indent=2, allow_nan=False)
    print(json.dumps(diagnostics, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "report", "out", "geometry", "repair"):
        parser.add_argument("--"+key, type=Path, required=key in ("run", "report", "out"))
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--repair-sha256")
    args = parser.parse_args()
    m = model(*read_inputs(args))
    out = args.out.resolve()
    out.mkdir()
    (out/"model.json").write_text(json.dumps(m, indent=2))
    with ProcessPoolExecutor(max_workers=4) as pool:
        runs = [pool.submit(solve, m, out/f"{name}-{drive+1}", name == "fine", drive)
                for name in ("coarse", "fine") for drive in range(2)]
        for r in runs:
            r.result()
    summarize(out, m, args)


if __name__ == "__main__":
    main()
