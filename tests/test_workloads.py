# 覆盖负载分类、PID 复用和 cgroup 计量，还检查失败后能否恢复先前权重。
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from oeagent.workloads import Features, plan, group_features, top_rows
from oeagent import govern, dialogue
from oeagent.core import Sample, LoadSkill
from oeagent.console_style import home

class WorkloadTests(unittest.TestCase):
    def test_four_signatures(self):
        for f,name in [(Features(1.,0),'计算密集'),(Features(.18,100),'周期唤醒'),(Features(.01,1,.25),'I/O 等待'),(Features(.001,0),'低活动')]:self.assertEqual(plan(f).kind,name)
    def test_periodic_thread_in_busy_group(self):
        self.assertEqual(plan(Features(1.9, 175, cpu_wait=.7)).profile, 'latency')
        self.assertEqual(plan(Features(1.9, 0, cpu_wait=.7)).profile, 'throughput')
        self.assertEqual(plan(Features(1.9, 175, cpu_wait=0)).profile, 'throughput')

    def test_weights_are_generated(self):
        self.assertLess(plan(Features(.7,0)).weight,plan(Features(1.5,0)).weight);self.assertEqual(plan(Features(0,0),77).weight,77)
    def test_scx_target_even_when_host_average_low(self):
        skill=LoadSkill(dict(busy=.7,pressure=.12,wake_ms=2));s=Sample(.01,0,0,{'workload_features':vars(Features(.18,100))});self.assertEqual(skill.decide(s)[0],'latency')
    def test_no_pid_reuse(self):
        self.assertEqual(top_rows({1:(50,20,2,'old')},{1:(51,30,3,'new')},1),[])
    def test_group_cpu_and_pressure(self):
        f=group_features((1,100,{},0,0),(2,500100,{},50000,100000));self.assertEqual(f.cores,.5);self.assertEqual(f.cpu_wait,.05);self.assertEqual(f.io_wait,.1)
    def test_restore_even_on_failure(self):
        with patch.object(govern,'Lease') as lease,patch.object(govern,'group_snapshot',side_effect=RuntimeError('stop')):
            with self.assertRaises(RuntimeError):govern.control(Path('/unused'),2,threading.Event(),lambda e:None)
            lease.return_value.restore.assert_called_once()
    def test_scope_and_time(self):
        for value in ['../bad 3','oeagent-z 301','oeagent-a/b 10','init.scope 2']:
            with self.assertRaises(ValueError):dialogue.validated('manage',value)
        self.assertEqual(dialogue.validated('manage','oeagent-job 5'),('manage','oeagent-job 5'))
    def test_interface(self):
        for text in [home(),dialogue.MENU]:
            self.assertNotIn('模拟',text);self.assertNotIn('调用',text);self.assertIn('/run mixed',text)
