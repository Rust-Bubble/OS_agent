# 覆盖 PID 复用、多个发布者和快照不可读等情形，避免看板把失效记录当作正在运行的实例。
import os
from pathlib import Path
import tempfile
import time
import unittest

from oeagent.live_status import LiveStatus
from web.probe import agent_status


class StatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name) / 'proc'
        self.directory = Path(tmp.name) / 'status'
        self.pid = os.getpid()
        self.process(self.pid, 'python3\0experiments/demo_showcase.py')
        self.report = LiveStatus('apply', self.directory, self.proc)
        self.row = dict(event='sample', sample=dict(busy=.75), action='switch',
                        active='throughput', reason='compute')

    def process(self, pid, cmd):
        p = self.proc / str(pid)
        p.mkdir(parents=True)
        (p / 'comm').write_text('python3')
        (p / 'cmdline').write_text(cmd)
        (p / 'stat').write_text(f'{pid} (python 3) S ' + '0 ' * 18 + '42')

    def probe(self):
        return agent_status(self.proc, self.directory)

    def test_showcase(self):
        with self.report as status:
            self.assertEqual(self.probe()['events'], [])
            status.publish(self.row)
            info = self.probe()
            self.assertEqual(info['processes'], [dict(pid=self.pid, mode='apply')])
            self.assertEqual(info['events'][0]['active'], 'throughput')
            old = time.time() - 40
            os.utime(status.path, (old, old))
            self.assertGreater(self.probe()['age'], 30)
        self.assertFalse(status.path.exists())
        self.assertEqual(self.probe()['processes'], [])

    def test_pid_reuse(self):
        with self.report as status:
            status.publish(self.row)
            stat = self.proc / str(self.pid) / 'stat'
            stat.write_text(stat.read_text().replace(' 42', ' 43'))
            self.assertEqual(self.probe()['processes'], [])

    def test_multiple_and_fallback(self):
        self.process(self.pid + 1, 'python3\0-m\0oeagent\0run')
        with self.report as status:
            status.publish(self.row)
            self.assertEqual(len(self.probe()['processes']), 2)
            self.assertEqual(self.probe()['events'], [])
        self.assertEqual(self.probe()['processes'][0]['mode'], 'observe')

    def test_unreadable_snapshot_and_cleanup(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.report as status:
                status.path.write_text('{')
                self.assertTrue(self.probe()['read_error'])
                raise KeyboardInterrupt
        self.assertFalse(status.path.exists())

    def test_no_runtime_directory(self):
        self.directory.write_text('not a directory')
        with self.report as status:
            status.publish(self.row)
            self.assertFalse(status.enabled)

    def test_cli_not_counted_twice(self):
        (self.proc / str(self.pid) / 'cmdline').write_text('python3\0-m\0oeagent\0goal')
        with self.report as status:
            status.publish(self.row)
            self.assertEqual(len(self.probe()['processes']), 1)
            self.assertEqual(len(self.probe()['events']), 1)
