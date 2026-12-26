"""scx adapter. Foreground schedulers only; no shell commands, no takeover."""
import ctypes
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import signal
import struct
import subprocess
import time
from .core import PROFILES
from .linux import SCX

def load_config(path):
    path = Path(path).resolve(strict=True)
    config = json.loads(path.read_text(encoding='utf-8'))
    for profile in config['profiles'].values():
        if profile.get('scope') == 'partial':
            argv = profile['argv']
            if argv[0].startswith(('./', '../')):
                argv[0] = str((path.parent / argv[0]).resolve())
    return config


def join_partial():
    # SCHED_EXT is policy 7 in the Linux UAPI. Only the caller opts in.
    policy = getattr(os, 'SCHED_EXT', 7)
    os.sched_setscheduler(0, policy, os.sched_param(0))
    if os.sched_getscheduler(0) != policy:
        raise RuntimeError('kernel did not accept SCHED_EXT')


def task_enabled(pid):
    with open(f'/proc/{pid}/sched') as stream:
        for line in stream:
            name, _, value = line.partition(':')
            if name.strip() == 'ext.enabled':
                return value.strip() == '1'
    raise RuntimeError('missing per-task ext.enabled counter')


class DryRun:
    def __init__(self): self.current = 'default'
    def apply(self, profile):
        if profile not in PROFILES: raise ValueError(profile)
        self.current = profile
    def close(self): self.current = 'default'

class Scx:
    loader_io = subprocess.DEVNULL

    def __init__(self, profiles, sysroot=SCX, lock='/run/oe-resource-agent.lock', timeout=5, popen=subprocess.Popen, scheduler_cpus=None):
        self.scheduler_cpus=scheduler_cpus
        self.root, self.timeout = Path(sysroot), timeout
        self.profiles, self.popen = profiles, popen
        self.proc, self.label, self.fd = None, 'default', None
        if not (self.root/'state').is_file(): raise RuntimeError('sched_ext unavailable: no state interface; real mode was NOT started')
        if not 0 < timeout <= 60: raise ValueError('invalid transition timeout')
        self.fd = os.open(lock, os.O_CREAT|os.O_RDWR|os.O_CLOEXEC|os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assert_default()
        except BaseException:
            os.close(self.fd); self.fd=None; raise
    def state(self): return (self.root/'state').read_text().strip()
    def enable_seq(self):
        try:
            return int((self.root / 'enable_seq').read_text())
        except FileNotFoundError:
            return None  # Older sched_ext kernels may lack this counter.
    def ops(self):
        try: return (self.root/'root/ops').read_text().strip()
        except FileNotFoundError: return ''
    # 没有本进程持有的加载器时，内核必须为空闲；不能为完成切换而接管其他调度器。
    def assert_default(self):
        if self.state() != 'disabled': raise RuntimeError('sched_ext is not idle; refusing to take over an external scheduler')
    def matches(self, label):
        if self.profiles[label].get('scope') == 'partial':
            if (self.root / 'switch_all').read_text().strip() != '0':
                raise RuntimeError('expected a partial scheduler, got system-wide mode')
        name = self.ops(); expected=self.profiles[label]['ops']
        return bool(expected and (name==expected or name.startswith(expected+'_') or name.startswith(expected+'-')))
    @property
    def current(self):
        if self.proc is None: self.assert_default()
        elif self.proc.poll() is not None or self.state()!='enabled' or not self.matches(self.label):
            raise RuntimeError('owned scheduler exited or lost active ops; stopping run')
        return self.label
    def wait_for(self, predicate, msg):
        end=time.monotonic()+self.timeout
        while not predicate():
            if time.monotonic() >= end: raise RuntimeError(msg)
            time.sleep(.025)
    def stop(self):
        if self.proc is None: return
        p=self.proc
        if p.poll() is None:
            p.terminate()
            try: p.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired: p.kill(); p.wait(timeout=self.timeout)
        self.proc, self.label = None,'default'
        self.wait_for(lambda: self.state()=='disabled','default scheduler not restored (external change or kernel fault)')
    def apply(self, label):
        if label not in PROFILES: raise ValueError(label)
        if label == self.current: return
        if label != 'default':
            profile=self.profiles[label]; argv=profile['argv']; ops=profile['ops']
            if not isinstance(ops,str) or not ops or not isinstance(argv,list) or not argv or not all(isinstance(x,str) and x for x in argv): raise ValueError('invalid scheduler config')
            exe=shutil.which(argv[0]);
            if not exe: raise FileNotFoundError('missing scheduler executable: '+argv[0])
            argv=[os.path.abspath(exe),*argv[1:]]
        self.stop(); self.assert_default()
        if label=='default': return
        parent=os.getpid(); libc=ctypes.CDLL(None,use_errno=True)
        def guard_parent():
            # A foreground scheduler must not outlive a killed agent.
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0)!=0 or os.getppid()!=parent: os._exit(127)
            if self.scheduler_cpus: os.sched_setaffinity(0,self.scheduler_cpus)
        self.proc = self.popen(argv, stdin=self.loader_io, stdout=self.loader_io, preexec_fn=guard_parent)
        self.label = label
        def attached():
            if self.proc.poll() is not None: raise RuntimeError('scheduler exited at attach; inspect stderr and kernel compatibility')
            return self.state()=='enabled' and self.matches(label)
        try: self.wait_for(attached,'timed out verifying scheduler and ops name')
        except BaseException: self.stop(); raise
    def close(self):
        try: self.stop()
        finally:
            if self.fd is not None: os.close(self.fd); self.fd=None


class ResidentScx(Scx):
    """Keep the partial 1 ms scheduler attached across wake-mode changes."""
    loader_io = subprocess.PIPE
    modes = {'throughput': b'H', 'latency': b'P'}
    wake_mode = None
    sequence = None

    def _exchange(self, command, size):
        self.proc.stdin.write(command)
        self.proc.stdin.flush()
        if not select.select([self.proc.stdout], [], [], self.timeout)[0]:
            raise TimeoutError('scheduler map readback timed out')
        return self.proc.stdout.read(size)

    # 服务模式一次返回四个 64 位计数；不足 32 字节属于协议错误，不能按零补齐。
    def service_counters(self):
        if self.ops() != 'oe_service' or self.proc is None:
            raise RuntimeError('service scheduler required')
        reply = self._exchange(b'S', 32)
        if len(reply) != 32:
            raise RuntimeError('incomplete scheduler counters')
        keys = ('service_wakes', 'other_wakes', 'service_preempts', 'other_preempts')
        return dict(zip(keys, struct.unpack('=4Q', reply)))

    # 除读回映射中的模式外还核对启用序号，以识别同名调度器被卸载后重新挂载的情形。
    def _verify_mode(self, label, update=False):
        expected = self.modes[label]
        actual = self._exchange(expected if update else b'?', 1)
        if actual != expected:
            raise RuntimeError('scheduler map readback mismatch or loader exited')
        if self.enable_seq() != self.sequence:
            raise RuntimeError('scheduler reattached during resident control')
        self.wake_mode = 'preempt' if actual == b'P' else 'head'

    @property
    def current(self):
        active = super().current
        if active != 'default':
            self._verify_mode(active)
        return active

    def apply(self, label):
        if label == 'default':
            self.stop()
            return
        if label not in self.modes:
            raise ValueError(label)
        try:
            if self.proc is None:
                super().apply(label)
                self.sequence = self.enable_seq()
                self._verify_mode(label)
            elif self.current != label:
                self._verify_mode(label, update=True)
                self.label = label
        except BaseException:
            self.stop()
            raise

    def stop(self):
        proc = self.proc
        try:
            super().stop()
        finally:
            if proc is not None:
                proc.stdin.close()
                proc.stdout.close()
            self.sequence = self.wake_mode = None
