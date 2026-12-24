import json,gzip,csv,statistics as st,collections
from pathlib import Path
root=Path(__file__).resolve().parent
print('pair arm p99_ms blocks_per_s ops | summaries: arm runs p99_list means[p99_ms,blocks_per_s,late_count,switches,missed_seconds] late_counts')
votes=[]
by=collections.defaultdict(list)
for a in ['default','target','adaptive','model']:
 data=[]
 for p in sorted(root.glob('pair-*/'+a)):
  if not (p/'complete.json').exists():continue
  c=json.loads((p/'complete.json').read_text())
  acts=list(map(json.loads,open(p/'actions.jsonl')))
  rows=[int(r['reply_ns'])-int(r['planned_ns']) for r in csv.DictReader(gzip.open(p/'windows.csv.gz','rt'))]
  assert len(rows)==18000 and c['restored'] and len(acts)==360 and c['p99_ms']==sorted(rows)[17819]/1e6
  print(p.parent.name,a,c['p99_ms'],round(c['blocks_per_s']),c['worker_ops'])
  sw=sum(x['decision']['action']=='switch' for x in acts)
  data.append([c['p99_ms'],c['blocks_per_s'],sum(t>2500000 for t in rows),sw,sum(json.loads(x)['p99_ms']>2.5 for x in open(p/'windows.jsonl'))])
  if a=='model':
   vs=list(map(json.loads,open(p/'model.jsonl')))
   votes+=vs
   for x in vs:
    assert acts[x['applied_vote_interval']]['decision']['desired']==x['choice']
   for j,x in enumerate(acts):
    key='initial' if j<=vs[0]['applied_vote_interval'] else x['decision']['before']
    by[key]+=rows[j*50:j*50+50]
 assert len(data)==5
 print(a,len(data),[round(r[0],3) for r in data],[round(st.mean(x),5) for x in zip(*data)],[r[2] for r in data])
print(len(votes),collections.Counter(x['choice'] for x in votes),st.median(x['seconds'] for x in votes))
for k,r in by.items():print(k,len(r),sum(t>2500000 for t in r))
