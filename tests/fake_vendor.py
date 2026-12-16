"""A loopback HTTP server that plays a smart-plug vendor's real endpoints.

Path-routed and recording: a test sets `routes[path] = (status, body[, headers])`
and asserts on `calls`. Kept out of the test modules so the adapter tests and
the websocket tests share one contract-shaped fake.
"""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}
    calls: list = []

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else None
        _Handler.calls.append({
            "method": self.command, "path": self.path, "body": body,
            "authorization": self.headers.get("Authorization"),
        })
        route = _Handler.routes.get(self.path.split("?")[0])
        if route is None:
            status, payload, headers = 404, b"not found", {}
        else:
            status, payload = route[0], route[1]
            headers = route[2] if len(route) > 2 else {}
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _handle

    def log_message(self, *a):
        pass


class FakeVendor:
    def __init__(self, base: str):
        self.base = base
        self.routes = _Handler.routes
        self.calls = _Handler.calls


@contextmanager
def serve():
    _Handler.routes = {}
    _Handler.calls = []
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield FakeVendor(f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        _Handler.routes = {}
        _Handler.calls = []
