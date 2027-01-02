"""Aggregate CPU pairs only within a single campaign. Keep all attempts."""
from collections import defaultdict,Counter
import statistics,json,sys
def report(rows):
    groups=defaultdict(dict)
    for r in rows:
        if r['engine']=='control' or r['backend_requested']!='cpu' or r['state']=='NOT_APPLICABLE': continue
        key=(r['case'],r['input_id'],r['environment_id'])
        k=(r['engine'],r['repeat'])
        if k in groups[key]: raise ValueError('duplicate trial')
        groups[key][k]=r
    for (case,inp,env),g in groups.items():
        engines=sorted({e for e,i in g})
        if len(engines)!=2: continue
        paired=[]
        for i in sorted({i for e,i in g}):
            pair=[g.get((e,i)) for e in engines]
            if all(r and r['state']=='BENCH_PASS' and r['metrics']['bench_pass'] for r in pair):
                paired.append(pair)
        summary=dict(case=case,input_id=inp,environment_id=env,paired_passes=len(paired),by_engine={})
        for j,e in enumerate(engines):
            samples=[p[j] for p in paired]
            attempts=[r for (engine,i),r in g.items() if engine==e]
            stats=dict(attempts=len(attempts),states=dict(Counter(x['state'] for x in attempts)),candidates=sum(r['candidate'] for r in attempts))
            if samples:
                for field in ('wall_s','rss_peak_bytes_sampled','added_mm','vias'):
                    values=[(r if field in r else r['metrics'])[field] for r in samples]
                    stats['paired_median_'+field]=statistics.median(values) if None not in values else None
            summary['by_engine'][e]=stats
        yield summary
if __name__=='__main__':
    with open(sys.argv[1]) as fh: print(json.dumps(list(report(map(json.loads,fh))),indent=2))
