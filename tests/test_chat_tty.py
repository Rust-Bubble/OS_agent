"""Exercise a real PTY: a background notification must not consume a partially typed command."""
# 通过真实伪终端检查后台通知不会吞掉已输入的半行命令，凭证输入不应回显。
import os
import pty
import select
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class TerminalTests(unittest.TestCase):
    def test_api_key_hidden_and_persistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / 'key'
            script = ('import sys; from pathlib import Path; '
                      'from oeagent import model_api; from oeagent.chat import launch; '
                      'model_api.KEY_FILE = Path(sys.argv[1]); launch()')
            key = b'fixture-first-key'
            replacement = b'fixture-replacement-key'

            def session(actions):
                master, slave = pty.openpty()
                proc = subprocess.Popen([sys.executable, '-B', '-c', script, str(key_file)],
                                        stdin=slave, stdout=slave, stderr=slave, cwd=ROOT,
                                        start_new_session=True)
                os.close(slave)
                seen = bytearray()
                try:
                    for marker, command in actions:
                        buffer = bytearray()
                        deadline = time.monotonic() + 6
                        while marker.encode() not in buffer and time.monotonic() < deadline:
                            if select.select([master], [], [], .1)[0]:
                                buffer.extend(os.read(master, 8192))
                        self.assertIn(marker.encode(), buffer)
                        seen.extend(buffer)
                        os.write(master, command + b'\n')
                    self.assertEqual(proc.wait(timeout=4), 0)
                    self.assertNotIn(key, seen)
                    self.assertNotIn(replacement, seen)
                    return seen
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    os.close(master)

            start = session([('你 ›', b'/apikey'), ('隐藏输入', key), ('已保存并生效', b'/exit')])
            self.assertIn('输入 /apikey 配置 DeepSeek'.encode(), start)
            self.assertEqual(key_file.read_bytes(), key + b'\n')
            self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
            resumed = session([('你 ›', b'/models'), ('当前模型', b'/apikey'),
                               ('隐藏输入', b''), ('保留原配置', b'/exit')])
            self.assertNotIn('离线'.encode(), resumed)
            self.assertEqual(key_file.read_bytes(), key + b'\n')
            session([('你 ›', b'/apikey'), ('隐藏输入', replacement), ('已保存并生效', b'/exit')])
            self.assertEqual(key_file.read_bytes(), replacement + b'\n')

    def test_idle_notice_and_edit_buffer(self):
        master,slave=pty.openpty()
        proc=subprocess.Popen([sys.executable,'-B','-m','oeagent','chat','--offline'],stdin=slave,stdout=slave,stderr=slave,cwd=ROOT)
        os.close(slave)
        def until(marker):
            data=b'';end=time.monotonic()+6;target=marker.encode()
            while target not in data and time.monotonic()<end:
                if select.select([master],[],[],.15)[0]:
                    try:data+=os.read(master,8192)
                    except OSError:break
            self.assertIn(target,data,data.decode('utf-8','replace'))
        try:
            until('你 ›');os.write(master,b'/watch 1\n');until('可以继续输入');os.write(master,b'/his');until('观察结束');os.write(master,b'tory\n');until('最近的会话记录');os.write(master,b'/exit\n');proc.wait(timeout=4);self.assertEqual(proc.returncode,0)
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
            os.close(master)
