"""Serve the read-only dashboard on loopback, optionally with a Linux host probe."""
import argparse
from collections import deque
import json
import re
import shlex
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

WEB = Path(__file__).resolve().parent
ASSETS = {'/index.html', '/logo.png', '/style.css', '/app.js', '/chart.js', '/data.js',
          '/icons.js', '/live.js', '/library.js', '/data/archive.json', '/LICENSE-lucide.txt'}


class Monitor:
    def __init__(self, args):
        self.lock = threading.Lock()
        self.started = None
        self.series = deque(maxlen=901)
        self.source = None
        self.last = None
        self.command = None
        self.script = None
        self.ssh = args.ssh
        self.session = None
        directory = getattr(args, 'performance_dir', None)
        if directory and (not directory.startswith('/') or '\n' in directory or '\r' in directory):
            raise ValueError('--performance-dir requires an absolute Linux path')
        if args.helper:
            self.command = [sys.executable, '-X', 'utf8', str(args.helper.resolve())]
        if args.ssh:
            if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]*', args.ssh):
                raise ValueError('Invalid SSH destination')
            self.command = ['ssh', '-oBatchMode=yes', '-oStrictHostKeyChecking=yes', args.ssh, 'sh', '-s']
        if self.command:
            probe = (WEB / 'probe.py').read_text(encoding='utf-8-sig')
            argument = ' ' + shlex.quote(directory) if directory else ''
            script = "python3 -B -" + argument + " <<'OE_PROBE'\n" + probe + '\nOE_PROBE\n'
            if self.ssh:
                # Keep the SSH transport open. Each request runs a fresh, read-only probe.
                script = 'set -e\nwhile read -r request; do\n' + script + 'done\n'
            self.script = script.encode()
        elif args.local:
            if not sys.platform.startswith('linux'):
                raise ValueError('--local requires Linux')
            self.command = [sys.executable, '-B', str(WEB / 'probe.py')]
            if directory:
                self.command.append(directory)

    def close(self):
        if self.session is not None:
            with self.session as proc:
                self.session = None
                proc.kill()

    def read_probe(self):
        if not self.ssh:
            result = subprocess.run(self.command, input=self.script, capture_output=True,
                                    timeout=12, check=True)
            return result.stdout.decode('utf-8').strip().splitlines()[-1]
        fresh = self.session is None or self.session.poll() is not None
        if fresh:
            self.close()
            self.session = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL)
        proc = self.session
        timeout = threading.Timer(12, proc.kill)
        timeout.start()
        try:
            if fresh:
                proc.stdin.write(self.script)
            proc.stdin.write(b'sample\n')
            proc.stdin.flush()
            return proc.stdout.readline()
        finally:
            timeout.cancel()

    # 监控入口协调探针读取和样本历史，与静态归档的读取路径分开。
    def fetch(self):
        if not self.command:
            return {'mode': 'offline'}
        with self.lock:
            # Coalesce concurrent viewers, allowing some jitter on the 1 s poll.
            now = time.monotonic()
            if self.started is None or now - self.started >= .8:
                self.started = now
                try:
                    info = json.loads(self.read_probe())
                    if not isinstance(info.get('cpus'), int) or not info.get('kernel'):
                        raise ValueError('Invalid probe response')
                    identity = info['host'], info['kernel'], info['cpus']
                    timestamp = info['timestamp']
                    if self.source != identity or self.series and timestamp <= self.series[-1]['time']:
                        self.series.clear()
                    self.source = identity
                    memory = info['memory']
                    available = info['available']
                    used = 100 * (1 - available / memory) if memory and available is not None else None
                    self.series.append(dict(time=timestamp, cpu=info['usage'].get('cpu'), memory=used))
                    self.last = {'mode': 'online', 'host': info, 'series': list(self.series)}
                except (OSError, subprocess.SubprocessError, ValueError, IndexError, AttributeError, KeyError, TypeError):
                    self.close()
                    self.last = {'mode':'unavailable'}
            return self.last


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def do_GET(self):
        self.serve(True)

    def do_HEAD(self):
        self.serve(False)

    # 先核对请求的 Host，再区分探针接口与静态资源；GET 与 HEAD 共用这条路径。
    def serve(self, body):
        port = self.server.server_port
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            return self.send_error(403)
        path = urlsplit(self.path).path
        if path == '/api/host':
            data = json.dumps(self.server.monitor.fetch()).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            if body:
                self.wfile.write(data)
            return
        if path == '/':
            self.path = '/index.html'
        elif path not in ASSETS:
            return self.send_error(404)
        if body:
            super().do_GET()
        else:
            super().do_HEAD()

    def end_headers(self):
        if self.path != '/api/host':
            self.send_header('Cache-Control', 'no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        super().end_headers()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--performance-dir', help='Absolute experiment directory on the monitored host')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--helper', type=Path, help='Existing project SSH helper on Windows')
    source.add_argument('--ssh', help='SSH config alias for a Linux host')
    source.add_argument('--local', action='store_true', help='Monitor the local Linux host')
    args = parser.parse_args()
    if args.performance_dir and not (args.local or args.helper or args.ssh):
        parser.error('--performance-dir requires a host probe')
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    server.monitor = Monitor(args)
    print(f'http://127.0.0.1:{server.server_port}/', flush=True)
    try:
        server.serve_forever()
    finally:
        server.monitor.close()
