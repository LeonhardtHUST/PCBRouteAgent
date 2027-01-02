"""Rebased PCBRouteBench v1 runner on current Agent lceda head.

Keeps v1 fixtures, locks, trial states, budget/RSS/time sampling, rotation and result
schema (`pcbbench.v1`). Adds provenance fields to environment.json and requires a
passing native PNS selfcheck artifact (PNS_SELF_CHECK path) instead of a bare flag.
"""
from evaluate import *
import argparse, signal, time, platform, psutil, itertools, hashlib

ROOT = Path(__file__).resolve().parent


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


def command(f, e, b):
    if e == 'control':
        return [sys.executable, str(ROOT / 'controls.py'), 'straight']
    if e == 'pns':
        return [sys.executable, '-B', str(ROOT / 'pns.py')]
    if e == 'gpuroute':
        return ['routeagent-gpuroute-propose', 'board.kicad_pcb', '--net', f['targets'][0], '--layer', 'F.Cu', '--stack', *f['layers'], '--fence', *[str(x / U) for x in f['bounds']], '--backend', b, '--timeout', '60']
    raise ValueError('orthoroute is outside this rebase runner; run its dedicated subset separately')


def normalize(f, e, b, d, src):
    x = json.loads((d / ('pns.json' if e == 'pns' else 'stdout')).read_text())
    if e == 'gpuroute':
        n = f['targets'][0]
        if (x['schema'] != 'routeagent.gpuroute.proposal.v1' or x['net'] != n or x['layer'] != 'F.Cu' or x['stack'] != f['layers'] or x['fence_nm'] != f['bounds'] or x['backend'] != b or x['frozen_input_sha256'] != {'.kicad_pcb': sha(src / 'board.kicad_pcb'), '.kicad_pro': sha(src / 'board.kicad_pro'), '.kicad_dru': None}):
            raise ValueError('gpuroute binding')
        return [[n, z['a_nm'], z['b_nm'], z['width_nm'], 'F.Cu'] for z in x['segments']], []
    return x['tracks'], x['vias']


def execute(cmd, d, f, sample_gpu=False):
    env = os.environ.copy()
    for k in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'RAYON_NUM_THREADS'):
        env[k] = '1'
    env['PYTHONHASHSEED'] = '0'
    gpu_idle = None
    gpu_proc = None
    gpu_lines = []
    if sample_gpu and shutil.which('nvidia-smi'):
        gpu_idle = int(subprocess.check_output(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits'], text=True).splitlines()[0].strip())
        gpu_proc = subprocess.Popen(['nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits', '-lms', '50'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    start = time.monotonic()
    peak = 0
    gpu_peak = None
    state = None
    try:
        with (d / 'stdout').open('wb') as out, (d / 'stderr').open('wb') as err:
            p = subprocess.Popen(cmd, cwd=d, env=env, start_new_session=True, preexec_fn=lambda: os.sched_setaffinity(0, {min(os.sched_getaffinity(0))}), stdout=out, stderr=err)
            try:
                proc = psutil.Process(p.pid)
                while p.poll() is None:
                    rss = 0
                    try:
                        for q in [proc] + proc.children(recursive=True):
                            try:
                                rss += q.memory_info().rss
                            except psutil.NoSuchProcess:
                                pass
                    except psutil.NoSuchProcess:
                        pass
                    peak = max(peak, rss)
                    if gpu_proc is not None and gpu_proc.stdout is not None:
                        import select
                        while select.select([gpu_proc.stdout], [], [], 0)[0]:
                            line = gpu_proc.stdout.readline()
                            if not line:
                                break
                            try:
                                val = int(line.strip())
                                gpu_peak = val if gpu_peak is None else max(gpu_peak, val)
                            except ValueError:
                                pass
                    if time.monotonic() - start >= f['wall_s']:
                        state = 'TIMEOUT'
                    elif rss > f['rss_limit_mib'] * 2 ** 20:
                        state = 'MEMORY_LIMIT'
                    if state:
                        break
                    time.sleep(.02)
            finally:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
    finally:
        if gpu_proc is not None:
            gpu_proc.terminate()
            try:
                gpu_proc.wait(timeout=3)
            except Exception:
                gpu_proc.kill()
    dt = time.monotonic() - start
    if not state and dt >= f['wall_s']:
        state = 'TIMEOUT'
    if not state and p.returncode:
        state = 'ENGINE_ERROR'
    return dict(wall_s=round(dt, 6), rss_peak_bytes_sampled=peak or None, exit_code=p.returncode, state=state or 'OUTPUT',
                gpu_mem_idle_before_mib=gpu_idle, gpu_mem_peak_mib=gpu_peak)


def pns_selfcheck_valid():
    path = os.environ.get('PNS_SELF_CHECK')
    if os.environ.get('PNS_READY') != '1' or not path or not Path(path).is_file():
        return False
    try:
        doc = json.loads(Path(path).read_text())
    except Exception:
        return False
    build_dir = os.environ.get('PCBWORLD_KICAD_RL_BUILD_DIR', '')
    stamp = Path(build_dir, 'pcbnew/python/rl/ENGINE_CPP_HASH')
    stamp_txt = stamp.read_text().strip() if stamp.exists() else None
    return doc.get('pass') is True and doc.get('agent_git_head') == os.environ.get('AGENT_GIT_HEAD') and doc.get('engine_cpp_hash') == stamp_txt and doc.get('pcbworld_root') == os.environ.get('PCBWORLD_ROOT')


def trial(f, e, b, d, src, base, r):
    if (e != 'control' and e not in f['engines']) or (b != 'cpu' and not (e == 'gpuroute' and b in ['cuda', 'hip'] or e == 'orthoroute' and b == 'gpu')):
        r.update(state='NOT_APPLICABLE')
        return
    if (e in ['gpuroute', 'orthoroute'] and not shutil.which('routeagent-' + e + '-propose')) or (e == 'pns' and not pns_selfcheck_valid()):
        r.update(state='UNAVAILABLE')
        return
    shutil.copytree(src, d)
    cmd = command(f, e, b)
    r.update(argv=cmd, **execute(cmd, d, f, sample_gpu=(b in ('cuda', 'gpu'))))
    if r['state'] != 'OUTPUT':
        return
    r['state'] = 'INVALID_OUTPUT'
    t, v = normalize(f, e, b, d, src)
    if not t:
        r.update(state='NO_CANDIDATE')
        return
    check(f, t, v)
    dump(d / 'geometry.json', dict(tracks=t, vias=v))
    r.update(candidate=True, state='EVALUATOR_ERROR')
    metrics = evaluate(src, d / 'audit', t, v, base)
    r.update(metrics=metrics, state='BENCH_PASS' if metrics['bench_pass'] else 'REJECTED')
    r['backend_verified'] = True if e == 'gpuroute' else False
    if b in ('cuda', 'gpu'):
        r['vram_bytes'] = (r.get('gpu_mem_peak_mib') * 2 ** 20) if r.get('gpu_mem_peak_mib') is not None else None
        r['vram_scope'] = 'device-wide memory.used peak sampled by nvidia-smi; not process-exclusive'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('out', type=Path)
    p.add_argument('--cases', nargs='+', choices=[x['name'] for x in cases()])
    p.add_argument('--engines', nargs='+', choices=['control', 'pns', 'gpuroute'], default=['pns', 'gpuroute'])
    p.add_argument('--backend', choices=['cpu', 'gpu', 'cuda', 'hip'], default='cpu')
    p.add_argument('--repeat', type=int, default=1)
    a = p.parse_args()
    if a.repeat < 1:
        p.error('positive repeat required')
    agent_head = os.environ.get('AGENT_GIT_HEAD', '')
    if len(agent_head) != 40:
        p.error('AGENT_GIT_HEAD must be set to the 40-hex Agent commit')
    kcli_ver = subprocess.check_output(['kicad-cli', 'version'], text=True).strip()
    os.environ['BENCH_KICAD_CLI_VERSION'] = kcli_ver
    out = a.out.resolve()
    out.mkdir()
    lock = json.loads((ROOT / 'fixtures/lock.json').read_text())
    stamp_file = Path(os.environ['PCBWORLD_KICAD_RL_BUILD_DIR']) / 'pcbnew/python/rl/ENGINE_CPP_HASH'
    info = dict(
        core=min(os.sched_getaffinity(0)),
        launchers={k: sha(Path(shutil.which(k))) for k in ['routeagent-gpuroute-propose', 'kicad-cli'] if shutil.which(k)},
        platform=platform.platform(), python=sys.version,
        cpu=next((x.strip() for x in Path('/proc/cpuinfo').read_text().splitlines() if x.startswith('model name')), None),
        ram=psutil.virtual_memory().total, host=platform.node(),
        scripts={x.name: sha(x) for x in ROOT.glob('*.py')}, psutil=psutil.__version__,
        agent_git_head=agent_head,
        pcbworld_root=os.environ.get('PCBWORLD_ROOT'),
        engine_build_dir=os.environ.get('PCBWORLD_KICAD_RL_BUILD_DIR'),
        engine_cpp_hash=stamp_file.read_text().strip() if stamp_file.exists() else None,
        kicad_cli_version=kcli_ver,
        gpuroute_version=subprocess.check_output([sys.executable, '-c', "import importlib.metadata as m; print(m.version('gpuroute'))"], text=True).strip(),
        rebase={'from_agent': '49a93ae6258aa9b42fe2bff5012fc4f4f405e363', 'from_zip_sha256': '1bea10abd5dc3770a36b928b425602600543cbf32f0676f378bdcfe8cea52dc4', 'note': 'native kicad_rl_router reopen; version-locked kicad-cli DRC; PNS selfcheck-bound'},
    )
    dump(out / 'environment.json', info)
    for f in cases():
        n = f['name']
        if a.cases and n not in a.cases:
            continue
        src = ROOT / 'fixtures' / n
        if {x.name: sha(x) for x in src.iterdir()} != lock[n] or json.loads((src / 'case.json').read_text()) != f:
            raise ValueError('input drift ' + n)
        baseline = out / n / 'base'
        bm = evaluate(src, baseline, [], [])
        base = json.loads((baseline / 'drc.json').read_text())
        for i in range(a.repeat):
            j = i % len(a.engines)
            for e in a.engines[j:] + a.engines[:j]:
                d = out / n / (e + '-' + str(i))
                r = dict(schema='pcbbench.v1', case=n, engine=e, backend_requested=a.backend, backend_verified=None, vram_bytes=None, repeat=i,
                         input_id=digest(lock[n]), environment_id=digest(info), baseline=bm, candidate=False, metrics=None, production_accepted=False,
                         policy={'control': 'SYNTHETIC'}.get(e, 'BENCH_ONLY'), state='RUN_ERROR')
                try:
                    trial(f, e, a.backend, d, src, base, r)
                except Exception as ex:
                    r['error'] = repr(ex)
                with (out / 'results.jsonl').open('a') as file:
                    print(json.dumps(r), file=file)
                print(n, e, i, r['state'], r.get('error', ''), flush=True)


if __name__ == '__main__':
    main()
