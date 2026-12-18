"""#149: Home Assistant reads a camera with an API key as the HTTP Basic
password. Only the camera and snapshot reads take it; a key with `view` (the
read and write scopes) for that printer may, nothing else changes."""

import base64
import io

import pytest

import api_tokens
import auth
import features
import http_handler
import persistence
import state
import users

A, B = "a" * 32, "b" * 32
JPEG = b"\xff\xd8" + b"x" * 40 + b"\xff\xd9"


class _FakePrinter:
    def __init__(self, pid):
        self.id = pid
        self.name = pid
        self.printer_type = "cc2"
        self.connected = True
        self.status = {}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": "cc2",
                "connected": True, "state": "idle", "attrs": {}}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("external_api", True)
    features.set_enabled("print_snapshot", True)
    api_tokens.reset_failures()
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})
    # The stream itself is the camera proxy's: here it only says who got through.
    streamed = []

    def fake_proxy(self):
        streamed.append(self.path)
        self._json({"streamed": self.path}, 200)
    monkeypatch.setattr(http_handler.SPHandler, "_proxy_camera", fake_proxy)
    persistence.append_history({"id": A, "timestamp": "2026-10-06T21:00:00", "printer_id": "p1",
                                "printer_name": "p1", "filename": "a.gcode", "end_state": "complete",
                                "snapshot": True})
    persistence.append_history({"id": B, "timestamp": "2026-10-06T22:00:00", "printer_id": "p2",
                                "printer_name": "p2", "filename": "b.gcode", "end_state": "complete",
                                "snapshot": True})
    persistence.save_snapshot(A, JPEG)
    persistence.save_snapshot(B, JPEG)
    yield streamed
    auth._sessions.clear()
    api_tokens.reset_failures()


def _basic(password, user="spooler"):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def _call(method, path, authorization=None, cookie=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    hdrs = {"Content-Length": "0"}
    if authorization is not None:
        hdrs["Authorization"] = authorization
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
    return int(lines[0].split(" ")[1]), headers, payload


def _key(scope="read", printers=("p1",)):
    return api_tokens.create("Home Assistant", scope, printers=list(printers) if printers != "*" else "*")[0]


# ── allowed ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("scope", ["read", "write"])
def test_a_view_key_reads_its_printers_camera(world, scope):
    key = _key(scope)
    status, _, _ = _call("GET", "/api/camera/p1", _basic(key))
    assert status == 200 and world == ["/api/camera/p1"]


def test_the_user_name_is_not_what_counts(world):
    assert _call("GET", "/api/camera/p1", _basic(_key(), user="anything"))[0] == 200


def test_a_view_key_reads_a_snapshot_of_its_printer(world):
    status, _, payload = _call("GET", f"/api/snapshot/{A}", _basic(_key()))
    assert status == 200 and payload == JPEG


def test_the_key_is_marked_as_used(world):
    key = _key()
    _call("GET", "/api/camera/p1", _basic(key))
    assert api_tokens.list_tokens()[0]["last_used"] is not None


# ── refused ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("scope", ["upload", "print.start", "requests"])
def test_a_key_without_view_is_refused(world, scope):
    printers = ("p1",)
    key = api_tokens.create("slicer", scope, printers=list(printers))[0]
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 403
    assert _call("GET", f"/api/snapshot/{A}", _basic(key))[0] == 403
    assert world == []


def test_another_printers_camera_is_not_found(world):
    key = _key(printers=("p1",))
    assert _call("GET", "/api/camera/p2", _basic(key))[0] == 404
    assert _call("GET", f"/api/snapshot/{B}", _basic(key))[0] == 404
    assert world == []


def test_a_revoked_key_is_refused_at_once(world):
    key, record = api_tokens.create("Home Assistant", "read", printers=["p1"])
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 200
    api_tokens.revoke(record["id"])
    status, headers, _ = _call("GET", "/api/camera/p1", _basic(key))
    assert status == 401 and headers["WWW-Authenticate"] == 'Basic realm="Spooler"'


@pytest.mark.parametrize("authorization", [
    "Basic not-base64!!",
    "Basic " + base64.b64encode(b"no colon here").decode(),
    "Basic " + base64.b64encode(b"spooler:spl_wrong").decode(),
    "Basic ",
    "Bearer spl_whatever",
])
def test_a_bad_or_malformed_credential_is_refused_with_a_basic_challenge(world, authorization):
    status, headers, _ = _call("GET", "/api/camera/p1", authorization)
    assert status == 401 and headers["WWW-Authenticate"] == 'Basic realm="Spooler"'
    assert world == []


def test_no_credential_at_all_gets_the_basic_challenge(world):
    status, headers, _ = _call("GET", "/api/camera/p1")
    assert status == 401 and headers["WWW-Authenticate"] == 'Basic realm="Spooler"'


def test_wrong_keys_count_toward_the_lock_out(world):
    for _ in range(api_tokens.MAX_FAILURES):
        _call("GET", "/api/camera/p1", _basic("spl_wrong"))
    assert _call("GET", "/api/camera/p1", _basic(_key()))[0] == 429


def test_the_key_does_not_read_the_camera_when_api_access_is_off(world):
    key = _key()
    features.set_enabled("external_api", False)
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 401


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/printers"),
    ("GET", "/api/history"),
    ("GET", "/api/external/v1/history"),
    ("GET", "/"),
    ("POST", "/api/printers/p1/pause"),
])
def test_a_basic_key_reaches_nothing_but_the_camera(world, method, path):
    status, _, _ = _call(method, path, _basic(_key(printers="*")))
    assert status in (302, 401)


# ── unchanged ────────────────────────────────────────────────────────────────

def test_a_browser_session_still_reads_the_camera(world):
    sid = auth._create_session("admin") if users.get_user("admin") else None
    if sid is None:
        users.create_user("pat", "secret1", "admin")
        sid = auth._create_session("pat")
    status, headers, _ = _call("GET", "/api/camera/p1", cookie=sid)
    assert status == 200 and "WWW-Authenticate" not in headers


def test_an_expired_session_gets_no_basic_challenge(world):
    # the browser app sends its cookie: a dialog asking for a password would be wrong there
    status, headers, _ = _call("GET", "/api/camera/p1", cookie="expired")
    assert status == 401 and "WWW-Authenticate" not in headers


def test_with_login_off_the_camera_stays_open(world, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", False, raising=False)
    assert _call("GET", "/api/camera/p1")[0] == 200


def test_auth_does_not_import_features():
    """features imports auth (for AUTH_ENABLED); auth must not import features
    back. The HTTP layer says whether API access is on (#149)."""
    import ast
    import pathlib
    tree = ast.parse(pathlib.Path(auth.__file__).read_text())
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert "features" not in imported
