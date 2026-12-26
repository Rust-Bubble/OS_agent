# 验证完整决策链和执行器所有权，特别区分“建议切换”“切换成功”和“外部调度器已占用”。
import json, math, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from oeagent.core import *
from oeagent.linux import totals, psi_total, group_path, parse_cpus, ProcSensor
from oeagent.scx import Scx, DryRun, ResidentScx
from oeagent.plugins import WeightTool
from oeagent.__main__ import demo

class DecisionTests(unittest.TestCase):
    def setUp(self): self.skill=LoadSkill(dict(busy=.7,pressure=.12,wake_ms=2,egress_bps=100))
    def test_profiles(self):
        for s,expected in [(Sample(.9,.1,0),'throughput'),(Sample(.8,.2,4),'latency'),(Sample(.1,.1,.2),'default')]: self.assertEqual(self.skill.decide(s)[0],expected)
    def test_network_signal(self): self.assertEqual(self.skill.decide(Sample(.6,.2,.1,{'egress':{'bytes_per_sec':120}}))[0],'latency')
    def test_bad_sample(self):
        for s in [(-.1,0,0),(0,1.1,0),(0,0,math.inf),(0,0,math.nan)]:
            with self.assertRaises(ValueError): Sample(*s)
    def test_debounce_and_cooldown(self):
        g=Gate(2,5); self.assertEqual(g.update('latency','default',0),'debounce'); self.assertEqual(g.update('latency','default',1),'switch');g.committed(1)
        self.assertEqual(g.update('default','latency',2),'debounce');self.assertEqual(g.update('default','latency',3),'cooldown');self.assertEqual(g.update('default','latency',6),'switch')
    def test_spike_resets(self):
        g=Gate(2,0);g.update('latency','default',0);g.update('default','default',1);self.assertEqual(g.update('latency','default',2),'debounce')
    def test_full_loop(self):
        e=Engine(self.skill,Gate(3,3),DryRun()); rows=[e.step(x,i) for i,x in enumerate(demo())]; self.assertEqual([r['active'] for r in rows if r['action']=='switch'],['throughput','latency','default'])
    def test_multiple_tools_namespaced(self):
        class T:
            api_version=1; name='x'
            def read(self): return {'v':5}
            def close(self): self.closed=True
        r=Registry();t=T();r.add(t);self.assertEqual(r.read(),{'x':{'v':5}})
        with self.assertRaises(ValueError): r.add(T())
        r.close();self.assertTrue(t.closed)
    def test_reject_api_version(self):
        with self.assertRaises(ValueError): Registry().add(type('T',(),{'name':'x','api_version':2})())
    def test_cpu_accounting_no_guest_double(self): self.assertEqual(totals('cpu0 10 0 0 80 5 0 0 5 10 0\ncpu1 20 0 0 10 0 0 0 0', {0}),(100,85))
    def test_missing_cpu(self):
        with self.assertRaises(RuntimeError): totals('cpu0 2 0 0 1 0 0 0 0',{1})
    def test_psi(self): self.assertEqual(psi_total('some avg10=0.25 total=1234\nfull total=0'),1234)
    def test_missing_psi_is_zero(self):
        sensor = object.__new__(ProcSensor)
        with tempfile.TemporaryDirectory() as d:
            sensor.psi = Path(d) / 'missing-pressure-file'
            self.assertEqual(sensor.pressure_counter(), 0)
    def test_group_scope(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);child=root/'job';child.mkdir();(child/'cgroup.procs').touch();self.assertEqual(group_path(child,root),child)
            with self.assertRaises(ValueError): group_path(root,root)
    def test_invalid_cpu_range(self):
        with self.assertRaises(ValueError): parse_cpus('9-1')

class FakeProc:
    def __init__(self,fs,name): self.fs,self.code=fs,None;(fs/'state').write_text('enabled');(fs/'root/ops').write_text(name)
    def poll(self):return self.code
    def terminate(self):self.code=0;(self.fs/'state').write_text('disabled')
    def wait(self,timeout=None):return self.code

class ResidentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fs = Path(tmp.name)
        (self.fs / 'root').mkdir()
        (self.fs / 'state').write_text('disabled')
        (self.fs / 'switch_all').write_text('0')
        (self.fs / 'enable_seq').write_text('7')
        profiles = {name: dict(argv=[sys.executable], ops='oe_resident', scope='partial')
                    for name in ('throughput', 'latency')}
        self.adapter = ResidentScx(profiles, self.fs, self.fs / 'lock', .1, self.launch)
        self.addCleanup(self.adapter.close)

    def launch(self, argv, **kwargs):
        proc = FakeProc(self.fs, 'oe_resident')
        proc.stdin = (self.fs / 'commands').open('wb')
        reader, writer = os.pipe()
        proc.stdout = os.fdopen(reader, 'rb', buffering=0)
        self.addCleanup(os.close, writer)
        os.write(writer, self.responses)
        return proc

    def test_bidirectional_update_keeps_loader(self):
        self.responses = b'HHPPHH'
        self.adapter.apply('throughput')
        loader = self.adapter.proc
        self.adapter.apply('latency')
        self.assertEqual(self.adapter.wake_mode, 'preempt')
        self.adapter.apply('throughput')
        self.assertIs(self.adapter.proc, loader)
        self.assertEqual(self.adapter.current, 'throughput')
        self.assertEqual((self.fs / 'commands').read_bytes(), b'??P?H?')
        self.adapter.apply('default')
        self.assertTrue(loader.stdout.closed and loader.stdin.closed)
        self.assertEqual(self.adapter.current, 'default')

    def test_unconfirmed_update_releases_scheduler(self):
        self.responses = b'HHH'
        self.adapter.apply('throughput')
        with self.assertRaisesRegex(RuntimeError, 'readback mismatch'):
            self.adapter.apply('latency')
        self.assertEqual(self.adapter.current, 'default')

    def test_replaced_link_detected_even_with_same_ops(self):
        self.responses = b'PP'
        self.adapter.apply('latency')
        (self.fs / 'enable_seq').write_text('8')
        with self.assertRaisesRegex(RuntimeError, 'reattached'):
            self.adapter.apply('throughput')
        self.assertEqual(self.adapter.current, 'default')

    def test_readback_timeout_releases_scheduler(self):
        self.responses = b''
        with self.assertRaises(TimeoutError):
            self.adapter.apply('latency')
        self.assertEqual(self.adapter.current, 'default')


class ScxContractTests(unittest.TestCase):
    """Simulated sysfs and foreground processes; never evidence of a real kernel attach."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.fs=Path(self.tmp.name);(self.fs/'root').mkdir();(self.fs/'state').write_text('disabled');self.names=iter(['simple','lavd']);self.cfg={k:{'argv':[sys.executable],'ops':n} for k,n in [('throughput','simple'),('latency','lavd')]}
    def adapter(self): return Scx(self.cfg,self.fs,str(self.fs/'lock'),.03,lambda *a,**kw:FakeProc(self.fs,next(self.names)))
    def test_switch_and_recover(self):
        a=self.adapter(); a.apply('throughput');self.assertEqual(a.current,'throughput');a.apply('latency');self.assertEqual(a.current,'latency');a.close();self.assertEqual((self.fs/'state').read_text(),'disabled')
    def test_external_not_touched(self):
        (self.fs/'state').write_text('enabled');
        with self.assertRaisesRegex(RuntimeError,'external'):self.adapter()
        self.assertEqual((self.fs/'state').read_text(),'enabled')
    def test_exclusive(self):
        a=self.adapter();self.addCleanup(a.close)
        with self.assertRaises(BlockingIOError):self.adapter()
    def test_died_detected(self):
        a=self.adapter();self.addCleanup(a.close);a.apply('throughput');a.proc.terminate()
        with self.assertRaisesRegex(RuntimeError,'exited'): _=a.current
    def test_wrong_ops_rollback(self):
        self.names=iter(['unexpected']);a=self.adapter();self.addCleanup(a.close)
        with self.assertRaisesRegex(RuntimeError,'timed out'):a.apply('latency')
        self.assertEqual(a.current,'default')
    def test_missing_binary(self):
        a=self.adapter();self.addCleanup(a.close);self.cfg['throughput']['argv']=['no-such-oe-scheduler']
        with self.assertRaises(FileNotFoundError):a.apply('throughput')
        self.assertEqual(a.current,'default')
    def test_missing_kernel(self):
        (self.fs/'state').unlink()
        with self.assertRaisesRegex(RuntimeError,'unavailable'):self.adapter()
    def test_partial_rejects_global_takeover(self):
        self.cfg['throughput']['scope'] = 'partial'
        (self.fs/'switch_all').write_text('1')
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        with self.assertRaisesRegex(RuntimeError, 'system-wide'):
            adapter.apply('throughput')
        self.assertEqual(adapter.current, 'default')

    def test_partial_without_counter(self):
        self.cfg['throughput']['scope'] = 'partial'
        (self.fs/'switch_all').write_text('0')
        adapter = self.adapter()
        self.addCleanup(adapter.close)
        adapter.apply('throughput')
        self.assertEqual(adapter.current, 'throughput')
        self.assertIsNone(adapter.enable_seq())

    def test_bad_profile(self):
        a=self.adapter();self.addCleanup(a.close)
        with self.assertRaises(ValueError):a.apply('arbitrary')

class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.d=tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup);self.file=Path(self.d.name)/'cpu.weight';self.file.write_text('77');p=patch('oeagent.plugins.group_path',return_value=self.file.parent);p.start();self.addCleanup(p.stop)
    def test_restore_original(self):
        w=WeightTool('job',{'latency':200});w.apply('latency');self.assertEqual(w.read()['cpu_weight'],200);w.close();self.assertEqual(self.file.read_text(),'77')
    def test_external_weight_preserved(self):
        w=WeightTool('job',{'latency':200});w.apply('latency');self.file.write_text('90')
        with self.assertRaises(RuntimeError):w.close()
        self.assertEqual(self.file.read_text(),'90')
    def test_weight_bounds(self):
        with self.assertRaises(ValueError):WeightTool('job',{'latency':99999})
    def test_dry_write_rejected(self):
        r=subprocess.run([sys.executable,'-m','oeagent','run','--cgroup','/tmp','--apply-weight'],capture_output=True);self.assertEqual(r.returncode,2);self.assertIn(b'dry-run cannot write',r.stderr)
    def test_replay_cannot_go_live(self):
        r=subprocess.run([sys.executable,'-m','oeagent','run','--backend','scx','--replay','none'],capture_output=True);self.assertEqual(r.returncode,2);self.assertIn(b'replay',r.stderr)
if __name__=='__main__':unittest.main()
