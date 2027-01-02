import unittest, tempfile, json, os
from pathlib import Path
from fixtures import cases, build, sha, dump
from run import ROOT, normalize, execute, trial
from evaluate import check, evaluate
from controls import control
from compare import report


class RebasedBenchTests(unittest.TestCase):
    def test_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            build(Path(tmp))
            self.assertEqual(sha(Path(tmp) / 'lock.json'), sha(ROOT / 'fixtures-lock.json'))
            for n, m in json.loads((ROOT / 'fixtures-lock.json').read_text()).items():
                self.assertEqual(m, {p.name: sha(p) for p in (Path(tmp) / n).iterdir()})

    def test_bad_geometry(self):
        f = next(cases())
        for t in [['N0000', [0, 1], [1, 2], 240000, 'F.Cu'], ['OTHER', *f['pads']['N0000'], 240000, 'F.Cu'], ['N0000', *f['pads']['N0000'], 240000, 'B.Cu']]:
            with self.assertRaises(ValueError):
                check(f, [t], [])

    def test_normalizers_and_gpuroute_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            f = next(cases())
            src = ROOT / 'fixtures' / f['name']
            n = f['targets'][0]
            a, b = f['pads'][n]
            t = [[n, a, b, 240000, 'F.Cu']]
            x = dict(schema='routeagent.gpuroute.proposal.v1', net=n, layer='F.Cu', stack=f['layers'], fence_nm=f['bounds'], backend='cpu',
                     frozen_input_sha256={'.kicad_pcb': sha(src / 'board.kicad_pcb'), '.kicad_pro': sha(src / 'board.kicad_pro'), '.kicad_dru': None},
                     segments=[dict(a_nm=a, b_nm=b, width_nm=240000)])
            dump(d / 'stdout', x)
            self.assertEqual(normalize(f, 'gpuroute', 'cpu', d, src), (t, []))
            for bad in ('gpu', 'cuda'):
                with self.assertRaises(ValueError):
                    normalize(f, 'gpuroute', bad, d, src)

    def test_process_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            for seconds, mem, expected in [(.1, 2048, 'TIMEOUT'), (5, 1, 'MEMORY_LIMIT')]:
                r = execute([__import__('sys').executable, '-c', 'import time;time.sleep(8)'], Path(tmp), dict(wall_s=seconds, rss_limit_mib=mem))
                self.assertEqual(r['state'], expected)

    def test_real_evaluator_straight_control(self):
        # Real native reopen + version-locked kicad-cli DRC on the straight control of `ordinary`.
        src = ROOT / 'fixtures/ordinary'
        f = next(cases())
        base_dir = Path(tempfile.mkdtemp()) / 'base'
        bm = evaluate(src, base_dir, [], [])
        base = json.loads((base_dir / 'drc.json').read_text())
        self.assertFalse(bm['bench_pass'])
        self.assertEqual(bm['joined'], 0)
        c = control(f, 'straight')
        r = evaluate(src, base_dir.parent / 'straight', c['tracks'], c['vias'], base)
        self.assertTrue(r['bench_pass'], r)
        self.assertEqual((r['joined'], r['new_errors'], r['new_findings']), (1, 0, 0))

    def test_pair_report_distinguishes_pass_reject_and_na(self):
        rows = []
        for e, st, ok in [('pns', 'BENCH_PASS', True), ('gpuroute', 'BENCH_PASS', True), ('pns', 'REJECTED', False)]:
            pass
        base_row = lambda e, st, ok, i: dict(
            case='ordinary', engine=e, backend_requested='cpu', state=st, repeat=i,
            input_id='in', environment_id='env', candidate=True,
            metrics={'bench_pass': ok, 'wall_s': 1.0, 'added_mm': 16, 'vias': 0}, wall_s=1.0, rss_peak_bytes_sampled=100,
        )
        for i in range(2):
            rows.append(base_row('pns', 'BENCH_PASS', True, i))
            rows.append(base_row('gpuroute', 'BENCH_PASS', True, i))
        rep = list(report(rows))
        self.assertEqual(len(rep), 1)
        self.assertEqual(rep[0]['paired_passes'], 2)
        # wrong state is not a pair pass, and unpaired engine count is not a pair
        rows2 = [base_row('pns', 'REJECTED', False, 0), base_row('gpuroute', 'BENCH_PASS', True, 0), base_row('pns', 'BENCH_PASS', True, 1)]
        self.assertEqual(list(report(rows2))[0]['paired_passes'], 0)


if __name__ == '__main__':
    unittest.main()
