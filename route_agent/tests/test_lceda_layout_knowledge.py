"""Public card counterexamples and release checks, with no original books or host."""
from __future__ import annotations

import json
import math
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from route_agent.integrations.lceda.electrical import layout_score
from route_agent.integrations.lceda.evidence_gate import assess, fingerprint
from route_agent.integrations.lceda.knowledge import KNOWLEDGE, build_manifest, knowledge_digest, recall
from route_agent.tests.test_lceda_evidence_gate import evidence
from route_agent.tests.test_lceda_layout_sources import estimate
from scripts.lceda_layout_knowledge import claim_suite, navigation


def _fixture(task: str, checks: list[tuple]) -> dict:
    """Present one or more observations as a passing R0 coupon, then independently reassess."""
    request, result = evidence()
    request.update(task=task, riskClass="R0", evidencePolicy="fixture", acceptanceProfileId="coupon-v1",
                   toleranceProfile="coupon-v1", requirements=[])
    result.update(task=task, metrics=[], requirements=[], decision="PASS")
    for quantity, unit, maximum, value, support in checks:
        rule = dict(id=quantity, kind="hard", quantity=quantity, unit=unit, portId="load", maximum=maximum, source="test", owner="fixture")
        request["requirements"].append(rule)
        report = dict(id=quantity, criterion=rule, evidenceIds=[], status="not_evaluated")
        result["requirements"].append(report)
        if value is None:
            continue
        metric = dict(quantity=quantity, unit=unit, portId="load", value=value, uncertainty={"kind": "model_estimate", "absolute": 0})
        if support:
            metric["spatialSupport"] = support
        result["metrics"].append(metric)
        report.update(evidenceIds=[fingerprint(metric)], bounds=[value, value], status="pass" if value <= maximum else "violation")
    return assess(request, result)


class AdvisoryExamples(unittest.TestCase):
    def test_pi_band(self):
        # A 1 A cosine and a 0.5 A third harmonic reach both extrema together.
        # Both candidates match at the fundamental. Only one has a high out-of-band response.
        for z3, expected in ((.008, "PASS"), (.040, "FAIL"), (None, "HOLD")):
            vpp = None if z3 is None else 2 * (.008 + .5 * z3)
            with self.subTest(z3=z3):
                report = _fixture("power_ripple", [("impedanceInBand", "ohm", .01, .008, None), ("rippleVpp", "V", .030, vpp, None)])
                self.assertEqual(report["requirements"][0]["status"], "pass")
                self.assertEqual(report["decision"], expected)

    def test_pdn_path(self):
        # Two mounted branches can exhibit antiresonance between their individual minima.
        c1, c2, inductance, esr = 10e-9, 100e-9, 1e-9, .002
        omega = math.sqrt((1 / c1 + 1 / c2) / (2 * inductance))
        frequency_mhz = omega / (2 * math.pi * 1e6)
        self.assertLess(estimate["srf_mhz"](1, 100), frequency_mhz)
        self.assertLess(frequency_mhz, estimate["srf_mhz"](1, 10))
        branches = [esr + 1j * (omega * inductance - 1 / (omega * c)) for c in (c1, c2)]
        combined = 1 / sum(1 / z for z in branches)
        self.assertGreater(abs(combined), max(map(abs, branches)))
        found = recall(domains=["pi"], release=knowledge_digest(), tags=["task:load_step", "operation:change_via"], limit=1)
        self.assertEqual(found["recalled"][0]["id"], "PI.PDN.PATH.001")
        self.assertIn("combinedImpedance", found["recalled"][0]["expectedEvidence"])

    def test_buck_ripple(self):
        ripple = estimate["ccm_buck_capacitive_vpp"]
        for pp, mv in ((1, 12.5), (2, 25)):
            self.assertAlmostEqual(ripple(pp, 1e-6, 10e-6) * 1000, mv)
        for inputs in ((0, 1, 1), (True, 1, 1), (1, -1, 1), (1, 1, 0), (1, 1, math.nan)):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                ripple(*inputs)

    def test_return_reference(self):
        line = dict(net="S", x1=10, y1=10, x2=110, y2=10, layer=1, width=5)
        plane = dict(net="GND", layer=2, points_nm=[[0, 0], [4000000, 0], [4000000, -1000000], [0, -1000000]])
        spec = dict(role="signal", referenceNet="GND", referenceLayers=[2])
        geometry = dict(nets=["S", "GND"], electricalIntent={"nets": {"S": spec}}, copper_layers=[{"id": 1}, {"id": 2}], zones=[plane])
        plan = dict(unit="mil", lines=[line], vias=[])
        self.assertEqual(layout_score(plan, geometry)["perNet"]["S"]["uncoveredMm"], 0)
        plane["holes_nm"] = [[[900000, -100000], [1200000, -100000], [1200000, -900000], [900000, -900000]]]
        self.assertGreater(layout_score(plan, geometry)["perNet"]["S"]["uncoveredMm"], 0)
        plane["net"] = "ISOLATED"
        with self.assertRaisesRegex(ValueError, "reference plane"):
            layout_score(plan, geometry)

    def test_thermal_support(self):
        for support in ("electrical_path_average", "spot", "field_max"):
            with self.subTest(support=support):
                report = _fixture("thermal", [("maxTemperature", "K", 330, 320, support)])
                self.assertEqual(report["decision"], "PASS" if support == "field_max" else "HOLD")

    def test_insulation_scope(self):
        # A planar coupon check supplies no surface path, dielectric or assembly evidence.
        result = _fixture("insulation_geometry", [("planarSpacingDeficit", "m", 0, 0, None)])
        self.assertEqual(result["requirements"][0]["status"], "pass")
        self.assertEqual((result["decision"], result["event"]), ("HOLD", "request_review"))
        held = recall(domains=["insulation"], release=knowledge_digest())
        self.assertEqual(held["recalled"], [])
        self.assertEqual(held["missing"], ["insulation"])
        self.assertIn({"id": "INSULATION.COVERAGE.001", "reason": "held"}, held["dropped"])

    def test_ocr_unit_conflict(self):
        with TemporaryDirectory() as tmp:
            root = shutil.copytree(KNOWLEDGE, Path(tmp) / "knowledge")
            issue = json.loads((root / "index/readings.json").read_bytes())["issues"][0]
            self.assertEqual((issue["tokens"], issue["imageUnit"], issue["status"]), (["mQ", "mH"], "mΩ", "hold_numeric_input"))
            raw = json.loads((root / "cards/INGEST.OCR.001.json").read_bytes())
            path = root / "cards/POWER.RIPPLE.BUCK.001.json"
            claim = json.loads(path.read_bytes())
            claim.update(sourceRefs=raw["sourceRefs"], evidenceGroups=raw["evidenceGroups"])
            path.write_text(json.dumps(claim))
            with self.assertRaisesRegex(ValueError, "quarantined"):
                build_manifest(root)

    def test_fdtd_boundary_window(self):
        # 一维无损线，阻抗和每步传播格数归一化。两端短路，初值为右行脉冲。
        def trace(last):
            voltage = [0.0] * (last + 1)
            current = [0.0] * last
            voltage[3] = current[2] = 1.0
            probe = []
            for _ in range(17):
                probe.append(voltage[5])
                for i in range(last):
                    current[i] += voltage[i] - voltage[i + 1]
                for i in range(1, last):
                    voltage[i] += current[i - 1] - current[i]
            return probe

        near, far = trace(9), trace(12)
        self.assertEqual(near[:10], far[:10])
        for last, samples in ((9, near), (12, far)):
            self.assertEqual(samples.index(1), 5 - 3)
            self.assertEqual(samples.index(-1), (last - 3) + (last - 5))
        self.assertEqual((near[10], far[10]), (-1.0, 0.0))

    def test_ecfdtd_staggered_sampling(self):
        # 已知电阻，比较按实际时刻抽取相量、误用同一时间戳、前后半步平均。
        n = 8
        angle = math.tau / n

        def phasor(samples, offset):
            total = 0j
            for i, value in enumerate(samples):
                t = angle * (i + offset)
                total += value * complex(math.cos(t), -math.sin(t))
            return 2 * total / n

        voltage = [8 * math.cos(angle * i) for i in range(n)]
        current = [math.cos(angle * (i + .5)) for i in range(n)]
        centered = [(current[i - 1] + current[i]) / 2 for i in range(n)]
        v = phasor(voltage, 0)
        self.assertAlmostEqual(v / phasor(current, .5), 8)
        mislabeled = v / phasor(current, 0)
        self.assertAlmostEqual(abs(mislabeled), 8)
        self.assertAlmostEqual(math.atan2(mislabeled.imag, mislabeled.real), -angle / 2)
        self.assertAlmostEqual(v / phasor(centered, 0), 8 / math.cos(angle / 2))

    def test_vectorfit_phase_passivity(self):
        # 归一化频率。稳定的实极点与同幅响应仍可掩盖负实部。
        pole = -1
        def impedance(u):
            return 2 + 4 * pole / (1j * u - pole)

        coarse = [impedance(u) for u in (1, 2, 4)]
        self.assertTrue(all(z.real >= 0 for z in coarse))
        extra = impedance(.5)
        for z in [*coarse, extra]:
            self.assertAlmostEqual(abs(z), 2)
            self.assertGreater(abs(z - 2), 0)
        self.assertAlmostEqual(extra.real, -1.2)

    def test_peec_loop_orientation(self):
        # 沿回路求两支路压降之和。参考方向改变时，对应互感也要变号。
        slope = .2 / 2e-9

        def drop(mutual_nh, return_sign):
            forward = 1e-9 * (3 + mutual_nh * return_sign) * slope
            back = 1e-9 * (mutual_nh + 2 * return_sign) * slope
            return forward + return_sign * back

        self.assertAlmostEqual(drop(1, -1), .3)
        self.assertAlmostEqual(drop(-1, 1), .3)
        self.assertAlmostEqual(drop(0, -1), .5)
        self.assertAlmostEqual(drop(1, 1), .7)

    def test_return_grid_contacts(self):
        # s、r 是两端地，x 至 z 是信号下方的连续地铜。另有一条远处绕行路径。
        strip = [("x", "y"), ("y", "z")]
        detour = [("s", "far"), ("far", "r")]

        # In this small fixture, keep the path so a bypass cannot stand in for the strip.
        def connected(edges, require_strip=True):
            stack = [("s",)]
            while stack:
                path = stack.pop()
                node = path[-1]
                if node == "r":
                    if not require_strip or any(path[i:i+3] in (("x", "y", "z"), ("z", "y", "x"))
                                                for i in range(len(path) - 2)):
                        return True
                    continue
                for a, b in edges:
                    if node in (a, b):
                        other = b if node == a else a
                        if other not in path:
                            stack.append((*path, other))
            return False

        opposite_ends = [("s", "x"), ("r", "z")]
        same_end = [("s", "x"), ("s", "y")]
        self.assertTrue(connected(strip + opposite_ends))
        self.assertFalse(connected(strip + same_end))
        self.assertFalse(connected(strip[:1] + opposite_ends))
        for bypass in (detour, [("s", "local"), ("local", "r")]):
            edges = strip + same_end + bypass
            self.assertTrue(connected(edges, require_strip=False))
            self.assertFalse(connected(edges))
            unknown = [("z", "r")]
            self.assertTrue(connected(edges + unknown))  # Contact evidence can change the result.

    def test_shared_return_reference(self):
        # 静态低电平，发送端与接收端间的信号线理想。改变接收参考是否同移。
        ground_tx = [current * .025 for current in (0, 2, 0)]
        pin = [0 + shift for shift in ground_tx]

        def peak(reference):
            return max(abs(v - g) for v, g in zip(pin, reference, strict=True))

        self.assertEqual(peak(ground_tx), 0)
        self.assertAlmostEqual(peak([0, 0, 0]), .050)
        self.assertEqual(peak([0, .050, 0]), 0)

    def test_bulk_charge_extrema(self):
        # A zero of the current deficit inside a linear segment is an extremum.
        def droop(segments):
            samples = [0.]
            for dt, load, start, end in segments:
                a, b = load - start, load - end
                initial = samples[-1]
                if a * b < 0:
                    split = a / (a - b)
                    samples.append(initial + a * dt * split / (2 * 100e-6))
                samples.append(initial + (a + b) * dt / (2 * 100e-6))
            return samples

        delayed = droop([(2e-6, 2, 0, 0)])
        ramp = droop([(2e-6, 2, 0, 2), (2e-6, 0, 2, 0)])
        crossing = droop([(2e-6, 1, 0, 2)])
        self.assertAlmostEqual(max(crossing), .005)
        self.assertEqual(crossing[-1], 0)
        self.assertAlmostEqual(max(delayed), .040)
        self.assertAlmostEqual(max(ramp), .020)
        self.assertAlmostEqual(ramp[-1], 0)
        self.assertAlmostEqual(min(droop([(2e-6, 0, 2, 0)])), -.020)

    def test_esr_fixture_compensation(self):
        # 两个串联 RLC 支路，u 是频率相对于中间频点的倍数。
        def peak(compensation):
            esr = .012 - compensation
            values = []
            for u in (.8, 1, 1.2):
                first = esr + 1j * (.12 * u - .04 / u)
                second = esr + 1j * (.04 * u - .12 / u)
                values.append(abs(1 / (1 / first + 1 / second)))
            self.assertEqual(values.index(max(values)), 1)
            return max(values)

        self.assertAlmostEqual(peak(.004), .404)
        self.assertAlmostEqual(peak(.008), .802)

    def test_mounted_equal_resonance(self):
        # 同一串联电阻和 LC 乘积，比较共同谐振点与感性区。
        omega = 1 / math.sqrt(1e-9 * 4e-9)
        for inductance, capacitance, reactance in ((1e-9, 4e-9, .75), (4e-9, 1e-9, 3.0)):
            frequencies = [omega, 1.5 * omega, 2 * omega]
            samples = [.02 + 1j * (w * inductance - 1 / (w * capacitance)) for w in frequencies]
            self.assertAlmostEqual(samples[0], .02)
            self.assertAlmostEqual(samples[-1].imag, reactance)
            peak = max(map(abs, samples))
            self.assertAlmostEqual(peak, math.hypot(.02, reactance))

    def test_broadside_square_spacing(self):
        def sample(length, width, gap):
            per_square = 4e-7 * math.pi * gap
            return [2 * math.pi * f * per_square * length / width for f in (1e6, 10e6)]

        base = sample(0.010, 0.005, 50e-6)
        self.assertAlmostEqual(max(base) * 1e3, 7.895684, places=6)
        self.assertEqual(base, sample(0.020, 0.010, 50e-6))
        separated = sample(0.010, 0.005, 100e-6)
        self.assertAlmostEqual(max(separated) * 1e3, 15.791367, places=6)
        self.assertEqual(max(separated), 2 * max(base))
        rotated = sample(0.005, 0.010, 50e-6)
        self.assertAlmostEqual(max(rotated) * 1e3, 1.973921, places=6)
        self.assertEqual(max(rotated), max(base) / 4)

    def test_short_line_electrical_length(self):
        z0, delay = 1.0, 1e-9
        lumped, distributed = [], []
        for frequency in (10e6, 125e6, 240e6):
            theta = 2 * math.pi * frequency * delay
            # Propagate the ideal short reflection back to the input port.
            gamma = -complex(math.cos(2 * theta), -math.sin(2 * theta))
            zin = z0 * (1 + gamma) / (1 - gamma)
            self.assertAlmostEqual(zin.real, 0)
            self.assertAlmostEqual(zin.imag, z0 * math.tan(theta))
            lumped.append(z0 * theta)
            distributed.append(abs(zin))
        self.assertAlmostEqual(lumped[0] * 1e3, 62.83, places=2)
        self.assertAlmostEqual(distributed[0] * 1e3, 62.91, places=2)
        self.assertAlmostEqual(distributed[1], 1)
        self.assertEqual(max(lumped), lumped[-1])
        self.assertEqual(max(distributed), distributed[-1])
        self.assertAlmostEqual(max(lumped), 1.508, places=3)
        self.assertAlmostEqual(max(distributed), 15.895, places=3)
        self.assertGreater(max(distributed), 10 * max(lumped))

        # Short port 2 of a lossless line with a distinct port reference.
        reference = 50.0
        pole = 1 / (4 * delay)
        self.assertTrue(249e6 < pole < 251e6)
        for frequency in (249e6, 251e6):
            theta = 2 * math.pi * frequency * delay
            a, b, c = math.cos(theta), 1j * z0 * math.sin(theta), 1j * math.sin(theta) / z0
            den = 2 * a + b / reference + c * reference
            reflection, transmission = (b / reference - c * reference) / den, 2 / den
            gamma = reflection - transmission**2 / (1 + reflection)
            zin = reference * (1 + gamma) / (1 - gamma)
            self.assertAlmostEqual(zin.imag, z0 * math.tan(theta))
            self.assertEqual(zin.imag > 0, frequency < pole)
        # Neither sample bounds the interval containing the singularity.
        self.assertAlmostEqual(math.cos(2 * math.pi * pole * delay), 0)

    def test_short_port_reflection_resolution(self):
        reference = 50.0

        def impedance(gamma):
            return reference * (1 + gamma) / (1 - gamma)

        shorted, matched = [], []
        for omega in (1e7, 1e8):
            series = complex(0.010, omega * 100e-12)
            # Reciprocal two-port with one series impedance and equal real references.
            s11 = s22 = series / (2 * reference + series)
            s12 = s21 = 2 * reference / (2 * reference + series)
            gamma = s11 - s12 * s21 / (1 + s22)
            self.assertAlmostEqual(abs(gamma - (series - reference) / (series + reference)), 0)
            z = impedance(gamma)
            self.assertAlmostEqual(z.real, series.real)
            self.assertAlmostEqual(1e12 * z.imag / omega, 100)
            self.assertAlmostEqual((impedance(s11) - z).real, reference)
            shorted.append(abs(z))
            matched.append(abs(impedance(s11)))
            rounded = complex(round(gamma.real, 3), round(gamma.imag, 3))
            self.assertEqual(impedance(rounded), 0j)
        # Identical magnitudes, opposite signs. Magnitude alone cannot recover Z.
        low = (.05 - reference) / (.05 + reference)
        high = (50000 - reference) / (50000 + reference)
        self.assertAlmostEqual(low, -high)
        self.assertAlmostEqual(impedance(low), .05)
        self.assertAlmostEqual(impedance(high), 50000)
        self.assertAlmostEqual(max(shorted) * 1e3, 14.14, places=2)
        self.assertAlmostEqual(max(matched), 50.01, places=2)

    def test_cavity_transfer_imbalance(self):
        def samples(ip, ineg, relative_path):
            differential = (ip - ineg) / 2
            common = (ip + ineg) / 2
            voltages = []
            for frequency in (25e6, 50e6):
                zp = 0.2j * (frequency / 25e6)
                zn = zp * relative_path
                victim = zp * ip + zn * ineg
                self.assertAlmostEqual(victim, (zp - zn) * differential + (zp + zn) * common)
                voltages.append(victim)
            peak = max(map(abs, voltages))
            return peak, peak / abs(differential) if differential else None

        self.assertEqual(samples(0.010, -0.010, 1), (0, 0))
        self.assertEqual(samples(0.010, 0.010, 1), (0.008, None))
        self.assertAlmostEqual(samples(0.0105, -0.0095, 1)[1], 0.040)
        peak_voltage, transfer = samples(0.010, -0.010, 0.90)
        self.assertAlmostEqual(peak_voltage, 0.0004)
        self.assertAlmostEqual(transfer, 0.040)
        self.assertAlmostEqual(samples(0.0105, -0.0095, 0.90)[1], 0.078)
        # Equal magnitudes alone do not cancel a phase difference.
        self.assertAlmostEqual(samples(0.010, -0.010, 1j)[1], 0.4 * math.sqrt(2))

    def test_cavity_parallel_floor(self):
        def reactance(count, shared_fraction):
            result = []
            for frequency in (10e6, 20e6):
                single = 0.050 * (frequency / 10e6)
                common = 1j * single * shared_fraction
                local = 1j * single - common
                combined = common + 1 / sum(1 / local for _ in range(count))
                result.append(combined.imag)
            return result

        reference = [0.010, 0.020]
        self.assertEqual(reactance(1, 0), reactance(1, 0.25))
        self.assertEqual(reactance(5, 0), reference)
        self.assertGreater(max(reactance(4, 0)), max(reference))
        self.assertAlmostEqual(max(reactance(5, 0.25)), 0.040)
        for count in (5, 10, 100):
            self.assertGreater(max(reactance(count, 0.25)), 0.025)
        self.assertGreater(0.025, max(reference))
        # At the target floor, a positive local term still rules out every finite count.
        for count in (1, 5, 100):
            self.assertGreater(max(reactance(count, 0.20)), max(reference))

    def test_cavity_repeated_pulse_phase(self):
        period, retention, v0 = 10e-9, 0.81, 1e-3

        def train(interval, sign=1):
            cycles = interval / period
            rotation = 2 * math.pi * cycles
            advance = retention**cycles * complex(math.cos(rotation), math.sin(rotation))
            mode = 0j
            samples = []
            for n in range(1, 7):
                mode = mode * advance + v0 * sign**(n - 1)
                direct = sum(v0 * sign**(n - 1 - k) * retention**(k * cycles) * math.cos(k * rotation) for k in range(n))
                self.assertAlmostEqual(mode.real, direct, places=14)
                samples.append(direct)
            return samples

        in_phase, opposed = train(period), train(period / 2)
        self.assertAlmostEqual(in_phase[-1] * 1e3, 3.7766866501, places=10)
        self.assertAlmostEqual(opposed[-1] * 1e3, 0.24661, places=10)
        self.assertEqual(max(map(abs, in_phase)), in_phase[-1])
        self.assertEqual(max(map(abs, opposed)), v0)
        self.assertAlmostEqual(train(period / 2, -1)[-1] * 1e3, -4.68559, places=10)

    def test_die_charge_sharing_peak_activity(self):
        storage = 18e-9
        start = 1.0

        def drop(load):
            final = start * storage / (storage + load)
            self.assertAlmostEqual(storage * (start - final), load * final, delta=1e-22)
            return start - final

        uniform = (1e-9, 1e-9)
        burst = (0.0, 2e-9)
        self.assertEqual(sum(uniform), sum(burst))
        self.assertAlmostEqual(max(map(drop, uniform)), 1 / 19)
        self.assertAlmostEqual(max(map(drop, burst)), 0.1)
        self.assertLess(drop(sum(burst) / len(burst)), max(map(drop, burst)))
        # Identical mean capacitance does not imply equal charge transfer.
        self.assertGreater(sum(storage * drop(c) for c in uniform), sum(storage * drop(c) for c in burst))

    def test_die_port_termination_ranking(self):
        def magnitude(omega, board):
            package = 0.01 + 1j * omega * 1e-9
            die = 0.01 + 1 / (1j * omega * 100e-9)
            return abs(1 / (1 / die + 1 / (package + board)))

        short, damped = 0.0, 0.08
        self.assertAlmostEqual(magnitude(1e7, short), 0.014283, places=6)
        self.assertAlmostEqual(magnitude(1e7, damped), 0.091010, places=6)
        self.assertAlmostEqual(magnitude(1e8, short), 0.505)
        self.assertAlmostEqual(magnitude(1e8, damped), 0.135207, places=6)

        def sampled_peak(board, step):
            return max((magnitude(w, board), w) for w in range(10**7, 2 * 10**8 + 1, step))

        for step in (100000, 10000):
            short_peak, ws = sampled_peak(short, step)
            damped_peak, wd = sampled_peak(damped, step)
            self.assertAlmostEqual(short_peak, 0.505)
            self.assertAlmostEqual(damped_peak, 0.1391, places=4)
            self.assertLess(wd, ws)
            self.assertGreater(damped_peak, magnitude(ws, damped))
            self.assertGreater(short_peak, damped_peak)

    def test_parallel_mlcc_split_peak_tradeoff(self):
        def magnitude(w, count, package_loss):
            s = 1j * w
            upstream = 0.01 + s * 6e-9 + 1 / (s * 10e-6)
            mounted = 0.04 + s * 1e-9 + 1 / (s * 400e-9)
            package = package_loss + s * 1e-9
            die = 0.005 + 1 / (s * 100e-9)
            board = 1 / (1 / upstream + count / mounted)
            return abs(1 / (1 / die + 1 / (package + board)))

        def peaks(count, step, package_loss):
            grid = range(10**6, 2 * 10**8 + 1, step)
            samples = [magnitude(w, count, package_loss) for w in grid]
            local = [(grid[i], samples[i]) for i in range(1, len(samples) - 1)
                     if samples[i - 1] < samples[i] > samples[i + 1]]
            self.assertEqual(len(local), 2)
            self.assertEqual(max(samples), max(z for _, z in local))
            return local

        for loss, expected in (
            (0.01, (0.32063, 0.10448, 0.34958, 0.55520)),
            (0.00, (0.31409, 0.09457, 0.43236, 1.10874)),
        ):
            for step in (100000, 10000):
                (lo1, zlo1), (hi1, zhi1) = peaks(1, step, loss)
                (lo8, zlo8), (hi8, zhi8) = peaks(8, step, loss)
                self.assertLess(lo8, lo1)
                self.assertGreater(hi8, hi1)
                self.assertLess(zlo8, zlo1)
                self.assertGreater(zhi8, zhi1)
                # Looking only at the original peak would reverse the comparison.
                self.assertLess(magnitude(hi1, 8, loss), zhi1)
                for actual, target in zip((zlo1, zlo8, zhi1, zhi8), expected, strict=True):
                    self.assertAlmostEqual(actual, target, delta=0.00002)

    def test_package_tap_needs_split_impedance(self):
        def magnitude(w, die_share, connected):
            s = 1j * w
            chip_side = s * die_share * 1e-9
            board_side = 0.01 + s * (1 - die_share) * 1e-9
            die = 0.01 + 1 / (s * 100e-9)
            if connected:
                mounted = 0.01 + s * 0.2e-9 + 1 / (s * 1e-6)
                board_side = 1 / (1 / board_side + 1 / mounted)
            return abs(1 / (1 / die + 1 / (chip_side + board_side)))

        grid = range(10**7, 2 * 10**8 + 1, 100000)
        for w in grid:
            self.assertAlmostEqual(magnitude(w, 0.2, False), magnitude(w, 0.8, False))
        for step in (100000, 10000):
            grid = range(10**7, 2 * 10**8 + 1, step)
            peak_a, wa = max((magnitude(w, 0.2, True), w) for w in grid)
            peak_b, wb = max((magnitude(w, 0.8, True), w) for w in grid)
            self.assertAlmostEqual(peak_a, 0.20247, delta=0.00002)
            self.assertAlmostEqual(peak_b, 0.57571, delta=0.00002)
            self.assertLess(peak_a, peak_b)
            self.assertGreater(wa, wb)

    def test_pdn_two_modes_continuous_history(self):
        import cmath
        import math

        resistance, q = 0.047, 8.0
        modes = (1e6, 32e6)
        b = math.sqrt(1 - 1 / (2 * q) ** 2)
        # The farther mode is largest at the geometric midpoint of the two frequencies.
        x = math.sqrt(modes[1] / modes[0])
        bound = resistance * (1 + 1 / math.hypot(1, q * (x - 1 / x)))
        self.assertLess(bound, 0.048072)

        def burst(start, frequency):
            return [(start + i / (2 * frequency), (-1) ** i) for i in range(24)]

        def states(edges, now):
            # Each imaginary part is the droop of a parallel RLC under current steps.
            return [
                sum(
                    change * resistance / (q * b)
                    * cmath.exp(complex(-1 / (2 * q), b) * math.tau * f * (now - when))
                    for when, change in edges if now >= when
                )
                for f in modes
            ]

        slow = burst(0, modes[0])
        fast = burst(12 / modes[0], modes[1])
        level = 0
        for _, change in sorted(slow + fast):
            level += change
            self.assertIn(level, (0, 1))
        self.assertEqual(level, 0)
        for isolated in (slow, fast):
            # The modulus of each state decays between transitions and after the last one.
            envelope = max(sum(map(abs, states(isolated, t))) for t, _ in isolated)
            self.assertLess(envelope, 0.039)

        sample = 12.2578125e-6
        tail = sum(states(slow, sample)).imag
        fresh = sum(states(fast, sample)).imag
        total = sum(states(slow + fast, sample)).imag
        self.assertAlmostEqual(tail, 0.024288121, places=8)
        self.assertAlmostEqual(fresh, 0.031493096, places=8)
        self.assertAlmostEqual(total, tail + fresh)
        self.assertGreater(total, 0.050)
        delayed = slow + burst(12 / modes[0] + 2e-6, modes[1])
        upper = max(sum(map(abs, states(delayed, t))) for t, _ in delayed)
        self.assertAlmostEqual(upper, 0.04795333, places=8)
        self.assertLess(upper, 0.050)

    def test_pdn_dc_shift_equal_swing(self):
        reference, bias, current_pp = 1.0, 0.5, 1.0
        low, high = 0.95, 1.05

        def extrema(dc_resistance, impedance):
            center = reference - bias * dc_resistance
            amplitude = abs(impedance) * current_pp / 2
            return center - amplitude, center + amplitude

        parallel = 1 / (1 / 0.075 + 1 / 0.100j)
        self.assertAlmostEqual(abs(parallel), 0.060)
        a, b = extrema(0.0, parallel)
        c, d = extrema(0.060, 0.060)
        self.assertAlmostEqual(b - a, d - c)
        self.assertAlmostEqual(d - c, 0.060)
        self.assertGreater(a, low)
        self.assertLess(b, high)
        self.assertLess(c, low)
        self.assertAlmostEqual(low - c, 0.010)
        self.assertAlmostEqual(d, reference)

    def test_pdn_pulse_width_capacitance_bias(self):
        import math

        capacitance, period, charge = 1e-6, 1e-6, 20e-9
        z0 = period / (math.tau * capacitance)

        def drop(width, time):
            phase = math.tau / period
            switched_off = max(time - width, 0)
            return (charge / width) * z0 * (
                math.sin(phase * time) - math.sin(phase * switched_off)
            )

        short = 20e-9
        peak = drop(short, period + short / 2)
        self.assertGreater(peak, drop(short, short))
        self.assertAlmostEqual(peak, 0.01998684, places=7)
        self.assertAlmostEqual(charge / peak, capacitance, delta=1e-9)
        long_peak = drop(period, period / 4)
        self.assertAlmostEqual(long_peak, 0.00318310, places=7)
        self.assertAlmostEqual(charge / long_peak, math.tau * capacitance, delta=1e-16)
        for t in (period, 1.25 * period, 1.7 * period):
            self.assertAlmostEqual(drop(period, t), 0.0)

    def test_pdn_edge_capacitance_harmonic(self):
        import cmath
        import math

        swing, period, width, impedance = 1.0, 1e-9, 0.2e-9, 1.0
        def clock_term(cg, cp, harmonic=1):
            omega = harmonic * math.tau / period
            slope = swing / width
            pull_up = (cg + cp) * slope
            rise = pull_up - cp * slope
            fall = cp * slope
            self.assertAlmostEqual((rise + fall) * width / period, 0.002)
            coefficient = 0j
            for current, start in ((rise, 0), (fall, period / 2)):
                integral = (cmath.exp(-1j * omega * start)
                            - cmath.exp(-1j * omega * (start + width))) / (1j * omega)
                coefficient += current * integral / period
            a = harmonic * math.pi * width / period
            charge = abs(cg + (-1) ** harmonic * cp) * swing
            predicted = 2 * impedance * charge / period * abs(math.sin(a) / a)
            self.assertAlmostEqual(2 * impedance * abs(coefficient), predicted, delta=1e-15)
            return 2 * impedance * coefficient

        balanced = clock_term(1e-12, 1e-12)
        unequal = clock_term(1.5e-12, 0.5e-12)
        swapped = clock_term(0.5e-12, 1.5e-12)
        self.assertLess(abs(balanced), 1e-15)
        self.assertAlmostEqual(abs(clock_term(1e-12, 1e-12, 2)), 0.003027307, places=9)
        self.assertAlmostEqual(abs(unequal), 0.001871, delta=5e-7)
        self.assertLess(abs(swapped + unequal), 1e-15)

    def test_buck_periodic_valley(self):
        vin, inductance, on, off = 8.0, 15e-6, 3e-6, 5e-6

        def ramps(vout):
            return (vin - vout) * on / inductance, vout * off / inductance

        rise, fall = ramps(3.0)
        self.assertAlmostEqual(rise, 1.0)
        self.assertAlmostEqual(rise, fall)
        for mean, valley in ((0.75, 0.25), (0.5, 0.0), (0.4, -0.1)):
            low = mean - rise / 2
            high = low + rise
            self.assertAlmostEqual(low, valley)
            self.assertAlmostEqual(high - fall, low)
            charge = on * (low + high) / 2 + off * (high + high - fall) / 2
            self.assertAlmostEqual(charge / (on + off), mean)
            self.assertEqual(low > 0, mean > 0.5)
            self.assertEqual(low < 0, mean < 0.5)
        self.assertAlmostEqual(0.75 + rise / 2, 1.25)
        self.assertLess(0.75 - rise, 0)  # Subtracting the whole swing would reject a positive valley.
        rise, fall = ramps(2.0)
        self.assertAlmostEqual(rise - fall, 8 / 15)

    def test_boost_capacitor_interior_peak(self):
        duty, period, capacitance = 0.2, 10e-6, 100e-6
        current, load, mean_voltage = 1.0, 0.8, 5.0
        on, off = duty * period, (1 - duty) * period
        fall = load * on / capacitance
        self.assertAlmostEqual(fall, 0.016)
        for half in (0.1, 0.2, 0.6):
            self.assertGreater(current - half, 0)
            start = current + half - load
            end = current - half - load
            self.assertAlmostEqual(off * (start + end) / 2, load * on, delta=1e-18)

            def voltage(x):
                # Relative to the voltage at the start of the switching cycle.
                return -fall + off * x * (start + (end - start) * x / 2) / capacitance

            self.assertAlmostEqual(voltage(1), 0)
            peak_at = min(1.0, start / (start - end))
            swing = voltage(peak_at) - voltage(0)
            tail = off * max(half - duty * current, 0) ** 2 / (4 * half * capacitance)
            self.assertAlmostEqual(swing, fall + tail)
            if half <= duty * current:
                self.assertAlmostEqual(peak_at, 1.0)
                self.assertAlmostEqual(swing, 0.016)
            else:
                self.assertAlmostEqual(peak_at, 2 / 3)
                self.assertAlmostEqual(swing, 0.064 / 3)
                # Simpson's rule integrates the off-time quadratic exactly.
                off_mean = (voltage(0) + 4 * voltage(0.5) + voltage(1)) / 6
                offset = (-on * fall / 2 + off * off_mean) / period
                peak = mean_voltage + voltage(peak_at) - offset
                self.assertAlmostEqual(peak, 5.006933333333)
                self.assertAlmostEqual(peak - swing, 4.9856)
                self.assertGreater(mean_voltage + swing / 2, peak)

    def test_boost_winding_gain_turnover(self):
        vin, load, winding = 2.0, 100.0, 4.0
        best = 1 - math.sqrt(winding / load)
        self.assertAlmostEqual(best, 0.8)

        def output(duty):
            q = 1 - duty
            return vin * q / (q * q + winding / load)

        for duty, expected, amp, efficiency, loss in (
            (0.6, 4.0, 0.1, 0.8, 0.04),
            (0.8, 5.0, 0.25, 0.5, 0.25),
            (0.9, 4.0, 0.4, 0.2, 0.64),
        ):
            q = 1 - duty
            current = vin / (winding + load * q**2)
            voltage = output(duty)
            self.assertAlmostEqual(voltage, expected)
            self.assertAlmostEqual(current, amp)
            self.assertAlmostEqual(voltage / load, q * current)
            self.assertAlmostEqual(vin, winding * current + q * voltage)
            self.assertAlmostEqual(voltage**2 / load / (vin * current), efficiency)
            self.assertAlmostEqual(winding * current**2, loss)
            self.assertAlmostEqual(vin * current - voltage**2 / load, loss)
        self.assertGreater(output(best), output(best - 0.01))
        self.assertGreater(output(best), output(best + 0.01))
        self.assertAlmostEqual(output(0.6), output(0.9))

    def test_mosfet_rms_linear_ramp(self):
        period, on, resistance = 8e-6, 2e-6, 0.06
        duty = on / period
        for start, end, loss in ((2.0, 2.0, 0.060), (1.0, 3.0, 0.065)):
            mid = (start + end) / 2
            half = (end - start) / 2
            mean = duty * mid
            # Integrate i² over the linear ramp. The remainder of the period contributes zero.
            square = on * (start**2 + 4 * mid**2 + end**2) / (6 * period)
            rms = math.sqrt(square)
            self.assertAlmostEqual(mean, 0.5)
            self.assertAlmostEqual(rms, math.sqrt(duty * (mid**2 + half**2 / 3)))
            self.assertAlmostEqual(rms**2 * resistance, loss)
            self.assertAlmostEqual(mean**2 * resistance, 0.015)
            self.assertLess(mean, rms)
            self.assertLess(rms, end)
            if half:
                self.assertAlmostEqual(rms, 1.040832999733)
                flat = duty * mid**2 * resistance
                self.assertAlmostEqual((loss - flat) / flat, 1 / 12)

    def test_pdn_pin_array_assignment(self):
        # Four parallel pins numbered clockwise. All branch references point to the die.
        self_l, adjacent, diagonal = 140e-12, 50e-12, 20e-12
        self.assertGreater(self_l, 2 * adjacent + diagonal)
        slew = 1.0 / 2e-9
        isolated = 2 * (self_l - adjacent) * slew / 2
        self.assertAlmostEqual(isolated, 0.045)

        def array_drop(signs):
            slopes = [s * slew / 2 for s in signs]
            self.assertEqual(sum(slopes), 0)
            volts = [
                self_l * slopes[i]
                + adjacent * (slopes[i - 1] + slopes[(i + 1) % 4])
                + diagonal * slopes[(i + 2) % 4]
                for i in range(4)
            ]
            for i in range(4):
                for k in range(i):
                    if signs[i] == signs[k]:
                        self.assertAlmostEqual(volts[i], volts[k])
            return volts[signs.index(1)] - volts[signs.index(-1)]

        checker = array_drop([1, -1, 1, -1])
        grouped = array_drop([1, 1, -1, -1])
        self.assertAlmostEqual(checker, 0.030)
        self.assertAlmostEqual(grouped, 0.060)
        self.assertLess(checker, isolated)
        self.assertGreater(grouped, isolated)
        self.assertAlmostEqual(grouped, array_drop([-1, 1, 1, -1]))

    def test_pdn_die_resistance_partition(self):
        import math

        source, cap = 1.0, 50e-9
        a, b = (0.001, 0.005), (0.005, 0.001)

        def driving_point(parts, frequency):
            shared, local = parts
            # Drive from the outer port with the incremental load open.
            branch = local + 1 / (1j * math.tau * frequency * cap)
            node = source * branch / (shared + branch)
            return source / (node / branch)

        for f in (1e5, 1e6, 1e7, 1e8, 1e9):
            z = driving_point(a, f)
            self.assertAlmostEqual(z.real, 0.006)
            self.assertAlmostEqual(z, driving_point(b, f))

        def under_load(parts):
            shared, _ = parts
            v1, v4 = source - shared, source - 4 * shared
            self.assertAlmostEqual((v1 - v4) / 3, shared)
            return v4

        self.assertAlmostEqual(under_load(a), 0.996)
        self.assertAlmostEqual(under_load(b), 0.980)
        self.assertGreater(under_load(a), 0.990)
        self.assertLess(under_load(b), 0.990)

    def test_pdn_equal_rise_different_shape(self):
        import math

        period, z0, step = 100e-9, 0.1, 1.0
        omega = math.tau / period
        inductance = z0 / omega

        def ramp(factors):
            # Propagate droop and load-minus-inductor current under constant slew.
            drop = mismatch = current = 0.0
            points = []
            for duration, k in zip((0.1, 0.4, 0.4, 0.1), factors, strict=True):
                slew = step * k / period
                dt = duration * period
                current += slew * dt
                steady = inductance * slew
                s, c = math.sin(omega * dt), math.cos(omega * dt)
                drop, mismatch = (
                    steady + (drop - steady) * c + mismatch * z0 * s,
                    mismatch * c - (drop - steady) * s / z0,
                )
                points.append((current, drop))
            self.assertAlmostEqual(points[0][0], 0.1 * step)
            self.assertAlmostEqual(points[2][0], 0.9 * step)
            self.assertAlmostEqual(points[3][0], step)
            return points[1][1], drop, math.hypot(drop, z0 * mismatch)

        middle, end, ring = ramp((1, 1, 1, 1))
        self.assertAlmostEqual(middle, step * z0 / math.pi)
        self.assertLess(middle, 0.040)
        self.assertAlmostEqual(end, 0.0)
        self.assertAlmostEqual(ring, 0.0)
        middle, end, ring = ramp((1, 1.5, 0.5, 1))
        self.assertAlmostEqual(middle, 0.04622668846)
        self.assertGreater(middle, 0.040)
        self.assertAlmostEqual(end, -0.02879139968)
        self.assertAlmostEqual(ring, -end)

    def test_pdn_sense_skew_false_pass(self):
        import math

        amplitude, period, skew = 0.080, 2e-9, 50e-12
        expected = 2 * amplitude * abs(math.sin(math.pi * skew / period))

        def common(t):
            return amplitude * math.sin(math.tau * t / period)

        def deviation(physical_lag, channel_lag):
            # The half-skew time lies at the maximum difference of the two sines.
            times = (skew / 2 + n * period / 80 for n in range(80))
            return max(abs((1.0 + common(t - physical_lag)) - common(t - channel_lag) - 1.0)
                       for t in times)

        self.assertAlmostEqual(expected, 0.0125534553)
        self.assertGreater(expected, 0.010)
        self.assertAlmostEqual(deviation(0, 0), 0.0)
        self.assertAlmostEqual(deviation(0, skew), expected)
        self.assertAlmostEqual(deviation(skew, skew), 0.0)
        self.assertAlmostEqual(deviation(skew, 0), expected)

    def test_dcm_critical_load_interior_minimum(self):
        vin, load, inductance, period = 2.0, 16.0, 10e-6, 10e-6

        def boost_boundary(duty):
            return 2 * inductance / (period * duty * (1 - duty) ** 2)

        def ccm_valley(duty):
            # Test the two-interval boost hypothesis. A negative result rejects it.
            average = vin / (load * (1 - duty) ** 2)
            swing = vin * duty * period / inductance
            return average - swing / 2

        left, middle, right = 1 / 8, 1 / 3, 5 / 8
        self.assertAlmostEqual(boost_boundary(left), 1024 / 49)
        self.assertAlmostEqual(boost_boundary(right), 1024 / 45)
        self.assertAlmostEqual(boost_boundary(middle), 13.5)
        for duty in (left, right):
            self.assertGreater(boost_boundary(duty), load)
            self.assertGreater(ccm_valley(duty), 0)
        self.assertLess(boost_boundary(middle), load)
        self.assertLess(ccm_valley(middle), 0)
        self.assertAlmostEqual(boost_boundary(0.5), load)
        self.assertAlmostEqual(ccm_valley(0.5), 0)
        buck_boundary = 2 * inductance / (period * (1 - 0.5))
        self.assertAlmostEqual(buck_boundary, 4)
        self.assertLess(buck_boundary, load)

    def test_dcm_buck_zero_interval_rejection(self):
        vin, duty, inductance, period = 6.0, 0.25, 4e-6, 8e-6

        def candidate(load):
            k = 2 * inductance / (period * load)
            gain = 2 / (1 + math.sqrt(1 + 4 * k / duty**2))
            vout = vin * gain
            peak = (vin - vout) * duty * period / inductance
            freewheel = inductance * peak / vout
            idle = (1 - duty) * period - freewheel
            self.assertAlmostEqual(idle / period, 1 - duty / gain)
            self.assertAlmostEqual(peak * (duty + freewheel / period) / 2, vout / load)
            return idle / period, vout, peak, freewheel

        def zero_fraction(load):
            result = candidate(load)
            if 2 * inductance >= (1 - duty) * load * period or result[0] <= 0:
                raise ValueError("no positive zero-current interval")
            return result

        idle, vout, peak, diode_time = zero_fraction(8.0)
        self.assertAlmostEqual(idle, 0.5)
        self.assertAlmostEqual(vout, 3)
        self.assertAlmostEqual(peak, 1.5)
        self.assertAlmostEqual(diode_time, 2e-6, delta=1e-16)
        self.assertAlmostEqual(vout / 8, 0.375)
        self.assertNotAlmostEqual(vout / 8, peak / 2)
        self.assertAlmostEqual(candidate(4 / 3)[0], 0)
        self.assertAlmostEqual(candidate(1)[0], -0.133, places=3)
        for load in (4 / 3, 1.0):
            with self.assertRaises(ValueError):
                zero_fraction(load)
        # At the boundary the continuous-mode solution just touches zero.
        ccm_output = vin * duty
        half = (vin - ccm_output) * duty * period / (2 * inductance)
        self.assertAlmostEqual(ccm_output, 1.5)
        self.assertAlmostEqual(ccm_output / (4 / 3) - half, 0)
        self.assertGreater(ccm_output / 1.0 - half, 0)

    def test_dcm_boost_diode_charge_and_gain(self):
        vin, duty, inductance, period, load = 3.0, 0.1, 10e-6, 10e-6, 28.125
        k = 2 * inductance / (period * load)
        self.assertLess(k, duty * (1 - duty) ** 2)
        peak = vin * duty * period / inductance

        def diode_fraction(vout):
            if vout <= vin:
                raise ValueError("inductor current cannot decay")
            diode_time = inductance * peak / (vout - vin)
            if diode_time >= (1 - duty) * period:
                raise ValueError("missing zero-current interval")
            if not math.isclose(peak * diode_time / 2, vout / load * period, rel_tol=1e-12):
                raise ValueError("output charge mismatch")
            return diode_time / period

        root = vin * (1 + math.sqrt(1 + 4 * duty**2 / k)) / 2
        linear = vin * (0.5 + duty / math.sqrt(k))
        self.assertAlmostEqual(root, 3.375)
        self.assertAlmostEqual(linear, 2.625)
        self.assertAlmostEqual(peak, 0.3)
        diode = diode_fraction(root)
        self.assertAlmostEqual(diode, 0.8)
        self.assertAlmostEqual(1 - duty - diode, 0.1)
        self.assertAlmostEqual(root / load, 0.12)
        input_current = peak * (duty + diode) / 2
        self.assertAlmostEqual(input_current, 0.135)
        self.assertAlmostEqual(vin * input_current, root**2 / load)
        for invalid in (linear, 3.2, input_current * load):
            with self.assertRaises(ValueError):
                diode_fraction(invalid)

    def test_dcm_buck_ripple_same_peak(self):
        vin, vout, period, capacitance = 8.0, 2.0, 8e-6, 80e-6

        def swing(inductance, on, load):
            peak = (vin - vout) * on / inductance
            fall = inductance * peak / vout
            active = (on + fall) / period
            current = vout / load
            if not 0 < active < 1 or not math.isclose(current, peak * active / 2):
                raise ValueError("requires a periodic pulse with a zero-current interval")
            # Integrate the capacitor current, splitting ramps at both zero crossings.
            charge = [0.0]
            for dt, start, end in ((on, 0, peak), (fall, peak, 0), (period - on - fall, 0, 0)):
                a, b = start - current, end - current
                initial = charge[-1]
                if a * b < 0:
                    charge.append(initial + dt * a**2 / (2 * (a - b)))
                charge.append(initial + dt * (a + b) / 2)
            self.assertAlmostEqual(charge[-1], 0, delta=1e-18)
            ripple = (max(charge) - min(charge)) / capacitance
            self.assertAlmostEqual(ripple, current * period * (1 - active / 2) ** 2 / capacitance)
            self.assertAlmostEqual(peak, 1.6)
            return ripple

        first = swing(3.75e-6, 1e-6, 5)
        second = swing(1.875e-6, 0.5e-6, 10)
        self.assertAlmostEqual(first, 0.0225)
        self.assertAlmostEqual(second, 0.0153125)
        def same_peak(active):
            return swing(7.5e-6 * active, period * active / 4, 2.5 / active)

        low = same_peak(8 / 19)
        self.assertAlmostEqual(low, same_peak(18 / 19))
        self.assertLess(low, same_peak(2 / 3))
        ccm = 1.6 * period / (8 * capacitance)
        self.assertAlmostEqual(ccm, 0.020)
        self.assertLess(second, ccm)
        self.assertLess(ccm, first)
        with self.assertRaises(ValueError):
            swing(3.75e-6, 1e-6, 10)
        with self.assertRaises(ValueError):
            swing(7.5e-6, 2e-6, 2.5)

    def test_pdn_differential_bias_discharge(self):
        import math
        from decimal import Decimal

        start, minimum = 2.0, 1.8
        initial, scale, charge = 1e-6, 1.0, 100e-9

        def discharge(cd, q):
            # Trapezoids integrate each of these linear branches exactly.
            def removed(drop):
                return (cd(start) + cd(start - drop)) * drop / 2

            lo, hi = 0.0, start - minimum
            # The endpoint itself belongs to the measured interval.
            width = Decimal(str(start)) - Decimal(str(minimum))
            capacity = width * (Decimal(str(cd(start))) + Decimal(str(cd(minimum)))) / 2
            if Decimal(str(q)) == capacity:
                return hi
            if not 0 <= Decimal(str(q)) < capacity:
                raise ValueError("outside measured bias interval")
            for _ in range(50):
                mid = (lo + hi) / 2
                if removed(mid) < q:
                    lo = mid
                else:
                    hi = mid
            return (lo + hi) / 2

        def flat(v):
            return initial

        def sloped(v):
            return initial * (1 + (start - v) / scale)

        self.assertEqual(flat(start), sloped(start))
        drop = discharge(sloped, charge)
        expected = scale * (math.sqrt(1 + 2 * charge / (initial * scale)) - 1)
        self.assertAlmostEqual(drop, expected, places=13)
        self.assertAlmostEqual(drop, 0.095445115, places=9)
        self.assertLess(drop, 0.098)
        self.assertAlmostEqual(discharge(flat, charge), 0.100)
        self.assertGreater(discharge(flat, charge), 0.098)
        for curve, limit in ((flat, 200e-9), (sloped, 220e-9)):
            self.assertEqual(discharge(curve, limit), start - minimum)
            for outside in (-1e-9, math.nextafter(limit, math.inf), 221e-9, 250e-9):
                with self.assertRaises(ValueError):
                    discharge(curve, outside)

    def test_pdn_change_one_branch_inductance(self):
        import math

        def peak(large, small, step):
            def magnitude(f):
                s = 1j * math.tau * f
                a = 0.005 + s * large + 1 / (s * 100e-9)
                b = 0.005 + s * small + 1 / (s * 25e-9)
                return abs(a * b / (a + b))

            return max((magnitude(f), f) for f in range(10_000_000, 80_000_001, step))

        full, half = 1e-9, 0.5e-9
        self.assertAlmostEqual(full * half / (full + half), 1e-9 / 3, places=16)
        for step in (10_000, 5_000):
            base, f0 = peak(full, full, step)
            large, fa = peak(half, full, step)
            small, fb = peak(full, half, step)
            both, fc = peak(half, half, step)
            self.assertEqual((f0, fa, fb), (25_150_000, 80_000_000, 29_050_000))
            self.assertLessEqual(abs(fc - 35_555_000), step)
            self.assertAlmostEqual(base, 0.902934, places=6)
            self.assertAlmostEqual(large, 0.149627, places=6)
            self.assertAlmostEqual(small, 1.635909, places=6)
            self.assertAlmostEqual(both, 0.45294, places=5)
            self.assertTrue(large < both < base < small)

    def test_pdn_ladder_section_loss_scaling(self):
        import math

        cap, resistance, line_l = 100e-9, 0.010, 1e-9

        def impedance(f, n, section_r, inductance):
            s = 1j * math.tau * f
            half = s * inductance / (2 * n)
            shunt = 1 / (section_r + n / (s * cap))
            # Unit voltage and zero current at the open end. Walk to the pads.
            voltage, current = 1.0, 0.0
            for _ in range(n):
                voltage += half * current
                current += voltage * shunt
                voltage += half * current
            return voltage / current

        def peak(n, section_r, step):
            return max(
                abs(impedance(f, n, section_r, line_l))
                for f in range(40_000_000, 60_000_001, step)
            )

        peaks = {}
        for n, good, copied in ((8, 0.22362, 1.58325), (16, 0.22757, 3.22323)):
            for f in (1e6, 50e6):
                xc = 1 / (1j * math.tau * f * cap)
                self.assertAlmostEqual(impedance(f, n, n * resistance, 0), resistance + xc)
                self.assertAlmostEqual(impedance(f, n, resistance, 0), resistance / n + xc)
            for step in (10_000, 5_000):
                correct = peak(n, n * resistance, step)
                wrong = peak(n, resistance, step)
                self.assertAlmostEqual(correct, good, delta=1e-5)
                self.assertAlmostEqual(wrong, copied, delta=1e-5)
                peaks[n, step] = correct, wrong
        for step in (10_000, 5_000):
            good8, bad8 = peaks[8, step]
            good16, bad16 = peaks[16, step]
            self.assertLess(abs(good16 / good8 - 1), 0.02)
            self.assertGreater(bad16 / bad8, 2)

    def test_pdn_cap_top_transfer_not_driving_point(self):
        import math

        rb, r, inductance, cap = 0.1, 0.01, 1e-9, 100e-9
        board, top = [], []
        for x in (0.95, 1.0, 1.05):
            s = 1j * x / math.sqrt(inductance * cap)
            series = r + s * inductance
            # Normalize the capacitor voltage, then recover the board injection.
            vt = 1.0
            branch = s * cap * vt
            vb = vt + series * branch
            injected = branch + vb / rb
            board.append(abs(vb / injected))
            top.append(abs(vt / injected))
            self.assertAlmostEqual(vb / injected, 1 / (1 / rb + 1 / (series + 1 / (s * cap))))
        self.assertAlmostEqual(board[1], rb * r / (rb + r))
        self.assertAlmostEqual(top[1] / board[1], 10)
        self.assertAlmostEqual(max(board), 0.012970417)
        self.assertAlmostEqual(max(top), 0.095279965)
        self.assertLess(max(board), 0.020)
        self.assertGreater(min(top), 0.020)

    def test_switch_deadtime_clamp_and_polarity(self):
        bus, capacitance = 4.0, 1e-9

        def interval(initial, current, gap):
            if not 0 <= initial <= bus or not gap > 0 or not math.isfinite(current):
                raise ValueError("requires a known current and a both-channels-off interval")
            free = initial - current * gap / capacitance
            end = min(bus, max(0.0, free))
            # Check the charge that each diode must carry after the node reaches its rail.
            distance = initial if current > 0 else bus - initial
            hit = capacitance * distance / abs(current) if current else math.inf
            duration = max(0.0, gap - hit)
            lower = max(0.0, current) * duration
            upper = max(0.0, -current) * duration
            self.assertAlmostEqual(capacitance * (end - initial) + current * gap,
                                   lower - upper, delta=1e-22)
            if lower > 0:
                self.assertAlmostEqual(end, 0.0)
            if upper > 0:
                self.assertAlmostEqual(end, bus)
            return end - initial, lower * 1e9, upper * 1e9

        # Voltage change in V, diode charges in nC. One rail touch has zero duration.
        for start, current, ns, expected in (
            (4, 0.2, 10, (-2, 0, 0)), (4, 0.2, 20, (-4, 0, 0)),
            (4, 0.2, 30, (-4, 2, 0)), (0, -0.2, 20, (4, 0, 0)),
            (0, -0.2, 30, (4, 0, 2)), (0, 0.2, 30, (0, 6, 0)),
            (2, 0.0, 30, (0, 0, 0)),
        ):
            actual = interval(start, current, ns * 1e-9)
            for value, target in zip(actual, expected, strict=True):
                self.assertAlmostEqual(value, target)
        for current, gap in ((math.nan, 10e-9), (0.2, 0.0), (0.2, -1e-9)):
            with self.assertRaises(ValueError):
                interval(4, current, gap)

    def test_switch_overlap_sequence_and_tail(self):
        bus, current = 6.0, 1.2

        def segment(ns, va, vb, ia, ib):
            # Exact product integral for two linear ramps. V A ns gives nJ.
            return ns * (2 * va * ia + va * ib + vb * ia + 2 * vb * ib) / 6

        def clamped_off(rise, fall, at_clamp, remaining):
            if at_clamp != current or remaining != 0:
                raise ValueError("current transfer before clamp or unintegrated tail")
            return bus * current * (rise + fall) / 2

        rise = segment(10, 0, bus, current, current)
        off = rise + segment(20, bus, bus, current, 0)
        on = segment(5, bus, bus, 0, 0.8) + segment(10, bus, 0, 0.8, 0.8)
        self.assertAlmostEqual(off, clamped_off(10, 20, current, 0))
        self.assertAlmostEqual(off, 108)
        self.assertAlmostEqual(on, 36)
        self.assertAlmostEqual((off + on) * 1e-9 / 8e-6, 0.018)
        # Simultaneous opposite ramps would require freewheel current under reverse bias.
        self.assertAlmostEqual(segment(30, 0, bus, current, 0), 36)
        with self.assertRaises(ValueError):
            clamped_off(30, 0, 0.0, 0.0)
        partial = rise + segment(20, bus, bus, current, 0.3)
        tail = segment(40, bus, bus, 0.3, 0)
        self.assertAlmostEqual(partial, 126)
        self.assertAlmostEqual(tail, 36)
        self.assertAlmostEqual(partial + tail, 162)
        with self.assertRaises(ValueError):
            clamped_off(10, 20, current, 0.3)

    def test_switch_recovery_area_and_energy_balance(self):
        vin, current, period, recovery = 5.0, 0.8, 1e-6, 20e-9
        diode_start, diode_end = 0.0, -0.8
        charge = -(diode_start + diode_end) * recovery / 2

        def buck(command, softness):
            duty = command - recovery / period
            if not 0 < duty < command < 1 or softness != 0:
                raise ValueError("requires abrupt recovery and a positive transfer interval")
            return vin * duty, current * duty + (current * recovery + charge) / period

        vout, average = buck(0.4, 0)
        self.assertAlmostEqual(charge * 1e9, 8)
        self.assertAlmostEqual(vout, 1.9)
        self.assertAlmostEqual(average, 0.328)
        switch_start, switch_end = current - diode_start, current - diode_end
        window = vin * (switch_start + switch_end) * recovery / 2
        difference = (vin * average - vout * current) * period
        self.assertAlmostEqual(window * 1e9, 120)
        self.assertAlmostEqual(difference, window, delta=1e-20)
        self.assertAlmostEqual((window - vin * charge) * 1e9, 80)
        self.assertAlmostEqual((difference + window) * 1e9, 240)
        for incorrect in (vin * charge, difference + window):
            self.assertFalse(math.isclose(incorrect, difference))
        for command, softness in ((0.02, 0), (0.01, 0), (0.4, 0.5)):
            with self.assertRaises(ValueError):
                buck(command, softness)

    def test_switch_capacitance_energy_and_discharge_boundary(self):
        c0, scale, bias = 900e-12, 1.0, 3.0

        def stored(voltage):
            u = math.sqrt(1 + voltage / scale)
            return (2 / 3) * c0 * voltage**2 * (u + 2) / (u + 1)**2

        def full_loss(final, recovered):
            if final != 0 or recovered != 0:
                raise ValueError("the entire initial energy is not dissipated here")
            return stored(bias)

        # Independent midpoint sums over voltage, separately for charge and energy.
        count = 16384
        dv = bias / count
        charge = energy = 0.0
        for index in range(count):
            voltage = (index + 0.5) * dv
            dq = c0 * dv / math.sqrt(1 + voltage / scale)
            charge += dq
            energy += voltage * dq
        self.assertAlmostEqual(charge * 1e9, 1.8, delta=1e-8)
        self.assertAlmostEqual(energy, full_loss(0, 0), delta=1e-17)
        self.assertAlmostEqual(energy * 1e9, 2.4, delta=1e-8)
        endpoint = c0 / math.sqrt(1 + bias / scale)
        linear = endpoint * bias**2 / 2
        high_bias = 2 * endpoint * bias**2 / 3
        self.assertAlmostEqual(linear * 1e9, 2.025)
        self.assertAlmostEqual(high_bias * 1e9, 2.7)
        self.assertAlmostEqual(bias * charge * 1e9, 5.4, delta=1e-8)
        self.assertLess(linear, energy)
        self.assertLess(energy, high_bias)
        self.assertAlmostEqual((energy - 0.5e-9) * 1e9, 1.9, delta=1e-8)
        for final, recovered in ((1.0, 0), (0, 0.5e-9)):
            with self.assertRaises(ValueError):
                full_loss(final, recovered)


class KnowledgeReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = shutil.copytree(KNOWLEDGE, Path(folder.name) / "knowledge")

    def edit(self, asset, update):
        path = self.root / asset
        value = json.loads((KNOWLEDGE / asset).read_bytes())
        update(value)
        path.write_text(json.dumps(value))

    def test_navigation_and_test_bindings(self):
        index = navigation()
        self.assertEqual(index["sources"]["smith"]["claims"]["6"], ["PI.PDN.BAND.001", "PI.PDN.PATH.001"])
        for code in ("ti", "smith", "yee", "liebig", "ruehli", "vectorfit"):
            self.assertEqual(index["sources"][code]["unreadRanges"], [])
        self.assertEqual(index["sources"]["pair"]["claims"]["lines 32-49"], ["NUM.COMPARISON.001"])
        self.assertEqual(index["sources"]["pdncn"]["workId"], index["sources"]["pdn5"]["workId"])
        self.assertEqual(index["claims"]["INSULATION.COVERAGE.001"]["status"], "held")
        self.assertEqual(len(index["claims"]), 51)
        self.assertEqual(claim_suite(index).countTestCases(), 51)
        index["claims"]["PI.PDN.BAND.001"]["testIds"] = ["test_missing"]
        with self.assertRaisesRegex(ValueError, "unbound"):
            claim_suite(index)

    def test_fixed_budget_exclusions_and_conflicts(self):
        query = dict(domains=["power", "pi", "thermal"], tags=["task:power_ripple", "phase:model"], limit=1, root=self.root)
        release = knowledge_digest()
        found = recall(release=release, **query)
        self.assertEqual(found["recalled"][0]["authority"], "advisory_only")
        self.assertTrue(found["recalled"][0]["scope"]["exclusions"])
        self.assertIn("budget", {d["reason"] for d in found["dropped"]})
        self.assertIn("thermal", found["missing"])
        self.edit("index/links.json", lambda links: links.update(conflicts=[["PI.PDN.PATH.001", "PI.PDN.BAND.001", "test"]]))
        with self.assertRaisesRegex(ValueError, "stale"):
            recall(release=release, **query)
        manifest = build_manifest(self.root)
        (self.root / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "mismatch"):
            recall(release=release, **query)
        result = recall(release=manifest["release"], **query)
        self.assertEqual({d["id"] for d in result["dropped"] if d["reason"] == "source_conflict"}, {"PI.PDN.PATH.001", "PI.PDN.BAND.001"})
        self.assertEqual(result["missing"], ["pi", "thermal"])

    def test_reject_invalid_queries(self):
        for case in ({"limit": True}, {"limit": 9}, {"limit": -1}, {"domains": "pi"}, {"tags": [" "]}, {"tags": ["x"] * 33}):
            with self.subTest(case=case), self.assertRaises(ValueError):
                recall(**({"domains": ["pi"], "release": knowledge_digest()} | case))

    def test_power_card_dimensions(self):
        from jsonschema import Draft202012Validator

        schema = json.loads((self.root / "schema/knowledge-card-v1.json").read_bytes())
        card = json.loads((self.root / "cards/POWER.RIPPLE.BUCK.001.json").read_bytes())
        validator = Draft202012Validator(schema)
        for quantity, unit in (
            ("inductorValleyCurrent", "A"), ("switchRmsCurrent", "A"), ("dcOutputVoltage", "V"),
            ("criticalLoadResistance", "ohm"), ("zeroCurrentFraction", "1"), ("switchingEnergy", "J"),
        ):
            with self.subTest(quantity=quantity):
                card["scope"].update(quantity=quantity, unit=unit)
                validator.validate(card)
                card["scope"]["unit"] = "V" if unit == "A" else "A"
                self.assertFalse(validator.is_valid(card))

    def test_reject_stale_or_ineligible_claims(self):
        path = "cards/THERM.OBSERVATION.001.json"
        for edit, reason in (
            (lambda c: c.update(statement="changed"), "review"),
            (lambda c: c["sourceRefs"][0].update(physicalPages=[58]), "page"),
            (lambda c: c["sourceRefs"][0].update(printedPages=[57]), "page"),
            (lambda c: c["sourceRefs"][0].update(sha256="0"*64), "source"),
            (lambda c: c["scope"].update(unit="V"), "invalid knowledge card"),
            (lambda c: c.update(author="source_review_b"), "author"),
            (lambda c: c.update(status="retired"), "retired"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.edit(path, edit)
                build_manifest(self.root)

    def test_two_independent_reviews_and_no_safety_admission(self):
        for edit, reason in (
            (lambda r: r.update(reviewer=" SOURCE_REVIEW_B "), "independent"),
            (lambda r: r.update(role="B"), "independent"),
            (lambda r: r["claims"].pop("PI.PDN.BAND.001"), "review"),
            (lambda r: r["claims"]["PI.PDN.BAND.001"].update(decision="hold"), "review"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.edit("reviews/K1-20261229-C.json", edit)
                build_manifest(self.root)
        self.edit("reviews/K1-20261229-C.json", lambda r: None)
        self.edit("reviews/admission.json", lambda d: d["advisories"].insert(1, "INSULATION.COVERAGE.001"))
        with self.assertRaisesRegex(ValueError, "safety"):
            build_manifest(self.root)

    def test_batches_do_not_share_approvals(self):
        def duplicate(admission):
            batch = {key: admission[key] for key in ("batch", "reviews", "advisories")}
            admission.setdefault("additionalBatches", []).append(batch)

        self.edit("reviews/admission.json", duplicate)
        with self.assertRaisesRegex(ValueError, "duplicate review batch"):
            build_manifest(self.root)

        def wrong_batch(admission):
            duplicate(admission)
            admission["additionalBatches"][-1]["batch"] = "unreviewed"

        self.edit("reviews/admission.json", wrong_batch)
        with self.assertRaisesRegex(ValueError, "review batch mismatch"):
            build_manifest(self.root)

    def test_safety_source_cannot_be_relabelled_as_an_ordinary_model(self):
        self.edit("cards/INSULATION.COVERAGE.001.json", lambda c: c.update(status="candidate", domain="si", kind="model"))
        with self.assertRaisesRegex(ValueError, "safety"):
            build_manifest(self.root)

    def test_dynamic_tags_must_use_the_same_vocabulary_as_card_tags(self):
        self.edit("index/links.json", lambda m: m["tags"].update({"PI.PDN.PATH.001": ["decision:pass"]}))
        with self.assertRaisesRegex(ValueError, "tags"):
            build_manifest(self.root)

    def test_reject_duplicate_and_mismatched_pages(self):
        for edit in (
            lambda m: m["readings"].append(m["readings"][0]),
            lambda m: m["readings"][0].update(sha256="0"*64),
            lambda m: m["readings"][0].update(printedPages=[1]),
            lambda m: m["readings"][0]["physicalPages"].__setitem__(0, 0),
        ):
            self.edit("index/readings.json", edit)
            with self.assertRaises(ValueError):
                build_manifest(self.root)
        (self.root / "manifest.json").write_text('{"release": "A", "release": "B"}')
        with self.assertRaisesRegex(ValueError, "duplicate"):
            knowledge_digest(self.root)
