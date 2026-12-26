"""为本地压测提供单进程 HTTP 长连接服务。"""
from http.server import BaseHTTPRequestHandler
from socketserver import UnixStreamServer
import sys

REQUEST = b'GET /status HTTP/1.1\r\nHost: localhost\r\n\r\n'
BODY = b'{"service":"worker","status":"ready"}\n'
REPLY = (b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
         + str(len(BODY)).encode() + b'\r\n\r\n' + BODY)


class StatusHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        if self.path != '/status':
            self.send_error(404)
            return
        self.send_response_only(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)


if __name__ == '__main__':
    with UnixStreamServer(sys.argv[1], StatusHandler) as server:
        server.serve_forever()
