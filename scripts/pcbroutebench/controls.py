from fixtures import *
def control(f,mode):
    t=[];v=[]
    for n in f['targets']:
        a,b=f['pads'][n]
        path=[a,b]
        if mode=='open': path=[a,[a[0]+1000000,a[1]]]
        elif mode=='via':
            p=point(6,4);q=point(18,4)
            v.extend([[n,x,0,3,400000,150000] for x in [p,q]])
            t.extend([[n,x,y,240000,l] for x,y,l in [(a,p,'F.Cu'),(p,q,'B.Cu'),(q,b,'F.Cu')]])
            break
        elif mode=='detour': path=[point(8,10),point(10,8),point(14,8),point(16,10)]
        t.extend([[n,x,y,240000,'F.Cu'] for x,y in zip(path,path[1:])])
    return dict(tracks=t,vias=v)
if __name__=='__main__':
    import sys
    print(json.dumps(control(json.loads(Path('case.json').read_text()),sys.argv[1])))
