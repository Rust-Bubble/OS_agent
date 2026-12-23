"""Exercise a real PTY: a background notification must not consume a partially typed command."""
import os
import pty
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

class TerminalTests(unittest.TestCase):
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
