import sys,time,json,statistics,subprocess,os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path.cwd()/'experiments'))
import redis_interference as ri
from oeagent import model_api as api
root=Path(__file__).resolve().parent
class Online:
    @classmethod
    def for_arm(cls,*args): return cls()
    def __init__(self):
        self.key=api.read_key()
        self.pool=ThreadPoolExecutor(1)
        self.future=None
        self.samples=[]
        self.choice=None
        self.seq=0
    def ask(self,data):
        t=time.monotonic()
        body=dict(model=api.MODEL,stream=False,thinking={'type':'disabled'},max_tokens=64,response_format={'type':'json_object'},messages=[
          dict(role='system',content='Choose Redis service wake scheduling for the next 2 seconds. latency preempts on service wake, throughput queues at head without preemption. Keep Redis request P99 <=2.5 ms and batch >=9000 blocks/s, then maximize batch throughput without violating latency. Input summarizes 50ms windows (50 requests each). Return only JSON {"profile":"latency"} or {"profile":"throughput"}.'),
          dict(role='user',content=json.dumps(data))])
        choice=json.loads(api.post_content(self.key,body))['profile']
        if choice not in ('latency','throughput'):raise ValueError('invalid profile')
        return choice,round(time.monotonic()-t,3)
    def decide(self,s):
        m=s.extras['service']
        self.samples.append(m)
        if self.future and self.future.done():
            self.choice,elapsed=self.future.result()
            self.future=None
            self.seq+=1
            with (Path(sys.argv[-1])/'model.jsonl').open('a') as f:
                print(json.dumps(dict(model=api.MODEL,metrics=self.data,choice=self.choice,seconds=elapsed,applied_vote_interval=m['interval'])),file=f)
        if m['interval']%40==9 and self.future is None:
            x=self.samples[-20:]
            self.data=dict(active=m['active'],windows=len(x),max_p99_ms=max(v['p99_ms'] for v in x),median_p99_ms=statistics.median(v['p99_ms'] for v in x),over_target=sum(v['p99_ms']>2.5 for v in x),batch_blocks_s=statistics.mean(v['blocks_per_s'] for v in x),wait_fraction=statistics.mean(v['wait_fraction'] for v in x))
            self.future=self.pool.submit(self.ask,self.data)
        return self.choice or m['active'],('model vote '+str(self.seq) if self.choice else 'awaiting first response')
    def confirmed(self,d):pass
if __name__=='__main__':
    if len(sys.argv)>1:
        ri.InterferenceSkill=Online
        ri.DYNAMIC_ARMS=(*ri.DYNAMIC_ARMS,'model')
        ri.main()
    else:
        arms=['default','target','adaptive','model']
        for i in range(5):
            for arm in arms[i%4:]+arms[:i%4]:
                out=root/('pair-'+str(i+1))/arm
                if Path('/sys/kernel/sched_ext/state').read_text().strip()!='disabled':raise RuntimeError('busy')
                print(i+1,arm,flush=True)
                subprocess.run([sys.executable,'-B',__file__ if arm=='model' else 'experiments/redis_interference.py','--arm',arm,'--redis-server','/root/redis-check.F8x0/usr/bin/redis-server','--cpu','0','--proxy-cpu','1','--client-cpu','2','--control-cpu','3','--proxy-us','0','--seed',str(4201+i),'--rate','1000','--phase-seconds','6','--target-ms','2.5','--out',str(out)],check=True)
                if arm=='model' and not (out/'model.jsonl').exists():raise RuntimeError('missing votes')

