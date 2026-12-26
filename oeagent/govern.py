"""Reversible control for a single user-selected leaf cgroup. No host-wide writes."""
from contextlib import contextmanager
import fcntl
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from .linux import CGROOT, group_path
from .workloads import group_snapshot, group_features, plan

class Lease:
    def __init__(self, path):
        self.group=group_path(path);self.fd=None;self.original=self.current=None
        # Directory flock does not create files in cgroupfs. Refuse ancestor/system groups.
        if not self.group.name.startswith('oeagent-') or any(p.is_dir() for p in self.group.iterdir()):
            raise ValueError('只能接管以 oeagent- 开头的独立叶工作组。')
        self.fd=os.open(self.group,os.O_DIRECTORY|os.O_RDONLY)
        try:
            fcntl.flock(self.fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.original=self.current=self.read()
        except BaseException: os.close(self.fd);self.fd=None;raise
    def read(self):return int((self.group/'cpu.weight').read_text())
    # 写入前核对上次确认的值，写入后回读；若其他控制器已修改权重，则拒绝覆盖。
    def set(self,val):
        before=self.read()
        if before!=self.current:raise RuntimeError('权重被其他程序修改，已停止写入。')
        if not 1<=val<=10000:raise ValueError('权重越界。')
        if val!=before:
            (self.group/'cpu.weight').write_text(str(val));self.current=val
        actual=self.read()
        if actual!=val:raise RuntimeError('权重回读与目标不一致。')
        return actual
    # 恢复也须经过同一套所有权检查，不能在退出时盲写原始权重。
    def restore(self):
        try:return self.set(self.original)
        finally:
            if self.fd is not None:os.close(self.fd);self.fd=None


def control(group,seconds,stop,emit,mode=lambda:'auto',interval=.35):
    """Two matching class votes before writes; deadband suppresses noise between windows."""
    if not .05<=interval<=2 or not 1<=seconds<=300:raise ValueError('观察时间为 1–300 秒。')
    lease=Lease(group);prev=None;votes=0;last_write=-1e9;started=time.monotonic();deadline=started+seconds
    try:
        emit(dict(event='start',group=lease.group.name,weight=lease.original))
        a=group_snapshot(lease.group)
        while not stop.is_set():
            remaining=deadline-time.monotonic()
            if remaining<.03 or stop.wait(min(interval,remaining)):break
            b=group_snapshot(lease.group);f=group_features(a,b);a=b
            current_mode=mode();p=plan(f,lease.original,current_mode);key=(p.kind,p.profile,current_mode)
            votes=votes+1 if key==prev else 1;prev=key
            before=lease.read();now=time.monotonic();action='observe'
            if before!=lease.current: raise RuntimeError('检测到外部修改，保留外部权重。')
            # Idle must go back exactly to baseline; updates are proportional to observed demand.
            if votes>=2 and now-last_write>=.7 and (abs(p.weight-before)>=10 or (p.weight==lease.original and before!=p.weight)):
                lease.set(p.weight);last_write=now;action='write'
            emit(dict(event=action,t=round(now-started,3),kind=p.kind,profile=p.profile,cores=round(f.cores,3),
                      context_switches_s=round(f.voluntary,2),cpu_psi=round(f.cpu_wait,4),io_psi=round(f.io_wait,4),
                      members=len(b[2]),before=before,target=p.weight,actual=lease.read(),mode=current_mode))
    finally:
        restored=lease.restore();emit(dict(event='restore',weight=restored))


@contextmanager
def trial_group(kind, partial=False):
    if kind not in ('cpu','latency','mixed'):raise ValueError('可选 cpu、latency、mixed。')
    p=Path(tempfile.mkdtemp(prefix='oeagent-job-',dir=CGROOT)); child=None
    try:
        cmd = [sys.executable, '-B', '-m', 'oeagent.trial_worker', str(p), kind]
        if partial:
            cmd.append('--partial')
        child=subprocess.Popen(cmd,
                cwd=Path(__file__).resolve().parents[1],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        # Wait for the child's own cgroup join before starting telemetry. Never move unrelated PIDs.
        import selectors
        with selectors.DefaultSelector() as sel:
            sel.register(child.stdout,selectors.EVENT_READ)
            if not sel.select(4) or child.stdout.readline().strip()!='ready':raise RuntimeError('工作进程未能加入专用工作组。')
        yield p, child
        if child.poll() not in (None,0):raise RuntimeError('工作进程异常退出。')
    finally:
        if child:
            if child.poll() is None:child.terminate()
            try:child.wait(timeout=2)
            except subprocess.TimeoutExpired:child.kill();child.wait()
            child.stdout.close()
        for i in range(10):
            try:p.rmdir();break
            except OSError:
                if i==9:raise
                time.sleep(.03)


def field_trial(kind, stop, emit, mode=lambda:'auto'):
    with trial_group(kind) as (group, _):
        control(group, 7 if kind == 'mixed' else 4, stop, emit, mode)


def describe(ev):
    if ev['event']=='start': return f"工作组 {ev['group']} · 初始权重 {ev['weight']}"
    if ev['event']=='restore': return f"已恢复原始权重，内核回读 {ev['weight']}。"
    return (f"{ev['kind']}  ·  {ev['cores']:.2f} 核 / 主动切换 {ev['context_switches_s']:.0f} 次/s\n"
            f"    cpu.weight   原值 {ev['before']} → 目标 {ev['target']}  |  内核回读 {ev['actual']}")
