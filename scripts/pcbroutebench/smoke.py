from evaluate import *
from controls import control
out=Path(sys.argv[1])
out.mkdir()
rows=[]
for f in cases():
    n=f['name']; src=Path('fixtures')/n; d=out/n
    b=evaluate(src,d/'base',[],[])
    base=json.loads((d/'base/drc.json').read_text())
    print(n,b['joined'],b['drc_errors'],flush=True)
    for mode in ['straight']+{'ordinary':['open'],'repair':['detour'],'bus16':['via']}.get(n,[]):
        g=control(f,mode)
        r=evaluate(src,d/mode,g['tracks'],g['vias'],base)
        print(mode,r,flush=True)
        rows.append(dict(case=n,control=mode,baseline=b,**r))
        dump(out/'controls.json',rows)
