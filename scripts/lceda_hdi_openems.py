"""Offline openEMS experiment for the reopened LED_X coupon. No route or host actions."""
import argparse
import hashlib
import json
import math
import os
import re
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

from route_agent.integrations.lceda.joint import input_digest

ORDER = [1, *range(15, 33), 2]
FREQ = np.arange(1, 11) * 1e8
CENTER, CUTOFF = .6e9, 1.3e9
STEPS = 64000
LASER_STEPS = 144000
# Keep the original sampling clock. The derivative pulse peaks in frequency near 563 MHz.
BIPOLAR_EXPR = "(2.5e9*t-6)*exp(-((2.5e9*t-6)^2))"
BIPOLAR_HZ = CENTER + CUTOFF
BIPOLAR_STEPS = {"coarse": 120000, "fine": 180000, "laser": 390000}
INTERMEDIATE_STEPS = 240000
RAW_FILES = ("geometry.xml", "solver.log", "openEMS_stats.txt", "openEMS_run_stats.txt",
             "et", "ht", "port_ut_1", "port_ut_2", "port_it_1", "port_it_2")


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


def laser_vias(m):
    vias = [v for v in m["vias"] if v["span"] in ([1, 15], [32, 2])]
    check(sorted(v["span"] for v in vias) == [[1, 15], [32, 2]]
          and all(v["net"] == "LED_X" and math.isclose(v["radius"], .0508) for v in vias),
          "expected two 0.1016 mm laser vias")
    return vias


def refine_laser(lines, m, diameter_cells=4):
    # Nest the local mesh in the existing fine mesh, leaving z and both ports fixed.
    check(diameter_cells in (2, 4), "unsupported laser subdivision")
    axes = [set(axis) for axis in lines]
    for via in laser_vias(m):
        for i, c in enumerate(via["xy"]):
            check(c in axes[i], "laser center off grid")
            axes[i].update(c + j*via["radius"]/2 for j in range(-2, 3, 4//diameter_cells))
    return [sorted(axis) for axis in axes]


def laser_resolution(lines, m, cs=None, diameter_cells=4):
    """Require the selected diameter in x and y and both axial segments in each via."""
    check(diameter_cells in (2, 4), "unsupported laser subdivision")
    check(math.prod(map(len, lines)) <= 650000 and min(min(np.diff(x)) for x in lines) >= .0254-1e-12,
          "laser mesh outside budget")
    resolved = []
    for via in laser_vias(m):
        bounds = [(c-via["radius"], c+via["radius"]) for c in via["xy"]]
        bounds.append(sorted(m["z"][k] for k in via["span"]))
        axes = []
        for axis, (a, b), cells in zip(lines, bounds, (diameter_cells, diameter_cells, 2), strict=True):
            local = [q for q in axis if a-1e-10 <= q <= b+1e-10]
            check(len(local) == cells+1 and np.allclose(local, np.linspace(a, b, cells+1), rtol=0, atol=1e-10),
                  "unresolved laser diameter or depth")
            axes.append(local)
        x, y, z = axes
        if cs is not None:
            # Exclude points on the cylinder wall from the interior metal check.
            for a in x[1:-1]:
                for b in y[1:-1]:
                    for lo, hi in zip(z, z[1:]):
                        prop = cs.GetPropertyByCoordPriority([a, b, (lo+hi)/2])
                        check(prop and prop.GetName() == "LED_X", "missing laser metal")
        resolved.append(dict(span=via["span"], diameterCellsXY=[len(x)-1, len(y)-1], axialCells=len(z)-1,
                             pitchMm=[float(np.max(np.diff(axis))) for axis in axes]))
    return resolved


def geometry(cs, m, fine, laser=False, diameter_cells=4):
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
    if laser:
        check(fine, "laser refinement requires fine mesh")
        lines = refine_laser(lines, m, diameter_cells)
        for i, axis in enumerate(lines):
            grid.SetLines(i, axis)
    check(not cs.Update(), "invalid CSXCAD")
    if laser:
        laser_resolution([grid.GetLines(i) for i in range(3)], m, cs, diameter_cells)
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


def setup(m, fine, drive, laser, bipolar=False, diameter_cells=4):
    from CSXCAD import ContinuousStructure
    from openEMS import openEMS

    check(diameter_cells == 4 or (diameter_cells == 2 and fine and laser and bipolar), "invalid laser control")
    cs = ContinuousStructure()
    sim = openEMS(NrTS=LASER_STEPS if laser else STEPS, EndCriteria=1e-8, OverSampling=60)
    sim.SetCSX(cs)
    if bipolar:
        sim.SetCustomExcite(BIPOLAR_EXPR, BIPOLAR_HZ, BIPOLAR_HZ)
        level = "laser" if laser else "fine" if fine else "coarse"
        sim.SetNumberOfTimeSteps(INTERMEDIATE_STEPS if diameter_cells == 2 else BIPOLAR_STEPS[level])
    else:
        sim.SetGaussExcite(CENTER, CUTOFF)
    sim.SetBoundaryCond(["MUR"]*6)
    size = geometry(cs, m, fine, laser, diameter_cells)
    ports = []
    for i, p in enumerate(m["pads"]):
        x, y = p["x"], p["y"]
        start = [x, y, m["z"][[16, 31][i]]]
        stop = [x, y, m["z"][p["layer"]]]
        ports.append(sim.AddLumpedPort(i+1, 50, start, stop, "z", excite=int(i == drive), priority=5))
    return sim, ports, size


def solve(m, out, fine, drive, laser=False, bipolar=False, diameter_cells=4):
    out.mkdir()
    sim, _, size = setup(m, fine, drive, laser, bipolar, diameter_cells)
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


def check_timestep(log, size, dt):
    # A reused openEMS process can retain std::fixed and print every timestep as 0.00 s.
    # Reconstruct both Nyquist quantities from the full precision statistics instead.
    nyquist = math.floor(.5/(CENTER+CUTOFF)/dt)
    check(nyquist > 0, "invalid Nyquist step")
    hz = math.floor(.5/nyquist/dt)
    prefix = f"FDTD simulation size: {'x'.join(map(str, size))} --> {math.prod(size)}"
    check(any(f"{prefix}{suffix} FDTD cells" in log
              and f"FDTD timestep is: {dt:{fmt}} s; Nyquist rate: {nyquist} timesteps @{hz:{fmt}} Hz" in log
              for suffix, fmt in (("", ".6g"), (".00", ".2f"))), "inconsistent grid or Nyquist sampling")


def bipolar_stop(doc, log, dt, steps, limit, cells, seconds):
    # In 305df56 RunFDTD prints the explicit end-criteria line only for Type 0.
    # With exact_endcriteria and Type 10, infer a clean early stop only on its check schedule.
    period = math.floor(.5/BIPOLAR_HZ/dt)
    check(period > 0 and 0 < steps <= limit and "openEMS 64bit -- version 305df56" in log
          and float(doc.find("FDTD").get("endCriteria")) == 1e-8
          and f"Exact-endcriteria: evaluating the end criteria every {period} timestep(s)" in log
          and f"Time for {int(steps)} iterations with {int(cells)}.00 cells : {seconds:.2f} sec" in log
          and not re.search(r"abort|interrupt|\bnan\b|RunFDTD:", log, re.I)
          and (steps == limit or steps % period == 0), "unverified bipolar stop")
    return steps < limit


def recorded_samples(root, m, drive, laser=False, audit=False, bipolar=False):
    log = (root/"solver.log").read_text()
    check(not re.search(r"unused primitive|fallback to PEC|\berror\b|aborting simulation", log, re.I),
          "geometry or solver error")
    stats = (root/"openEMS_stats.txt").read_text().splitlines()
    cells, dt, steps, elapsed, seconds = [float(r.split()[0]) for r in stats[:5]]
    doc = ElementTree.parse(root/"geometry.xml")
    check_ground(doc, m)
    size = [int(doc.find(f".//{axis}Lines").get("Qty")) for axis in "XYZ"]
    level = root.name.split("-")[0]
    if level == "intermediate":
        check(laser and bipolar, "invalid intermediate drive")
        limit = INTERMEDIATE_STEPS
    else:
        limit = BIPOLAR_STEPS[level] if bipolar else LASER_STEPS if laser else STEPS
    check(math.prod(size) == cells and 0 < dt < 1e-9 and steps.is_integer() and 0 < steps <= limit,
          "inconsistent mesh")
    extra = {}
    if laser or audit:
        lines = [[float(x) for x in doc.find(f".//{axis}Lines").text.split(",")] for axis in "XYZ"]
        check_timestep(log, size, dt)
        check(list(map(len, lines)) == size and math.isclose(elapsed, steps*dt)
              and math.isfinite(seconds) and seconds > 0 and int(doc.find("FDTD").get("NumberOfTimesteps")) == limit
              and f"Max. number of timesteps: {limit} (" in log,
              "inconsistent recorded grid or time")
    if laser:
        extra["laserVias"] = laser_resolution(lines, m, diameter_cells=2 if level == "intermediate" else 4)
    pulse = doc.find("./FDTD/Excitation")
    source, = doc.findall(".//Properties/Excitation")
    check(source.get("Name") == f"port_excite_{drive+1}", "incorrect drive")
    length = re.search(r"Excitation signal length is: (\d+) timesteps", log)
    if bipolar:
        check(pulse.get("Type") == "10" and pulse.get("Function") == BIPOLAR_EXPR
              and float(pulse.get("f0")) == BIPOLAR_HZ, "unexpected bipolar pulse")
        # openEMS writes the custom source through the step limit, even on early termination.
        duration = 12/2.5e9
        check(length and int(length[1]) == limit, "incomplete bipolar excitation")
    else:
        duration = 9 / (math.pi*CUTOFF)
        check(float(pulse.get("f0")) == CENTER and float(pulse.get("fc")) == CUTOFF, "unexpected pulse")
        check(length and int(length[1]) == math.ceil(duration/dt) and steps*dt > duration,
              "incomplete Gaussian excitation")
    if laser or audit or bipolar:
        check_pulse(root, dt, int(length[1]), bipolar)
    if bipolar:
        stopped = bipolar_stop(doc, log, dt, steps, limit, cells, seconds)
        extra["stopEvidence"] = "scheduledEarlyExit" if stopped else "stepLimit"
    else:
        if laser or audit:
            check(re.search(r"end-criteria of -80(?:\.00)?dB", log), "missing stop criterion")
        stopped = re.search(r"RunFDTD: end-criteria of -80(?:\.00)?dB reached after (\d+) timesteps", log)
        check(steps == (int(stopped[1]) if stopped else limit), "unknown stop")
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
            if laser or audit:
                indices = re.findall(r"-> \[(\d+),(\d+),(\d+)\]", text)
                check(len(indices) == 2, "missing probe indices")
                for index, point in zip(indices, [start, stop], strict=True):
                    check(all(int(j) < len(axis) for axis, j in zip(lines, index, strict=True)), "probe index outside grid")
                    coords = [axis[int(j)] for axis, j in zip(lines, index, strict=True)]
                    check(np.allclose(coords, point, rtol=5e-6, atol=0), "probe displaced from grid")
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
                  and (not bipolar or t[int(.8*len(t))-1] >= duration)
                  and np.isfinite(v).all() and max(abs(v)) > 0
                  and np.allclose(t, (np.arange(len(t))*stride + shift)*dt, rtol=1e-8, atol=0),
                  "incomplete or invalid port sampling")
            readings.append((t, v))
            tail.append(float(max(abs(v[-len(v)//10:]))/max(abs(v))))
    return readings, dict(size=size, cells=int(cells), timestepS=dt, steps=int(steps), seconds=seconds,
                          excitationSteps=int(length[1]), durationS=steps*dt, energyDecayed=bool(stopped),
                          maxTailRatio=max(tail), sampleStride=stride, **extra)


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


def check_pulse(root, dt, steps, bipolar=False):
    """Compare both raw excitation arrays with the specified staggered source."""
    for name, shift in (("et", 0), ("ht", .5)):
        t, v = np.loadtxt(root/name).T
        expected = (np.arange(steps)+shift)*dt
        if bipolar:
            u = 2.5e9*expected-6
            signal = u*np.exp(-u**2)
            check(abs(v.sum()) <= 1e-6*abs(v).sum(), "unbalanced bipolar pulse")
        else:
            centered = expected-9/(2*np.pi*CUTOFF)
            signal = np.cos(2*np.pi*CENTER*centered)*np.exp(-(2*np.pi*CUTOFF*centered/3)**2)
            signal[0] = 0
        # These two arrays are serialized with six significant digits.
        check(t.shape == signal.shape and np.allclose(t, expected, rtol=5e-6, atol=0)
              and np.allclose(v, signal, rtol=5.1e-6, atol=1e-12),
              "invalid recorded bipolar pulse" if bipolar else "invalid recorded Gaussian pulse")


def audit_network(root, m, name, stats, s, bipolar=False):
    """Rebuild the entire solver input and compare native and independent port transforms."""
    columns = []
    with tempfile.TemporaryDirectory() as temp:
        xml = Path(temp)/"expected.xml"
        for i, drive in enumerate(stats):
            folder = root/f"{name}-{i+1}"
            sim, ports, size = setup(m, name != "coarse", i, name in ("laser", "intermediate"), bipolar,
                                     2 if name == "intermediate" else 4)
            check(drive["size"] == size, "recorded mesh dimensions")
            sim.Write2XML(str(xml))
            expected, actual = [ElementTree.canonicalize(from_file=p, exclude_tags={"FillColor", "EdgeColor"})
                                for p in (xml, folder/"geometry.xml")]
            check(actual == expected, "recorded solver model or grid mismatch")
            for port in ports:
                port.CalcPort(str(folder), FREQ)
            columns.append([[p.uf_inc for p in ports], [p.uf_ref for p in ports]])
    native, _ = scattering(*np.asarray(columns).transpose(1, 3, 2, 0))
    delta = abs(native-s).max()
    check(delta < 1e-12, "port reconstruction mismatch")
    return delta


def read_network(root, m, name, audit, bipolar=False):
    laser = name in ("laser", "intermediate")
    waves, stats = zip(*(recorded_samples(root/f"{name}-{i+1}", m, i, laser, audit, bipolar)
                         for i in range(2)), strict=True)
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
    return dict(drives=stats, samples=rows), s, waves


def network(root, m, name):
    return read_network(root, m, name, audit=False)[:2]


def truncate_network(drives, end, *, bipolar=False):
    """Keep the staggered samples up to the common cutoff, without interpolation."""
    check(math.isfinite(end) and end > 0, "invalid cutoff")
    cropped = []
    for drive in drives:
        series = []
        for t, v in drive:
            n = np.searchsorted(t, end, side="right")
            check(n >= 2 and t[-1] >= end and (not bipolar or t[n-1] >= 12/2.5e9), "short common window")
            series.append((t[:n], v[:n]))
        cropped.append(series)
    return transform(cropped, 1.)[0]


def phase_delay_ps(matrix):
    from route_agent.integrations.lceda import patch_search

    check(matrix.shape == (len(FREQ), 2, 2) and np.isfinite(matrix).all()
          and np.all(matrix[:, 0, 1] != 0), "invalid two-port spectrum")
    samples = [dict(frequencyHz=float(f), s21=[float(z.real), float(z.imag)])
               for f, z in zip(FREQ, matrix[:, 1, 0], strict=True)]
    return patch_search._phase_delay(samples)[1]


def matched_window(*meshes):
    """Compare all three meshes through the shortest probe record, without interpolation."""
    end = min(t[-1] for mesh in meshes for drive in mesh for t, _ in drive)
    coarse, fine, laser = (truncate_network(mesh, end) for mesh in meshes)
    return dict(cutoffS=end, coarseToFineDelta=abs(fine-coarse).max(), laserDelta=abs(laser-fine).max())


def raw_hashes(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.glob("*/*")) if p.is_file()}


def run_drive(m, root, name, drive, bipolar=False):
    folder = root/f"{name}-{drive+1}"
    solve(m, folder, name != "coarse", drive, name in ("laser", "intermediate"), bipolar,
          2 if name == "intermediate" else 4)
    # Freeze each completed drive before the worker starts the next level.
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.iterdir()) if p.is_file()}


def analyze(root, m, laser, audit=False, bipolar=False):
    coarse, s0, w0 = read_network(root, m, "coarse", laser or audit, bipolar)
    fine, s1, w1 = read_network(root, m, "fine", laser or audit, bipolar)
    check(coarse["drives"][0]["cells"] < fine["drives"][0]["cells"], "no mesh refinement")
    levels = dict(coarse=coarse, fine=fine)
    matrices = [s0, s1]
    mesh_delta = abs(s1-s0).max()
    if laser:
        local, s2, w2 = read_network(root, m, "laser", True, bipolar)
        for d1, d2 in zip(fine["drives"], local["drives"], strict=True):
            # The two bipolar step limits span 20.63 and 20.47 ns. Both the full runs
            # and scheduled early exits are compared again at the common cutoff below.
            check(d2["cells"] > d1["cells"] and (d2["durationS"] >= d1["durationS"]
                  or bipolar and d2["stopEvidence"] in ("scheduledEarlyExit", "stepLimit")),
                  "laser refinement or analysis window insufficient")
        levels["laser"] = local
        matrices.append(s2)
    results = [r for level in levels.values() for r in level["samples"]]
    diagnostics = {k: max(r[k] for r in results) for k in ("windowDelta", "maxSingularValue", "reciprocityResidual")}
    diagnostics.update(meshDelta=mesh_delta, minIncidentRatio=min(r["incidentRatio"] for r in results),
                       sampledPassive=bool(diagnostics["maxSingularValue"] <= 1),
                       energyDecayed=all(d["energyDecayed"] for level in levels.values() for d in level["drives"]))
    if laser or audit:
        native_diffs = {name: audit_network(root, m, name, levels[name]["drives"], s, bipolar)
                        for name, s in zip(levels, matrices, strict=True)}
    if laser:
        local_delta = abs(s2-s1).max()
        diagnostics.update(coarseToFineDelta=mesh_delta, laserDelta=local_delta, meshDelta=max(mesh_delta, local_delta),
                           matchedWindow=matched_window(w0, w1, w2), maxCalcPortDiff=native_diffs,
                           decreasingDelta=bool(local_delta < mesh_delta), convergenceEstablished=False)
    return levels, diagnostics


def reuse_sweeps(root, m, args):
    """Copy only the two pinned mesh levels for this exact model into the new run."""
    path, digest = args.reuse_sweeps
    source = Path(path).parent
    old = pinned(Path(path), digest)
    check(args.laser and old["status"] == "HOLD" and old["productAcceptance"] is None
          and old["refinements"] == 1 and "laser" not in old and old["maxSteps"] == STEPS
          and old["inputDigest"] == m["inputDigest"] and re.fullmatch("[0-9a-f]{64}", old["reportSha256"])
          and (source/"model.json").read_bytes() == json.dumps(m, indent=2).encode(), "incompatible two-level study")
    if old["reportSha256"] != args.report_sha256 or old["repairSha256"] != args.repair_sha256:
        check(args.repair and args.repair_sha256 and re.fullmatch(
            "[0-9a-f]{64}", pinned(args.repair, args.repair_sha256).get("readbackSha256") or ""),
            "replacement repair requires independent readback")
    expected = {f"{level}-{i}/{file}" for level in ("coarse", "fine") for i in (1, 2) for file in RAW_FILES}
    check(set(old["rawSha256"]) == expected, "incomplete two-level raw evidence")
    for key in sorted(expected):
        src, dest = source/key, root/key
        check(not src.parent.is_symlink() and not src.is_symlink() and src.is_file(), "invalid source evidence")
        data = src.read_bytes()
        check(data and hashlib.sha256(data).hexdigest() == old["rawSha256"][key], "stale two-level raw evidence")
        dest.parent.mkdir(exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
    levels, diagnostics = analyze(root, m, False, audit=True)
    check(json.loads(json.dumps(levels)) == {k: old[k] for k in ("coarse", "fine")}
          and diagnostics == old["diagnostics"] and raw_hashes(root) == old["rawSha256"],
          "two-level replay mismatch")
    return old["rawSha256"]


def summarize(root, m, args):
    check(model(*read_inputs(args)) == m and json.loads((root/"model.json").read_bytes()) == json.loads(json.dumps(m)),
          "input changed during simulation")
    laser = getattr(args, "laser", False)
    raw = raw_hashes(root)
    bipolar = getattr(args, "bipolar", False)
    levels, diagnostics = analyze(root, m, laser, bipolar=bipolar)
    repair = pinned(args.repair, args.repair_sha256) if args.repair else {}
    distances = []
    for v in m["vias"][:-1]:
        for layer in (16, 31):
            d = gap(m["strips"], layer, v["xy"])
            crosses = v["span"] == [15, 32]
            distances.append(dict(layer=layer, span=v["span"], projectedCenterToGroundMm=max(0, d),
                                  landClearanceMm=d-v["land"] if crosses else None,
                                  drillClearanceMm=d-v["radius"] if crosses else None))
    check(raw == raw_hashes(root), "raw data changed after simulation")
    record = dict(status="HOLD", productAcceptance=None, inputDigest=m["inputDigest"], rawSha256=raw,
                  reportSha256=args.report_sha256, repairSha256=args.repair_sha256,
                  repairReadbackSha256=repair.get("readbackSha256"), distances=distances,
                  pulseHz=dict(center=CENTER, cutoff=CUTOFF), maxSteps=STEPS, refinements=len(levels)-1,
                  ports=["50 ohm R1.2 to GND 16", "50 ohm D2.1 to GND 31"],
                  assumptions=["LED_X only, PEC strips and solid drills, all lands retained, lossless FR4 Dk 4.5",
                               "Sheet levels use copper centers. Laser via radii remain below the local mesh pitch",
                               "Local FR4 box x=14..24, y=-18..-1 mm. GND strips x=14.4..23.876 mm plus round caps",
                               "One return via. External ground leads, other nets, components and mask omitted",
                               "2 mm air, MUR boundaries. No boundary refinement, de-embedding or measured calibration",
                               "Sij=[real,imag], port j driven. Window sensitivity compares full and first 80 percent",
                               "No error bounds, broadband passivity, causality or product qualification"],
                  **levels, diagnostics=diagnostics)
    if laser:
        record["laserMaxSteps"] = LASER_STEPS
        record["assumptions"][1] = "Sheet levels use copper centers. Laser via diameters span four cells only on the laser mesh"
        if getattr(args, "reuse_sweeps", None):
            record["reusedSummarySha256"] = args.reuse_sweeps[1]
    if bipolar:
        record.update(excitation="bipolar", pulseHz=dict(center=BIPOLAR_HZ, max=BIPOLAR_HZ),
                      maxSteps=BIPOLAR_STEPS["coarse"], fineMaxSteps=BIPOLAR_STEPS["fine"],
                      laserMaxSteps=BIPOLAR_STEPS["laser"])
    with (root/"summary.json").open("x") as stream:
        json.dump(record, stream, indent=2, allow_nan=False)
    print(json.dumps(diagnostics, allow_nan=False))


def control_source(m, args):
    path, digest = args.intermediate
    source = Path(path).parent
    old = pinned(Path(path), digest)
    readback = pinned(args.repair, args.repair_sha256).get("readbackSha256") if args.repair else None
    check(old["status"] == "HOLD" and old["productAcceptance"] is None and old["refinements"] == 2
          and old["excitation"] == "bipolar" and old["inputDigest"] == m["inputDigest"]
          and old["pulseHz"] == dict(center=BIPOLAR_HZ, max=BIPOLAR_HZ)
          and [old[k] for k in ("maxSteps", "fineMaxSteps", "laserMaxSteps")] == list(BIPOLAR_STEPS.values())
          and old["reportSha256"] == args.report_sha256 and old["repairSha256"] == args.repair_sha256
          and re.fullmatch("[0-9a-f]{64}", readback or "") and old["repairReadbackSha256"] == readback
          and (source/"model.json").read_bytes() == json.dumps(m, indent=2).encode(),
          "expected a bipolar study of the same reopened repair")
    expected = {f"{k}-{i}/{file}" for k in BIPOLAR_STEPS for i in (1, 2) for file in RAW_FILES}
    check(old["rawSha256"].keys() == expected and old["rawSha256"] == raw_hashes(source),
          "incomplete or changed source drives")
    return source, old


def control_grid(root, name):
    doc = ElementTree.parse(root/f"{name}-1"/"geometry.xml")
    axes = [set(map(float, doc.find(f".//{axis}Lines").text.split(","))) for axis in "XYZ"]
    probes = [re.findall(r"coordinates: \(([^)]+)\) m", (root/f"{name}-{i}"/file).read_text())
              for i in (1, 2) for file in RAW_FILES if file.startswith("port_")]
    check(all(len(p) == 2 for p in probes) and probes[:4] == probes[4:], "inconsistent drive probes")
    return axes, probes


def control_deltas(matrices):
    delays = {k: phase_delay_ps(s) for k, s in matrices.items()}
    changes = {}
    for left, right in (("fine", "intermediate"), ("intermediate", "laser"), ("fine", "laser")):
        ds = abs(matrices[right]-matrices[left])
        dt = abs(delays[right]-delays[left])
        f, i, j = np.unravel_index(ds.argmax(), ds.shape)
        changes[f"{left}-{right}"] = dict(maxComplexDelta=ds.max(), element=f"s{i+1}{j+1}", frequencyHz=FREQ[f],
                                          maxDelayDeltaPs=dt.max(), delayFrequencyHz=FREQ[dt.argmax()])
    return dict(delaysPs={k: v.tolist() for k, v in delays.items()}, changes=changes,
                maxSingularValue=max(np.linalg.svd(s, compute_uv=False).max() for s in matrices.values()))


def summarize_control(root, m, args, raw):
    """Compare nested transverse meshes on the same repaired board and bipolar excitation."""
    source, old = control_source(m, args)
    expected = {f"intermediate-{i}/{file}" for i in (1, 2) for file in RAW_FILES}
    check(raw.keys() == expected and raw == raw_hashes(root), "incomplete or changed intermediate drives")
    levels, matrices, waves, native = {}, {}, {}, {}
    previous = None
    for name, folder in (("fine", source), ("intermediate", root), ("laser", source)):
        level, s, drives = read_network(folder, m, name, True, True)
        if name != "intermediate":
            check(json.loads(json.dumps(level)) == old[name], "source replay mismatch")
        native[name] = audit_network(folder, m, name, level["drives"], s, True)
        axes, probes = control_grid(folder, name)
        if previous:
            (x, y, z), points = previous
            check(x < axes[0] and y < axes[1] and z == axes[2] and points == probes, "changed grid or probes")
        previous = axes, probes
        levels[name], matrices[name], waves[name] = level, s, drives
    end = min(t[-1] for mesh in waves.values() for drive in mesh for t, _ in drive)
    common = {k: truncate_network(w, end, bipolar=True) for k, w in waves.items()}
    record = dict(status="HOLD", productAcceptance=None, convergenceEstablished=False, inputDigest=m["inputDigest"],
                  sourceSummarySha256=args.intermediate[1], repairReadbackSha256=old["repairReadbackSha256"],
                  rawSha256=raw, excitation="bipolar", intermediateMaxSteps=INTERMEDIATE_STEPS,
                  intermediate=levels["intermediate"], maxCalcPortDiff=native,
                  energyDecayed=all(d["energyDecayed"] for level in levels.values() for d in level["drives"]),
                  full=control_deltas(matrices), common=dict(cutoffS=end, **control_deltas(common)))
    check(model(*read_inputs(args)) == m and (root/"model.json").read_bytes() == json.dumps(m, indent=2).encode()
          and control_source(m, args)[1] == old and raw == raw_hashes(root), "control inputs changed")
    with (root/"control.json").open("x") as stream:
        json.dump(record, stream, indent=2, allow_nan=False)
    print(json.dumps(record["common"]["changes"], allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "report", "out", "geometry", "repair"):
        parser.add_argument("--"+key, type=Path, required=key in ("run", "report", "out"))
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--repair-sha256")
    parser.add_argument("--laser", action="store_true", help="Add a third mesh with four cells across each 0.1016 mm laser drill")
    parser.add_argument("--bipolar", action="store_true", help="Repeat all three meshes with a zero-area derivative pulse")
    parser.add_argument("--reuse-sweeps", nargs=2, metavar=("SUMMARY", "SHA256"),
                        help="With --laser, replay a pinned two-level study and solve only the laser mesh")
    parser.add_argument("--intermediate", nargs=2, metavar=("SUMMARY", "SHA256"),
                        help="Add a two-cell control to a pinned bipolar study of a reopened repair")
    args = parser.parse_args()
    if args.intermediate and (args.laser or args.bipolar or args.reuse_sweeps):
        parser.error("--intermediate is a separate bipolar control")
    if args.bipolar and (not args.laser or args.reuse_sweeps):
        parser.error("--bipolar requires --laser and fresh drives")
    if args.reuse_sweeps and not args.laser:
        parser.error("--reuse-sweeps requires --laser")
    m = model(*read_inputs(args))
    if args.intermediate:
        control_source(m, args)
    out = args.out.resolve()
    out.mkdir()
    (out/"model.json").write_text(json.dumps(m, indent=2))
    levels = ("coarse", "fine", "laser") if args.laser else ("coarse", "fine")
    raw = {}
    if args.reuse_sweeps:
        raw = reuse_sweeps(out, m, args)
        levels = ("laser",)
    if args.intermediate:
        levels = ("intermediate",)
        args.bipolar = True
    with ProcessPoolExecutor(max_workers=2 if args.laser or args.intermediate else 4) as pool:
        runs = [pool.submit(run_drive, m, out, name, drive, args.bipolar) for name in levels for drive in range(2)]
        for task in runs:
            raw.update(task.result())
    check(raw == raw_hashes(out), "raw data changed after simulation")
    if args.intermediate:
        summarize_control(out, m, args, raw)
    else:
        summarize(out, m, args)


if __name__ == "__main__":
    main()
