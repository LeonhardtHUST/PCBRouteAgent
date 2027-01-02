"""One deterministic walkaround hop per target on a private copy."""
from fixtures import *
from route_agent.engines.kicad.driver import LazyEngine,KiCadDriver
from route_agent.core.types import MODE_WALKAROUND
import sys
f=json.loads(Path('case.json').read_text())
d=KiCadDriver(LazyEngine(str(Path('board.kicad_pcb').resolve()),str(Path('board.kicad_pro').resolve())))
try:
    nets=d.nets()
    codes={v:k for k,v in nets.items()}
    def tracks():
        if d.e.get_vias(): raise ValueError('unexpected vias')
        return [[nets[x.net_code],point(x.x1_mm,x.y1_mm),point(x.x2_mm,x.y2_mm),round(x.width_mm*U),d.lm.name_from_board(x.layer)] for x in d.e.get_tracks()]
    if sorted(tracks())!=sorted(f['fixed']): raise ValueError('initial copper')
    failures=[]
    for n in f['targets']:
        a,b=f['pads'][n] if not f['fixed'] else (f['fixed'][0][2],f['fixed'][1][1])
        if not d.select_net(codes[n])['ok']: raise RuntimeError('select')
        try:
            if not d.start_route(a[0]/U,a[1]/U,'F.Cu')['ok']:
                failures.append(n)
                continue
            d.set_track_width(.24)
            if not d.route_to(b[0]/U,b[1]/U,MODE_WALKAROUND)['ok']: failures.append(n)
        finally:
            d.cancel_route()
            if not d.deselect_net(codes[n])['ok']: raise RuntimeError('deselect')
    delta=tracks()
    for x in f['fixed']: delta.remove(x)
    dump(Path('pns.json'),dict(tracks=delta,vias=[],failed=failures))
finally: d.close()
