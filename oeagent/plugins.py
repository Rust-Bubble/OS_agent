"""Optional real eBPF sensor and reversible cgroup v2 resource tool."""
import os
from pathlib import Path
import selectors
import subprocess
import time
from .linux import group_path

class EgressTool:
    name='egress'; api_version=1
    def __init__(self, cgroup, helper):
        self.p=subprocess.Popen([str(Path(helper).resolve(strict=True)),str(group_path(cgroup))],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
        try:
            if self.line()!='READY': raise RuntimeError('eBPF helper did not attach')
            self.prev=self.total(); self.t=time.monotonic()
        except BaseException: self.close(); raise
    def line(self):
        with selectors.DefaultSelector() as sel:
            sel.register(self.p.stdout,selectors.EVENT_READ)
            if not sel.select(4): raise RuntimeError('eBPF helper timed out')
        line=self.p.stdout.readline()
        if not line: raise RuntimeError('eBPF helper exited; see stderr')
        return line.strip()
    def total(self): self.p.stdin.write('read\n'); self.p.stdin.flush(); return int(self.line())
    # 将累计出站字节换算为采样速率，区分计数器的总量与供策略使用的流量信号。
    def read(self):
        n=self.total(); t=time.monotonic(); rate=(n-self.prev)/max(t-self.t,1e-9); self.prev,self.t=n,t
        return {'bytes':n,'bytes_per_sec':round(rate,2)}
    def close(self):
        try: self.p.stdin.close()
        except BrokenPipeError: pass
        try: self.p.wait(timeout=2)
        except subprocess.TimeoutExpired: self.p.kill(); self.p.wait()
        self.p.stdout.close()

class WeightTool:
    name='weight'; api_version=1
    def __init__(self, cgroup, weights):
        self.path=group_path(cgroup)/'cpu.weight'; self.original=int(self.path.read_text()); self.last=self.original
        self.weights={k:int(v) for k,v in weights.items()}
        if not all(1<=v<=10000 for v in self.weights.values()): raise ValueError('cpu.weight must be 1..10000')
    def apply(self, profile):
        value=self.weights.get(profile,self.original)
        if int(self.path.read_text()) != self.last: raise RuntimeError('cpu.weight changed externally; refusing to overwrite')
        if value!=self.last:
            self.path.write_text(str(value)); self.last=value
    def read(self): return {'cpu_weight':int(self.path.read_text())}
    # 关闭时处理本次控制的权重；释放逻辑与普通采样分开，避免每次读取都改变资源配置。
    def close(self):
        if self.last!=self.original:
            if int(self.path.read_text())!=self.last: raise RuntimeError('external cpu.weight kept; not restored')
            self.path.write_text(str(self.original)); self.last=self.original
