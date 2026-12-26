"""Best-effort local dashboard telemetry. Never change scheduling on write failure."""
from collections import deque
import json
import os
from pathlib import Path
import tempfile
import time


class LiveStatus:
    def __init__(self, mode, directory=Path('/run/oeagent'), proc=Path('/proc')):
        self.mode = mode
        self.directory = directory
        self.proc = proc
        self.pid = os.getpid()
        self.path = directory / f'{self.pid}.json'
        self.events = deque(maxlen=160)
        self.enabled = False
        self.last = 0

    def __enter__(self):
        try:
            stat = (self.proc / str(self.pid) / 'stat').read_bytes()
            self.start = int(stat.rsplit(b')', 1)[1].split()[19])
            self.directory.mkdir(mode=0o700, exist_ok=True)
            self.enabled = True
            self.publish({})
        except (OSError, ValueError, IndexError):
            pass
        return self

    # 发布供看板读取的旁路状态；发布者以自身 PID 区分实例，不让派生进程覆盖父进程状态。
    def publish(self, event):
        if not self.enabled or os.getpid() != self.pid:
            return
        now = time.monotonic()
        if event:
            if event.get('event') != 'sample':
                return
            row = dict(event, reported_ms=int(time.time() * 1000))
            self.events.append(row)
            if now - self.last < .5 and row.get('action') != 'switch' and len(self.events) > 1:
                return
        tmp = None
        try:
            data = dict(pid=self.pid, start=self.start, mode=self.mode, events=list(self.events))
            payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            while len(payload) > 512 * 1024 and len(data['events']) > 1:
                data['events'] = data['events'][len(data['events']) // 2:]
                payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            if len(payload) > 512 * 1024:
                return
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(payload)
            tmp.replace(self.path)
            self.last = now
        except (OSError, ValueError, TypeError):
            pass
        finally:
            if tmp:
                self.remove(tmp)

    @staticmethod
    def remove(path):
        try:
            path.unlink()
        except OSError:
            pass

    def __exit__(self, *_):
        if self.enabled and os.getpid() == self.pid:
            self.remove(self.path)
