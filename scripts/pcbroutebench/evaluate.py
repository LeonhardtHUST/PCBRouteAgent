"""Rebased v1 evaluator: identical geometry scope, DRC multiset delta and bench_pass rule.

Rebase deltas from recovered PCBRouteBench v1 (zip sha256 1bea10ab...):
- Native reopen uses kicad_rl_router via inspect_board.py instead of the SWIG `_pcbnew`
  module (not installed on this host), and also verifies pad positions unchanged.
- KiCad DRC runs through `kicad-cli` resolved on PATH (here a wrapper to Windows KiCad
  10.0.7). Instead of hardcoding '10.0.8', every run locks BENCH_KICAD_CLI_VERSION at
  campaign start and rejects any candidate/baseline DRC from a different version.
"""
from fixtures import *
from collections import Counter
import math, os, sys, subprocess, shutil


def check(f, t, v):
    ls = f['layers']
    def pt(p, r):
        return type(p) == list and len(p) == 2 and all(type(x) == int and r <= x <= lim - r for x, lim in zip(p, f['bounds'][2:]))
    for n, a, b, w, l in t:
        if n not in f['targets'] or l not in (ls if len(ls) > 2 else ls[:1]) or a == b or type(w) != int or w != 240000 or not pt(a, w // 2) or not pt(b, w // 2):
            raise ValueError('track scope')
    for n, p, i, j, d, h in v:
        if n not in f['targets'] or len(ls) != 4 or not all(type(x) == int for x in (i, j, d, h)) or not 0 <= i < j < 4 or (d, h) != (400000, 150000) or not pt(p, d // 2):
            raise ValueError('via scope')
    if len(set(map(str, v))) != len(v) or len({(n, *sorted((tuple(a), tuple(b))), l) for n, a, b, w, l in t + f['fixed']}) != len(t + f['fixed']):
        raise ValueError('duplicate')


def markers(r):
    return Counter((m['severity'], m['type'], tuple(sorted((x.get('uuid', ''), str(x.get('pos'))) for x in m['items']))) for m in r['violations'])


def evaluate(src, d, t, v, base=None):
    f = json.loads((src / 'case.json').read_text())
    check(f, t, v)
    d.mkdir(parents=True, exist_ok=True)
    for file in ['board.kicad_pro', 'case.json']:
        shutil.copyfile(src / file, d / file)
    p = d / 'board.kicad_pcb'
    p.write_text(board(f, t, v))
    if base is None and sha(p) != sha(src / p.name):
        raise ValueError('baseline drift')
    env = os.environ.copy()
    subprocess.run([env.get('KPY', sys.executable), '-B', str(Path(__file__).with_name('inspect_board.py').resolve()), str(d.resolve())], check=True, timeout=120, env=env)
    a = json.loads((d / 'reopened.json').read_text())
    if sorted(a['tracks']) != sorted(f['fixed'] + t) or sorted(a['vias']) != sorted(v):
        raise ValueError('native geometry drift')
    expected_pads = {k: sorted(vv) for k, vv in f['pads'].items()}
    if {k: sorted(vv) for k, vv in a['pads'].items()} != expected_pads:
        raise ValueError('pads changed')
    subprocess.run(['kicad-cli', 'pcb', 'drc', '--all-track-errors', '--format', 'json', '-o', str(d / 'drc.json'), str(p)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, env=env)
    r = json.loads((d / 'drc.json').read_text())
    lock_ver = os.environ.get('BENCH_KICAD_CLI_VERSION')
    if lock_ver and r['kicad_version'] != lock_ver:
        raise ValueError(f"kicad-cli version drift: {r['kicad_version']} != {lock_ver}")
    m = markers(r)
    new = m - markers(base) if base is not None else Counter()
    err = sum(q for k, q in m.items() if k[0] == 'error')
    opens = len(r['unconnected_items'])
    clean = len(a['joined']) == len(f['targets']) and not opens and not m
    return dict(joined=len(a['joined']), targets=len(f['targets']), unconnected_markers=opens,
                drc_errors=err, drc_warnings=m.total() - err, new_errors=sum(q for k, q in new.items() if k[0] == 'error'),
                new_findings=new.total(), added_mm=round(sum(math.dist(x, y) for n, x, y, w, l in t) / U, 6),
                vias=len(v), bench_pass=clean and base is not None, board_sha256=sha(p), kicad_version=r['kicad_version'])
