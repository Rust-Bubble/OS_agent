"""Linux workload discovery and bounded per-cgroup policy synthesis (stdlib only)."""
from dataclasses import dataclass, asdict
from pathlib import Path
import os
import time
from .linux import psi_total

@dataclass(frozen=True)
class Features:
    cores: float      # consumed CPU-seconds / wall second; not whole-machine percent
    voluntary: float # voluntary switches per second, across observed surviving threads
    io_wait: float = 0.0
    cpu_wait: float = 0.0

@dataclass(frozen=True)
class Plan:
    kind: str
    profile: str
    weight: int
    evidence: str


def plan(f, baseline=100, mode='auto'):
    if f.io_wait >= .15 and f.cores < .7:
        kind,profile,scale='I/O 等待','default',1.0
    elif f.voluntary >= 60 and f.cpu_wait >= .10 and f.cores >= .70:
        # A periodic task can share a busy group with CPU-bound threads.
        kind,profile,scale='混合争用','latency',1.5
    elif f.voluntary >= 12 and .015 <= f.cores < .70:
        kind,profile='周期唤醒','latency'
        scale=1.35+min(f.voluntary,200)/200+min(f.cpu_wait,1)*.5
    elif f.cores >= .60:
        kind,profile='计算密集','throughput';scale=1.15+min(f.cores,2)*.35+min(f.cpu_wait,1)*.5
    elif f.cpu_wait>=.15:
        kind,profile='CPU 争用','latency';scale=1.1+min(f.cpu_wait,1)
    else:
        kind,profile,scale='低活动','default',1.0
    if mode!='auto':
        profile=mode; scale={'default':1.,'latency':1.5+min(f.cpu_wait,1),'throughput':1.2+.4*min(f.cores,2)}[mode]
    weight=baseline if scale==1 else max(1,min(10000,round(baseline*scale/5)*5))
    return Plan(kind,profile,weight,f'{f.cores:.2f} 核 · 主动切换 {f.voluntary:.0f} 次/s · CPU 等待 {f.cpu_wait:.1%} · I/O 等待 {f.io_wait:.1%}')


# 线程名可含空格和括号，stat 的数值字段从最后一个右括号之后开始。
def task_stat(tid):
    p=Path('/proc')/str(tid); raw=(p/'stat').read_text(errors='replace'); end=raw.rindex(')'); fields=raw[end+2:].split()
    name=''.join(c for c in raw[raw.index('(')+1:end] if c.isprintable())[:20]
    status=(p/'status').read_text(errors='replace'); switches=next((int(l.split()[1]) for l in status.splitlines() if l.startswith('voluntary_ctxt_switches:')),0)
    return int(fields[19]),int(fields[11])+int(fields[12]),switches,name


def tasks(ids):
    out={}
    for tid in ids:
        try:out[int(tid)]=task_stat(tid)
        except (OSError,ValueError,IndexError):continue
    return out


def top_snapshot():
    # /proc/<pid>/stat CPU usage is process-wide; switch count from status is the leader's.
    ids=[int(p.name) for p in Path('/proc').iterdir() if p.name.isdecimal() and int(p.name)!=os.getpid()]
    return tasks(ids)


def top_rows(a,b,dt):
    rows=[];hz=os.sysconf('SC_CLK_TCK')
    for pid,(start,ticks,ctx,name) in b.items():
        prev=a.get(pid)
        if not prev or prev[0]!=start:continue
        cores=max(0,ticks-prev[1])/hz/dt; rate=max(0,ctx-prev[2])/dt
        f=Features(cores,rate); rows.append((pid,name,f,plan(f)))
    return sorted(rows,key=lambda r:(r[2].cores,r[2].voluntary),reverse=True)


def scan(interval=.35):
    a=top_snapshot();t=time.monotonic();time.sleep(interval);b=top_snapshot()
    return top_rows(a,b,max(time.monotonic()-t,.001))[:5]


def group_snapshot(group):
    """Read monotonic seconds, CPU usage in microseconds, threads and CPU/I/O PSI totals.

    Pressure totals are cumulative microseconds, or None for a missing file.
    """
    usage=dict(line.split() for line in (group/'cpu.stat').read_text().splitlines())
    stats=tasks((group/'cgroup.threads').read_text().split()); now=time.monotonic()
    def psi(name):
        try:return psi_total((group/(name+'.pressure')).read_text())
        except FileNotFoundError:return None
    return now,int(usage['usage_usec']),stats,psi('cpu'),psi('io')


def group_features(a,b):
    """Derive mean cores used, voluntary switches per second and wait fractions.

    Mean cores can exceed one. A missing pressure counter yields a fallback
    fraction of zero for that resource.
    """
    dt=max(.0001,b[0]-a[0]); ctx=0
    for tid,(start,_,n,_) in b[2].items():
        prev=a[2].get(tid)
        if prev and prev[0]==start:ctx+=max(0,n-prev[2])
    def ratio(i):return 0. if None in (a[i],b[i]) else min(1.,max(0,b[i]-a[i])/(dt*1e6))
    return Features(max(0,b[1]-a[1])/(dt*1e6),ctx/dt,ratio(4),ratio(3))
