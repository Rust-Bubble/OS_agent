"""Single-process HTTP/1.1 endpoint for local, persistent benchmark traffic."""
from http.server import BaseHTTPRequestHandler
from socketserver import UnixStreamServer
import sys

REQUEST = b'GET /status HTTP/1.1\r\nHost: localhost\r\n\r\n'
BODY = b'{"service":"worker","status":"ready"}\n'
REPLY = (b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
         + str(len(BODY)).encode() + b'\r\n\r\n' + BODY)


# 在同一进程处理本地 HTTP/1.1 实验请求，使客户端可以测量持续连接上的表现。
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
