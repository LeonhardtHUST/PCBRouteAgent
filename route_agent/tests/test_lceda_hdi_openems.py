"""CPU controls for two-drive recovery, probe integrity and the HDI repair boundary."""
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree

import numpy as np

from scripts import lceda_hdi_openems as hdi


def ground_xml(m):
    root = ElementTree.fromstring('<Properties><Metal Name="GND"><Primitives/></Metal></Properties>')
    for layer, points in hdi.ground_strips(m):
        polygon = ElementTree.SubElement(root.find(".//Primitives"), "Polygon", NormDir="2", Priority="10",
                                        Elevation=str(m["z"][layer]), QtyVertices=str(len(points[0])))
        for x, y in zip(*points, strict=True):
            ElementTree.SubElement(polygon, "Vertex", X1=f"{x:.6e}", X2=f"{y:.6e}")
    return ElementTree.tostring(root, encoding="unicode")


class Waves(unittest.TestCase):
    def test_bipolar_source_checks_balance_shape_and_sampling(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dt, n = 1e-11, 600
        for field, offset in (("et", 0), ("ht", .5)):
            t = (np.arange(n)+offset)*dt
            u = (t-2.4e-9)/4e-10
            v = u*np.exp(-u*u)
            np.savetxt(root/field, np.column_stack([t, v]), fmt="%.6g")
        hdi.check_pulse(root, dt, n, True)
        for wrong in (v+.01, -v, v[:-1]):
            np.savetxt(root/"ht", np.column_stack([t[:len(wrong)], wrong]))
            with self.assertRaisesRegex(ValueError, "bipolar pulse"):
                hdi.check_pulse(root, dt, n, True)

    def test_custom_stop_needs_version_grid_schedule_and_normal_exit(self):
        doc = ElementTree.fromstring('<openEMS><FDTD endCriteria="1e-8"/></openEMS>')
        prefix = ("openEMS 64bit -- version 305df56\n"
                  "Exact-endcriteria: evaluating the end criteria every 1541 timestep(s)\n")

        def check(steps, start=prefix):
            log = start + f"Time for {steps} iterations with 183150.00 cells : 193.55 sec\n"
            return hdi.bipolar_stop(doc, log, 1.706869252128862e-13, steps, 120000, 183150, 193.552)

        self.assertTrue(check(61640))
        self.assertFalse(check(120000))
        for n, header in ((61641, prefix), (61640, prefix+"aborting simulation"), (61640, ""),
                          (61640, prefix.replace("1541", "1542")), (61640, prefix.replace("305df56", "unknown"))):
            with self.assertRaisesRegex(ValueError, "unverified bipolar stop"):
                check(n, header)
        doc.find("FDTD").set("endCriteria", "1e-3")
        with self.assertRaisesRegex(ValueError, "unverified bipolar stop"):
            check(61640)

    def test_complex_two_port_with_unequal_coupled_drives(self):
        incident = np.tile([[1j, .1], [.03, .8]], (len(hdi.FREQ), 1, 1))
        expected = np.tile([[.01, .7j], [-.81j, .1]], (len(hdi.FREQ), 1, 1))
        actual, ratio = hdi.scattering(incident, expected @ incident)
        np.testing.assert_allclose(actual, expected, atol=1e-14)
        np.testing.assert_allclose(ratio, 1)

    def test_weak_nonfinite_or_duplicate_drives(self):
        for value, reason in ((0, "vanishing"), (.01, "weak"), (np.nan, "invalid"), (np.inf, "invalid")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, reason):
                wave = np.tile(np.eye(2), (len(hdi.FREQ), 1, 1))
                wave[-1, 1, 1] = value
                hdi.scattering(wave, wave)
        wave = np.ones((len(hdi.FREQ), 2, 2))
        with self.assertRaisesRegex(ValueError, "nonisolated"):
            hdi.scattering(wave, wave)

    def test_staggered_sampling_of_a_matched_through(self):
        t = np.arange(800)*5e-12
        u = np.exp(-((t-1e-9)/1e-10)**2)
        current_time = t+2e-13
        current = np.exp(-((current_time-1e-9)/1e-10)**2)/50
        a, b = [(t, u), (current_time, current)], [(t, u), (current_time, -current)]
        s, _ = hdi.transform([a+b, b+a], 1)
        np.testing.assert_allclose(s, np.tile([[0, 1], [1, 0]], (len(hdi.FREQ), 1, 1)), atol=1e-12)
        short = [(x[:600], y[:600]) for x, y in a+b]
        matched = hdi.matched_window([a+b, b+a], [short, short[2:]+short[:2]], [a+b, b+a])
        self.assertEqual(matched["cutoffS"], t[599])
        self.assertEqual(matched["coarseToFineDelta"], 0)
        self.assertEqual(matched["laserDelta"], 0)
        with self.assertRaisesRegex(ValueError, "short"):
            hdi.transform([a+b, b+a], .5)

    def test_chopped_pulse_swapped_probe_and_incomplete_traces(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        model = dict(pads=[dict(x=1, y=-1, layer=1), dict(x=2, y=-1, layer=2)],
                     z={1: 0, 16: -1, 31: -2, 2: -3}, vias=[],
                     strips=[dict(layer=31, ends=[[15, -5], [21, -5]], width=.6)])
        dt = 1e-13
        steps = math.ceil(9/(math.pi*hdi.CUTOFF*dt))
        (root/"openEMS_stats.txt").write_text(f"125\n{dt}\n{hdi.STEPS}\n0\n1\n")
        (root/"geometry.xml").write_text(f"""
<openEMS>
<FDTD><Excitation f0="{hdi.CENTER}" fc="{hdi.CUTOFF}"/></FDTD>
<XLines Qty="5"/><YLines Qty="5"/><ZLines Qty="5"/>
{ground_xml(model)}<Properties><Excitation Name="port_excite_1"/></Properties>
</openEMS>""")
        for i, z in enumerate(((-1, 0), (-2, -3)), 1):
            for kind, shift in (("ut", 0), ("it", .5)):
                header = "\n".join(f"% coordinates: ({i/1000},-0.001,{h/1000}) m" for h in z)
                if kind == "it":
                    header = "\n".join(f"% coordinates: ({x/1000},{y/1000},{sum(z)/2000}) m"
                                       for x, y in ((i-.1, -1.1), (i, -1)))
                np.savetxt(root/f"port_{kind}_{i}", np.column_stack(((np.arange(641)*100+shift)*dt, np.ones(641))),
                           header=header, comments="")
        log = root/"solver.log"
        log.write_text(f"Excitation signal length is: {steps} timesteps")
        _, stats = hdi.recorded_samples(root, model, 0)
        self.assertFalse(stats["energyDecayed"])
        self.assertEqual(stats["maxTailRatio"], 1.)
        with self.assertRaisesRegex(ValueError, "drive"):
            hdi.recorded_samples(root, model, 1)
        model["z"][16] = 0
        with self.assertRaisesRegex(ValueError, "coordinates"):
            hdi.recorded_samples(root, model, 0)
        model["z"][16] = -1
        current = root/"port_it_2"
        raw = current.read_text()
        current.write_text((root/"port_it_1").read_text())
        with self.assertRaisesRegex(ValueError, "current probe"):
            hdi.recorded_samples(root, model, 0)
        current.write_text(raw.replace("-0.0025", "-0.0045"))
        with self.assertRaisesRegex(ValueError, "current probe"):
            hdi.recorded_samples(root, model, 0)
        current.write_text("\n".join(raw.splitlines()[:-1]))
        with self.assertRaisesRegex(ValueError, "sampling"):
            hdi.recorded_samples(root, model, 0)
        log.write_text(f"Excitation signal length is: {steps-1} timesteps")
        with self.assertRaisesRegex(ValueError, "incomplete Gaussian"):
            hdi.recorded_samples(root, model, 0)


class Laser(unittest.TestCase):
    def setUp(self):
        self.model = dict(z={1: 0, 15: -.1, 32: -1, 2: -1.1},
                          vias=[dict(span=[1, 15], net="LED_X", radius=.0508, xy=[1, 3]),
                                dict(span=[32, 2], net="LED_X", radius=.0508, xy=[2, 4])])
        self.fine = [[0, 1, 2, 3], [2, 3, 4, 5], [-1.1, -1.05, -1, -.1, -.05, 0]]

    def test_intermediate_mesh_adds_walls_without_moving_axial_samples(self):
        middle = hdi.refine_laser(self.fine, self.model, 2)
        local = hdi.refine_laser(self.fine, self.model)
        for i in range(2):
            self.assertTrue(set(self.fine[i]) < set(middle[i]) < set(local[i]))
            self.assertEqual(len(middle[i]), len(self.fine[i])+4)
        self.assertEqual(middle[2], self.fine[2])
        for via in hdi.laser_resolution(middle, self.model, diameter_cells=2):
            self.assertEqual(via["diameterCellsXY"], [2, 2])
            np.testing.assert_allclose(via["pitchMm"], [.0508, .0508, .05])
        with self.assertRaisesRegex(ValueError, "diameter or depth"):
            hdi.laser_resolution(middle, self.model)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            hdi.refine_laser(self.fine, self.model, 3)

    def test_control_detects_phase_only_change_and_rejects_invalid_spectra(self):
        spectra = {}
        for name, delay in (("fine", 125), ("intermediate", 126), ("laser", 124)):
            s = np.zeros((10, 2, 2), dtype=complex)
            s[:, 0, 1] = s[:, 1, 0] = .9*np.exp(-2j*np.pi*hdi.FREQ*delay*1e-12)
            spectra[name] = s
        changes = hdi.control_deltas(spectra)["changes"]
        self.assertAlmostEqual(changes["fine-intermediate"]["maxDelayDeltaPs"], 1.)
        self.assertAlmostEqual(changes["intermediate-laser"]["maxDelayDeltaPs"], 2.)
        self.assertGreater(changes["intermediate-laser"]["maxComplexDelta"], .01)
        s[0, 0, 1] = 0
        with self.assertRaisesRegex(ValueError, "two-port spectrum"):
            hdi.control_deltas(spectra)

    def test_control_requires_exact_reopened_source_and_all_drives(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        model = dict(inputDigest="a"*64)
        (root/"model.json").write_text(json.dumps(model, indent=2))
        repair = root/"repair.json"
        repair.write_text(json.dumps(dict(readbackSha256="d"*64)))
        args = SimpleNamespace(repair=repair, repair_sha256=hashlib.sha256(repair.read_bytes()).hexdigest(),
                               report_sha256="b"*64)
        for k in hdi.BIPOLAR_STEPS:
            for i in (1, 2):
                folder = root/f"{k}-{i}"
                folder.mkdir()
                for file in hdi.RAW_FILES:
                    (folder/file).write_text(file)
        old = dict(status="HOLD", productAcceptance=None, refinements=2, excitation="bipolar",
                   pulseHz=dict(center=1.9e9, max=1.9e9), maxSteps=120000, fineMaxSteps=180000, laserMaxSteps=390000,
                   inputDigest=model["inputDigest"], reportSha256=args.report_sha256, repairSha256=args.repair_sha256,
                   repairReadbackSha256="d"*64, rawSha256=hdi.raw_hashes(root))
        summary = root/"summary.json"
        summary.write_text(json.dumps(old))
        args.intermediate = [summary, hashlib.sha256(summary.read_bytes()).hexdigest()]
        self.assertEqual(hdi.control_source(model, args), (root, old))
        with self.assertRaisesRegex(ValueError, "changed intermediate drives"):
            hdi.summarize_control(root, model, args, {})
        with self.assertRaisesRegex(ValueError, "same reopened repair"):
            hdi.control_source(model, SimpleNamespace(**dict(vars(args), report_sha256="c"*64)))
        (root/"fine-1/et").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed source"):
            hdi.control_source(model, args)

    def test_intermediate_must_preserve_probe_positions_and_z(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        raw = {f"intermediate-{i}/{file}": "a"*64 for i in (1, 2) for file in hdi.RAW_FILES}
        level = dict(drives=[])
        fine = ([{1}, {2}, {3}], ["fixed"])
        for z, probe in (({3, 4}, "fixed"), ({3}, "moved")):
            middle = ([{1, 2}, {2, 3}, z], [probe])
            with (patch.object(hdi, "control_source", return_value=(root, dict(fine=level))),
                  patch.object(hdi, "raw_hashes", return_value=raw),
                  patch.object(hdi, "read_network", return_value=(level, None, None)),
                  patch.object(hdi, "audit_network", return_value=0.),
                  patch.object(hdi, "control_grid", side_effect=[fine, middle]),
                  self.assertRaisesRegex(ValueError, "changed grid or probes")):
                hdi.summarize_control(root, self.model, None, raw)

    def test_nested_radial_grid_and_axial_metal(self):
        lines = hdi.refine_laser(self.fine, self.model)
        self.assertEqual(lines[2], self.fine[2])
        for axis, old in zip(lines[:2], self.fine[:2], strict=True):
            self.assertEqual(len(axis), len(old)+8)
            self.assertTrue(set(old).issubset(axis))
        visited = set()

        def metal(point):
            visited.add(tuple(point))
            return SimpleNamespace(GetName=lambda: "LED_X")

        cs = SimpleNamespace(GetPropertyByCoordPriority=metal)
        result = hdi.laser_resolution(lines, self.model, cs)
        self.assertEqual(len(visited), 36)
        for via in result:
            self.assertEqual(via["diameterCellsXY"], [4, 4])
            self.assertEqual(via["axialCells"], 2)
            np.testing.assert_allclose(via["pitchMm"], [.0254, .0254, .05])
        cs.GetPropertyByCoordPriority = lambda p: None if p[0] > 2 and p[2] < -1.05 else metal(p)
        with self.assertRaisesRegex(ValueError, "missing laser metal"):
            hdi.laser_resolution(lines, self.model, cs)

    def test_missing_or_shifted_line_and_bad_drill(self):
        for axis, point in ((0, 1.0254), (1, 4.0508), (2, -1.05), (2, -.05)):
            lines = hdi.refine_laser(self.fine, self.model)
            lines[axis].remove(point)
            with self.subTest(axis=axis, point=point), self.assertRaisesRegex(ValueError, "diameter or depth"):
                hdi.laser_resolution(lines, self.model)
        lines = hdi.refine_laser(self.fine, self.model)
        lines[1][lines[1].index(3)] += .001
        with self.assertRaisesRegex(ValueError, "mesh outside budget"):
            hdi.laser_resolution(lines, self.model)
        self.model["vias"][1]["xy"][0] += .01
        with self.assertRaisesRegex(ValueError, "center off grid"):
            hdi.refine_laser(self.fine, self.model)
        self.model["vias"][0]["radius"] = .04
        with self.assertRaisesRegex(ValueError, "laser vias"):
            hdi.refine_laser(self.fine, self.model)

    def test_raw_staggered_excitation_changed_or_cut(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dt = 1e-11
        n = math.ceil(9/(math.pi*hdi.CUTOFF*dt))
        for name, shift in (("et", 0), ("ht", .5)):
            t = (np.arange(n)+shift)*dt
            v = np.cos(2*np.pi*hdi.CENTER*(t-9/(2*np.pi*hdi.CUTOFF)))*np.exp(-(2*np.pi*hdi.CUTOFF*t/3-3)**2)
            v[0] = 0
            np.savetxt(root/name, np.column_stack([t, v]), fmt="%.6g")
        hdi.check_pulse(root, dt, n)
        (root/"ht").write_bytes((root/"et").read_bytes())
        with self.assertRaisesRegex(ValueError, "Gaussian pulse"):
            hdi.check_pulse(root, dt, n)
        with self.assertRaisesRegex(ValueError, "Gaussian pulse"):
            hdi.check_pulse(root, dt, n+1)

    def test_reused_process_fixed_precision_log_requires_exact_nyquist(self):
        dt = 1.146301385796091e-13
        size = [69, 148, 38]
        normal = ("FDTD simulation size: 69x148x38 --> 388056 FDTD cells\n"
                  "FDTD timestep is: 1.1463e-13 s; Nyquist rate: 2295 timesteps @1.90059e+09 Hz")
        fixed = ("FDTD simulation size: 69x148x38 --> 388056.00 FDTD cells\n"
                 "FDTD timestep is: 0.00 s; Nyquist rate: 2295 timesteps @1900590250.00 Hz")
        for log in (normal, fixed):
            hdi.check_timestep(log, size, dt)
        for log in (normal.replace("1.1463e-13", "0.00"), fixed.replace("2295", "2294"),
                    fixed.replace("0250.00", "0251.00"), fixed.replace("388056", "388057")):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "Nyquist"):
                hdi.check_timestep(log, size, dt)

    def test_reuse_requires_pinned_identical_model_raw_files_and_verified_rebinding(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = root/"original"
        source.mkdir()
        model = dict(inputDigest="a"*64)
        baseline = source/"model.json"
        baseline.write_text(json.dumps(model, indent=2))
        for level in ("coarse-1", "coarse-2", "fine-1", "fine-2"):
            folder = source/level
            folder.mkdir()
            for name in ("et", "ht", "geometry.xml", "solver.log", "openEMS_stats.txt", "openEMS_run_stats.txt",
                         "port_ut_1", "port_ut_2", "port_it_1", "port_it_2"):
                (folder/name).write_text(level+name)
        levels = dict(coarse={"cells": 10}, fine={"cells": 20})
        summary = source/"summary.json"
        summary.write_text(json.dumps(dict(model, **levels, status="HOLD", productAcceptance=None, refinements=1,
                                           maxSteps=hdi.STEPS, rawSha256=hdi.raw_hashes(source), reportSha256="b"*64,
                                           repairSha256="c"*64, diagnostics={})))
        args = SimpleNamespace(laser=True, report_sha256="b"*64, repair_sha256="c"*64, repair=None,
                               reuse_sweeps=[summary, hashlib.sha256(summary.read_bytes()).hexdigest()])

        def replay():
            out = Path(self.enterContext(tempfile.TemporaryDirectory()))
            with patch.object(hdi, "analyze", return_value=(levels, {})) as analyze:
                manifest = hdi.reuse_sweeps(out, model, args)
                analyze.assert_called_once_with(out, model, False, audit=True)
            self.assertEqual(manifest, hdi.raw_hashes(source))
            self.assertEqual(manifest, hdi.raw_hashes(out))

        replay()
        args.report_sha256 = "d"*64
        with self.assertRaisesRegex(ValueError, "independent readback"):
            replay()
        args.repair = root/"verified.json"
        args.repair.write_text(json.dumps(dict(readbackSha256="e"*64)))
        args.repair_sha256 = hashlib.sha256(args.repair.read_bytes()).hexdigest()
        replay()
        (source/"fine-1"/"port_it_2").write_bytes(b"changed probe")
        with self.assertRaisesRegex(ValueError, "raw evidence"):
            replay()
        baseline.write_text(json.dumps(model))
        with self.assertRaisesRegex(ValueError, "incompatible two-level"):
            replay()
        args.reuse_sweeps[1] = "0"*64
        with self.assertRaisesRegex(ValueError, "digest"):
            replay()

    def test_third_mesh_cannot_confer_convergence_or_mask_nonpassivity(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = SimpleNamespace(laser=True, report_sha256="a"*64, repair=None, repair_sha256=None)
        model = dict(inputDigest="b"*64, vias=[])
        (root/"model.json").write_text(json.dumps(model))
        levels = []
        for i, value in enumerate((.97, .99, 1.000001)):
            sample = dict(windowDelta=.0001, maxSingularValue=value, reciprocityResidual=0, incidentRatio=.9)
            drive = dict(cells=100+i, durationS=8e-9, energyDecayed=i != 2)
            levels.append((dict(samples=[sample], drives=[drive, drive]), np.eye(2)*value, []))
        with (patch.object(hdi, "read_inputs", return_value=()), patch.object(hdi, "model", return_value=model),
              patch.object(hdi, "read_network", side_effect=levels*3), patch.object(hdi, "matched_window", return_value={}),
              patch.object(hdi, "audit_network", return_value=0.), patch("builtins.print")):
            drive["durationS"] = 7e-9
            with self.assertRaisesRegex(ValueError, "window insufficient"):
                hdi.summarize(root, model, args)
            drive["durationS"] = 8e-9
            with patch.object(hdi, "raw_hashes", side_effect=[{}, {"laser-1/port_ut_1": "c"*64}]), \
                    self.assertRaisesRegex(ValueError, "raw data changed"):
                hdi.summarize(root, model, args)
            hdi.summarize(root, model, args)
        report = json.loads((root/"summary.json").read_bytes())
        self.assertEqual((report["refinements"], report["status"]), (2, "HOLD"))
        diag = report["diagnostics"]
        self.assertTrue(diag["decreasingDelta"])
        self.assertAlmostEqual(diag["meshDelta"], .02)
        self.assertAlmostEqual(diag["laserDelta"], .010001)
        for key in ("sampledPassive", "energyDecayed", "convergenceEstablished"):
            self.assertFalse(diag[key])


class Copper(unittest.TestCase):
    def test_identical_mesh_cannot_substitute_missing_or_shifted_ground(self):
        strip = dict(layer=16, ends=[[15, -6], [21, -6]], width=.6)
        model = dict(strips=[strip], vias=[], z={16: -.3, 31: -1.3})
        doc = ElementTree.fromstring(f"<openEMS>{ground_xml(model)}</openEMS>")
        hdi.check_ground(doc, model)
        model["strips"].append(dict(strip, layer=31))
        with self.assertRaisesRegex(ValueError, "GND polygon count"):
            hdi.check_ground(doc, model)
        model["strips"].pop()
        polygon = doc.find(".//Polygon")
        for node, key, value in ((polygon, "Elevation", "-1.3"), (polygon, "Priority", "20"),
                                 (polygon.find("Vertex"), "X1", "20.999")):
            previous = node.get(key)
            node.set(key, value)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "GND polygon mismatch"):
                hdi.check_ground(doc, model)
            node.set(key, previous)

    def test_stack_landings_return_and_antipad(self):
        stack = []
        for i, layer in enumerate(hdi.ORDER):
            if i:
                stack.append(dict(type="dielectric", thickness_mm=.08, zIndex=2*i-1, permittivity=4.5, lossTangent=0))
            stack.append(dict(type="copper", id=layer, thickness_mm=.02, zIndex=2*i))
        intent = dict(referenceLayers=[16, 31], referenceNet="GND", impedanceOhm=50)
        pads = [dict(layer=i, reference=name, number=number, x=18, y=y, net="LED_X", shape="RECT", rotation=0)
                for i, name, number, y in ((1, "R1", "2", -4), (2, "D2", "1", -15))]
        lines = [dict(layer=layer, net="GND", width=.6, start=dict(x=15, y=y), end=dict(x=21, y=y))
                 for layer in (16, 31) for y in (-4, -6, -15)]
        g = dict(units="mm", stackup=stack, copper_layers=stack[::2], electricalIntent=dict(nets={"LED_X": intent}),
                 pads=pads, lines=lines, vias=[dict(net="GND", x=16, y=-6, drill=.2, diameter=.6)],
                 rules=dict(safe_clearance_mm=.2, hole_clearance_mm=.2))
        plan = dict(unit="mil", lines=[], vias=[])
        spans = [[1, 15], [15, 32], [32, 2]]
        for y, span in zip((7, 9, 11), spans, strict=True):
            plan["vias"].append(dict(net="LED_X", layers=span, x=18/.0254, y=y/.0254, diameter=24, drill=4))
        for layer, start, end, n in ((1, 4, 7, 2), (15, 7, 9, 2), (32, 9, 11, 2), (2, 11, 15, 5)):
            for i in range(n):
                plan["lines"].append(dict(net="LED_X", layer=layer, width=10, x1=18/.0254, x2=18/.0254,
                                          y1=(start+(end-start)*i/n)/.0254, y2=(start+(end-start)*(i+1)/n)/.0254))
        self.assertAlmostEqual(hdi.model(plan, g)["z"][32], -1.81)
        stack[1]["permittivity"] = None
        with self.assertRaisesRegex(ValueError, "stack"):
            hdi.model(plan, g)
        stack[1]["permittivity"] = 4.5
        plan["vias"][0]["x"] += 1
        with self.assertRaisesRegex(ValueError, "landing"):
            hdi.model(plan, g)
        plan["vias"][0]["x"] -= 1
        g["vias"][0]["y"] = -8
        with self.assertRaisesRegex(ValueError, "return"):
            hdi.model(plan, g)
        g["vias"][0]["y"] = -6
        lines.append(dict(layer=31, net="GND", width=.6, start=dict(x=15, y=-9), end=dict(x=21, y=-9)))
        with self.assertRaisesRegex(ValueError, "antipad"):
            hdi.model(plan, g)

    def test_round_ends_and_layer_specific_bridge(self):
        strips = [dict(layer=k, width=.6, ends=[[1, 1], [2, 1]]) for k in (16, 31)]
        self.assertAlmostEqual(hdi.gap(strips, 16, [2.3, 1.4]), .2)
        strips.append(dict(layer=16, width=.6, ends=[[2, 1], [4, 1]]))
        self.assertAlmostEqual(hdi.gap(strips, 16, [3, 1]), -.3)
        self.assertAlmostEqual(hdi.gap(strips, 31, [3, 1]), .7)

    def test_only_append_gnd_to_the_frozen_input(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run = root/"run"
        agent = run/"agent"
        baseline = agent/"conversion/baseline"
        baseline.mkdir(parents=True)
        (root/"1").mkdir()
        g = dict(lines=[{"layer": 2}], vias=[{"x": 1}])
        plan = dict(unit="mil")
        original = hdi.input_digest(plan, g)
        (baseline/"board.geometry.json").write_text(json.dumps(g))
        delta = dict(plan=plan, report=dict(sourceDigest="a"*64, protected=dict(lines=1, vias=1)))
        (agent/"delta.json").write_text(json.dumps(delta))
        (root/"1"/"result.json").write_text(json.dumps(dict(plan=plan)))
        receipt = dict(run="run", status="verified", independentReopen=True, fullBoardConnected=True,
                       reopened=dict(drc={}), layerOrder=hdi.ORDER, sourceDigest="a"*64, savedDigest="b"*64,
                       blindViasAdded=2, buriedViasAdded=1)
        report = dict(receipt=receipt, receiptSha256="c"*64, reopenedCandidate="1",
                      decision=dict(winner="1", inputDigests={"1": original}))
        args = SimpleNamespace(run=run, report=root/"report.json", geometry=None, repair=None, repair_sha256=None)
        args.report.write_text(json.dumps(report))
        args.report_sha256 = hashlib.sha256(args.report.read_bytes()).hexdigest()
        self.assertEqual(hdi.read_inputs(args), (plan, g))
        args.geometry, args.repair = root/"geometry.json", root/"repair.json"
        line = dict(layer=16, net="GND", width=1, x1=1, x2=2, y1=3, y2=3)
        patch = dict(net="GND", layer=16, width=.0254, start=dict(x=.0254, y=-3*.0254), end=dict(x=.0508, y=-3*.0254))
        changed = dict(g, lines=[*g["lines"], patch])

        def replay():
            repair = dict(unit="mil", net="LED_X", lines=[line], originalInputDigest=original,
                          originalSavedDigest=receipt["savedDigest"], receiptSha256=report["receiptSha256"],
                          inputDigest=hdi.input_digest(plan, changed))
            args.repair.write_text(json.dumps(repair))
            args.repair_sha256 = hashlib.sha256(args.repair.read_bytes()).hexdigest()
            args.geometry.write_text(json.dumps(changed))
            return hdi.read_inputs(args)

        self.assertEqual(replay(), (plan, changed))
        patch["layer"] = 31
        with self.assertRaisesRegex(ValueError, "coordinates"):
            replay()
        patch["layer"] = 16
        changed["vias"] = []
        with self.assertRaisesRegex(ValueError, "scope"):
            replay()
        args.report_sha256 = "0"*64
        with self.assertRaisesRegex(ValueError, "digest"):
            replay()
