import hashlib,json,uuid
from pathlib import Path

U=1000000
RULE=dict(track_width=.24,clearance=.20,via_diameter=.40,via_drill=.15)
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,x): p.write_text(json.dumps(x,sort_keys=True,indent=2,allow_nan=False)+'\n')
def xy(p): return ' '.join(str(v/U) for v in p)
def point(x,y): return [round(x*U),round(y*U)]
def cases():
    for name in ['ordinary','ordinary-block','bga-edge','bga-inner','repair','bus16','bus64','bus64-cross','bus1024']:
        bus=name.startswith('bus')
        n=int(name[3:].split('-')[0]) if bus else 1
        layers=['F.Cu']+(['In1.Cu','In2.Cu'] if bus else [])+['B.Cu']
        pads={}; fixed=[]
        w,h=24,20
        if bus:
            # 32 independent banks for large arrays, each with 32 pairs
            cols=32 if n==1024 else 1
            rows=n//cols
            w,h=cols*24,8+rows*1.6
            for i in range(n):
                c,r=divmod(i,rows)
                pads[f'N{i:04}']=[point(4+c*24,4+r*1.6),point(20+c*24,4+(rows-1-r if 'cross' in name else r)*1.6)]
        else:
            pads['N0000']=[point(4,10),point(20,10)]
            if name=='ordinary-block': pads['OBS']=[point(12,10)]
            if name.startswith('bga'):
                a=4 if name.endswith('edge') else 2
                pads['N0000'][0]=point(6+a*1.2,10)
                for i in range(5):
                    for j in range(5):
                        if (i,j)!=(a,2): pads[f'B{i}{j}']=[point(6+i*1.2,7.6+j*1.2)]
            if name=='repair':
                fixed=[['N0000',point(4,10),point(8,10),240000,'F.Cu'],['N0000',point(16,10),point(20,10),240000,'F.Cu']]
                pads['KEEP']=[point(12,10)]
        yield dict(name=name,pads=pads,fixed=fixed,layers=layers,targets=sorted(k for k,v in pads.items() if len(v)==2),
                   bounds=[0,0,*point(w,h)],rules=RULE,wall_s=45,rss_limit_mib=2048,threads=1,
                   engines=['pns','orthoroute'] if bus else ['pns','gpuroute'])
def board(f,t=(),v=()):
    def uid(s): return str(uuid.uuid5(uuid.NAMESPACE_URL,f['name']+'/'+s))
    nets={k:i+1 for i,k in enumerate(sorted(f['pads']))}
    lines=['(kicad_pcb (version 20240108) (generator pcbnew) (general (thickness 1.6)) (paper "A4") (layers']
    for i,l in enumerate(f['layers']): lines.append(f'({31 if l=="B.Cu" else i} "{l}" signal)')
    lines+=['(44 "Edge.Cuts" user)) (setup (pad_to_mask_clearance 0))',f'(gr_rect (start 0 0) (end {xy(f["bounds"][2:])}) (stroke (width 0.05) (type default)) (fill none) (layer "Edge.Cuts") (uuid "{uid("edge")}"))']
    for k,i in nets.items():
        lines.append(f'(net {i} "{k}")')
        for j,p in enumerate(f['pads'][k]):
            r=f'J{i*2+j}'
            lines.append(f'''(footprint "BenchPad" (layer "F.Cu") (uuid "{uid(r)}") (at {xy(p)})
(property "Reference" "{r}" (at 0 0) (layer "F.SilkS") hide (effects (font (size 1 1) (thickness 0.15))))
(attr smd exclude_from_pos_files exclude_from_bom)
(pad "1" smd circle (at 0 0) (size 0.6 0.6) (layers "F.Cu") (net {i} "{k}") (uuid "{uid(r+'p')}")))''')
    for i,(k,a,b,width,l) in enumerate(f['fixed']+list(t)):
        lock='(locked yes)' if i<len(f['fixed']) else ''
        lines.append(f'(segment (start {xy(a)}) (end {xy(b)}) (width {width/U}) (layer "{l}") {lock} (net {nets[k]}) (uuid "{uid("s"+str(i))}"))')
    for i,(k,p,a,b,d,h) in enumerate(v):
        ls=f['layers']
        kind='' if (a,b)==(0,len(ls)-1) else ('blind' if a==0 or b==len(ls)-1 else 'buried')
        lines.append(f'(via {kind} (at {xy(p)}) (size {d/U}) (drill {h/U}) (layers "{ls[a]}" "{ls[b]}") (net {nets[k]}) (uuid "{uid("v"+str(i))}"))')
    return '\n'.join(lines+[')'])
def orp(f):
    assert not f['fixed'] and 'orthoroute' in f['engines']
    pads=[]; nets=[]
    for idx,k in enumerate(f['targets'],1):
        terms=[]
        for j,(x,y) in enumerate(f['pads'][k]):
            p=dict(x=x/U,y=y/U); ref=f'J{idx*2+j}'; key=ref+'@1'
            terms.append(dict(pad_id=key,position=p,layer='F.Cu'))
            pads.append(dict(id=key,net_name=k,net_id=k,shape='circle',angle=0,position=p,size=dict(width=.6,height=.6),drill_size=None,layer='F.Cu',component_ref=ref,pad_number='1'))
        nets.append(dict(name=k,id=k,netclass='Default',terminals=terms,pad_count=2,is_routable=True))
    w,h=f['bounds'][2:]
    return dict(format_version='1.0',metadata={},board=dict(bounds=dict(x_min=0,y_min=0,x_max=w/U,y_max=h/U,width=w/U,height=h/U),layer_count=len(f['layers']),thickness=1.6),
        layers=[dict(name=l,stackup_position=i,is_routing_layer=True,type='signal',id=i) for i,l in enumerate(f['layers'])],
        grid_parameters=dict(grid_pitch=.4,coordinate_system='PCB coordinates in millimeters'),
        drc_rules=dict(default=RULE,netclasses={},min_values=RULE),nets=nets,pads=pads)
def build(root):
    manifest={}
    for f in cases():
        d=root/f['name']; d.mkdir(parents=True)
        dump(d/'case.json',f)
        (d/'board.kicad_pcb').write_text(board(f))
        dump(d/'board.kicad_pro',dict(meta=dict(version=1,filename='board.kicad_pro'),
            board=dict(design_settings=dict(rules=dict(min_clearance=.2,min_track_width=.24,min_via_diameter=.4,min_through_hole_diameter=.15,min_via_annular_width=.1,min_copper_edge_clearance=.2))),
            net_settings=dict(classes=[dict(name='Default',track_width=.24,clearance=.2,via_diameter=.4,via_drill=.15)],meta=dict(version=3))))
        if 'orthoroute' in f['engines']: dump(d/'board.ORP',orp(f))
        manifest[d.name]={p.name:sha(p) for p in sorted(d.iterdir())}
    dump(root/'lock.json',manifest)
if __name__=='__main__': build(Path('fixtures'))
