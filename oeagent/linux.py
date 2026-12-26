"""Read-only telemetry; no intrusive probes. Target a CPU affinity mask or cgroup v2."""
import os
import platform
import shutil
import time
from pathlib import Path
from .core import Sample

CGROOT = Path('/sys/fs/cgroup')
SCX = Path('/sys/kernel/sched_ext')

# 解析真实路径后只接受 cgroup 根目录下的非根工作组，防止将局部操作扩大到整机。
def group_path(path, root=CGROOT):
    p, root = Path(path).resolve(strict=True), root.resolve(strict=True)
    if root not in p.parents or not (p/'cgroup.procs').is_file(): raise ValueError('require a non-root cgroup v2 directory')
    return p

# 按指定 CPU 汇总累计计数。缺少任何一个 CPU 都拒绝本次观测，避免两端采样范围不同。
def totals(text, cpus):
    total = idle = 0; seen = set()
    for line in text.splitlines():
        f = line.split()
        if not f or not f[0].startswith('cpu') or not f[0][3:].isdigit(): continue
        i = int(f[0][3:]);
        if i not in cpus: continue
        a = list(map(int, f[1:9])); total += sum(a); idle += a[3] + (a[4] if len(a)>4 else 0); seen.add(i)
    if seen != set(cpus): raise RuntimeError('CPU set changed or absent from /proc/stat')
    return total, idle

def psi_total(text):
    for line in text.splitlines():
        if line.startswith('some '): return int(next(x[6:] for x in line.split() if x.startswith('total=')))
    raise ValueError('CPU PSI some/total not found')

def parse_cpus(value):
    cpus = set()
    for part in value.split(','):
        lo, _, hi = part.partition('-'); a,b = int(lo), int(hi or lo)
        if a < 0 or b < a or b > 65535: raise ValueError('invalid CPU range')
        cpus.update(range(a,b+1))
    if not cpus or not cpus.issubset(os.sched_getaffinity(0)): raise ValueError('CPUs outside allowed affinity')
    return cpus

class ProcSensor:
    def __init__(self, registry, cpus=None, cgroup=None):
        self.registry, self.cpus = registry, set(cpus or os.sched_getaffinity(0))
        self.group = group_path(cgroup) if cgroup else None
        self.psi = self.group/'cpu.pressure' if self.group else Path('/proc/pressure/cpu')
    def pressure_counter(self):
        # Some supported kernels or containers do not expose CPU PSI. Keep CPU
        # accounting usable and report zero pressure until the kernel provides it.
        try:
            return psi_total(self.psi.read_text())
        except FileNotFoundError:
            return 0

    def counters(self):
        if self.group:
            d = dict(line.split() for line in (self.group/'cpu.stat').read_text().splitlines())
            return int(d['usage_usec']), 0, self.pressure_counter()
        return (*totals(Path('/proc/stat').read_text(), self.cpus), self.pressure_counter())
    def sample(self, interval):
        if self.group:
            from .workloads import group_snapshot,group_features
            from dataclasses import asdict
            first=group_snapshot(self.group); t=time.monotonic(); time.sleep(interval); woke=time.monotonic()
            features=group_features(first,group_snapshot(self.group)); extras=self.registry.read();extras['workload_features']=asdict(features)
            return Sample(min(1.,features.cores/len(self.cpus)),features.cpu_wait,max(0.,(woke-t-interval)*1000),extras)
        a,b,p = self.counters(); t = time.monotonic(); time.sleep(interval); woke = time.monotonic()
        c,d,q = self.counters(); dt = max(woke-t, 1e-9)
        if self.group: busy = (c-a)/(dt*1e6*len(self.cpus))
        else: busy = (1-(d-b)/(c-a)) if c>a else 0
        clamp = lambda v: min(1.,max(0.,v))
        return Sample(clamp(busy),clamp((q-p)/(dt*1e6)),max(0.,(dt-interval)*1000),self.registry.read())

def doctor():
    def text(p):
        try: return Path(p).read_text().strip()
        except OSError: return None
    return dict(kernel=platform.release(), os_release=text('/etc/os-release'), python=platform.python_version(), uid=os.geteuid(),
        sched_ext_state=text(SCX/'state'), active_ops=text(SCX/'root/ops'), btf=Path('/sys/kernel/btf/vmlinux').is_file(),
        psi=Path('/proc/pressure/cpu').is_file(), controllers=text(CGROOT/'cgroup.controllers'),
        tools={n:shutil.which(n) for n in ('cc','bpftool','scx_simple','scx_lavd','scx_rusty')})
