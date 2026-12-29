"""Small JSON transport. No file server, proxy, remote shell or arbitrary URL."""
import json
from http.server import BaseHTTPRequestHandler

from alikv.cluster import require


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *args):
        pass

    def respond(self, payload, status=200, mime="application/json"):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            require(0 < length <= 65536 and self.headers.get_content_type() == "application/json",
                    "请求格式或大小错误")
            payload = json.loads(self.rfile.read(length))
            require(isinstance(payload, dict), "请求必须是对象")
            result = self.call(payload)
        except Exception as exc:
            self.respond({"error": str(exc) or type(exc).__name__}, 400)
        else:
            self.respond(result)
