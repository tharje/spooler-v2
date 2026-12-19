"""ASGI transport slice 1 (#184): native auth/public/health/static/config.js routes,
the streaming compatibility dispatcher, same-origin WebSockets and the old-port
warnings."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

import auth
import diagnostics
import http_handler
import persistence
import state
import transport
import users


@pytest.fixture
def app():
    return transport.create_app()


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        yield c


def _cookie(response) -> str:
    raw = response.headers["set-cookie"]
    return raw.split("spooler_sid=", 1)[1].split(";", 1)[0]


# ── native health, public and auth routes ──────────────────────────────────

async def test_health_reports_liveness_without_auth(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["version"] == persistence.current_version()
    assert body["printers"] == []


async def test_health_names_printers_without_addresses(client, monkeypatch):
    class Fake:
        id, name, printer_type, connected = "p1", "Bench", "cc1", True

    monkeypatch.setattr(state, "printers", {"p1": Fake()})
    r = await client.get("/api/health")
    assert r.json()["printers"] == [{"id": "p1", "name": "Bench", "type": "cc1", "connected": True}]


async def test_native_route_500_is_recorded_without_the_query_string(app, monkeypatch):
    def boom():
        raise RuntimeError("nope")
    monkeypatch.setattr(transport, "_health", boom)
    diagnostics.clear_records()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                 base_url="http://test") as c:
        r = await c.get("/api/health?token=secret-value-not-logged")
    assert r.status_code == 500 and r.json() == {"error": "Internal server error"}
    got = [x for x in diagnostics.recent_records() if x["subsystem"] == "http"]
    assert got and got[-1]["message"] == "GET /api/health"


async def test_setup_creates_the_first_admin_and_signs_in(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    try:
        r = await client.post("/api/setup", json={"username": "boss", "password": "secret12"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        cookie = r.headers["set-cookie"]
        assert "spooler_sid=" in cookie and "HttpOnly" in cookie and "Max-Age=" in cookie
        assert (await client.post("/api/setup", json={"username": "x", "password": "secret12"})).status_code == 403
        # setup is the first user; now login works and logout clears the cookie.
        r2 = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
        assert r2.status_code == 200 and r2.json() == {"ok": True}
        tok = _cookie(r2)
        assert auth._session_user(tok) == "boss"
        r3 = await client.post("/api/logout", headers={"Cookie": f"spooler_sid={tok}"})
        assert r3.status_code == 200 and r3.json() == {}
        assert "Max-Age=0" in r3.headers["set-cookie"]
        assert auth._session_user(tok) == ""
    finally:
        auth._sessions.clear()


async def test_native_auth_body_limit_answers_413(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/login", content=b"x",
                          headers={"Content-Length": str(http_handler.MAX_BODY + 1)})
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_native_auth_rejects_non_string_fields(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/login", json={"username": None, "password": "secret12"})
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}


async def test_login_rejects_bad_credentials_and_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._login_attempts.clear()
    try:
        r = await client.post("/api/login", json={"username": "boss", "password": "wrong"})
        assert r.status_code == 401 and r.json() == {"error": "Invalid credentials"}
        auth._login_attempts["127.0.0.1"] = (auth.LOGIN_MAX_ATTEMPTS, time.time())
        r2 = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
        assert r2.status_code == 429
    finally:
        auth._login_attempts.clear()


async def test_auth_status_reports_the_session_and_permissions(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("kid", "secret12", "viewer")
    auth._sessions.clear()
    try:
        r = await client.get("/api/auth-status")
        assert r.status_code == 200 and r.json()["setup_required"] is False
        assert "user" not in r.json()
        token = auth._create_session("kid")
        r2 = await client.get("/api/auth-status", headers={"Cookie": f"spooler_sid={token}"})
        body = r2.json()
        assert body["user"] == "kid" and body["role"] == "viewer"
        assert "view" in body["permissions"] and "users.manage" not in body["permissions"]
    finally:
        auth._sessions.clear()


async def test_change_password_unauthorized_before_body_validation(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/change-password", content=b"not json")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}


async def test_an_api_key_slicer_route_is_not_redirected_to_login(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.get("/octoprint/api/version", follow_redirects=False)
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "slicer_upload"}


async def test_change_password_requires_login_and_signs_out_other_sessions(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._sessions.clear()
    try:
        assert (await client.post("/api/change-password", json={"password": "newsecret1"})).status_code == 401
        token = auth._create_session("boss")
        other = auth._create_session("boss")
        r = await client.post("/api/change-password", json={"password": "newsecret1"},
                              headers={"Cookie": f"spooler_sid={token}"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert auth._session_user(token) == "boss" and auth._session_user(other) == ""
        assert users.authenticate("boss", "newsecret1")
    finally:
        auth._sessions.clear()


async def test_config_js_keeps_the_contract_and_cert_pem_is_public(client):
    r = await client.get("/config.js")
    assert r.status_code == 200 and "application/javascript" in r.headers["content-type"]
    assert "SPOOLER_WS_PORT" in r.text and "Cache-Control" in r.headers
    cert = await client.get("/cert.pem")
    assert cert.status_code == 200
    assert cert.headers["content-type"] == "application/x-pem-file"
    assert 'filename="spooler-cert.pem"' in cert.headers["content-disposition"]


async def test_public_request_view_and_cors(client, monkeypatch):
    import features
    import print_requests
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    features.set_enabled("print_requests", True)
    req = print_requests.create(None, {"title": "Hook", "name": "Kari"}, external=True)
    r = await client.get(f"/api/public/requests/{req['token']}")
    assert r.status_code == 200 and r.json()["title"] == "Hook"
    assert r.headers.get("access-control-allow-origin") == "*"
    r2 = await client.options("/api/public/requests/whatever")
    assert r2.status_code == 200 and r2.headers.get("access-control-allow-origin") == "*"


# ── compatibility dispatcher: still streaming, not buffering ───────────────

async def test_delegated_path_still_serves_the_old_handler(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    r = await client.get("/api/printers")
    assert r.status_code == 200 and r.json() == []


async def test_proxied_spoolman_assets_still_reach_the_spoolman_proxy(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_handler, "proxy_spoolman_enabled", lambda: True)
    called = []

    def proxy(self, method, path):
        called.append((method, path))
        body = b"png"
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    monkeypatch.setattr(http_handler.SPHandler, "_proxy_spoolman_ui", proxy)
    r = await client.get("/kofi.png")
    assert r.status_code == 200 and r.content == b"png"
    assert called == [("GET", "/kofi.png")]


async def test_dispatcher_streams_request_body_and_response_chunks(app, monkeypatch):
    def echo(self):
        body = self.rfile.read(11)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[:5])
        self.wfile.flush()
        self.wfile.write(body[5:])

    monkeypatch.setattr(http_handler.SPHandler, "do_POST", echo)
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"hello world", "more_body": False}

    async def send(msg):
        messages.append(msg)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/echo", "raw_path": b"/echo",
        "query_string": b"", "headers": [(b"host", b"test"), (b"content-length", b"11")],
        "client": ("127.0.0.1", 1234), "server": ("test", 80),
    }
    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    assert start["status"] == 200
    bodies = [m for m in messages if m["type"] == "http.response.body" and m.get("body")]
    assert b"".join(m["body"] for m in messages if m["type"] == "http.response.body") == b"hello world"
    assert len(bodies) >= 2                     # the two writes stayed separate chunks


async def test_long_lived_delegated_requests_do_not_fill_the_default_executor(client, monkeypatch):
    loop = asyncio.get_running_loop()
    default = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(default)
    release = threading.Event()
    entered = 0
    entered_all = asyncio.Event()
    lock = threading.Lock()

    def hold(self):
        nonlocal entered
        with lock:
            entered += 1
            if entered == 4:
                loop.call_soon_threadsafe(entered_all.set)
        release.wait(10)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    monkeypatch.setattr(http_handler.SPHandler, "do_GET", hold)
    tasks = [asyncio.create_task(client.get("/api/stream")) for _ in range(4)]
    try:
        # Four long-lived delegated requests are more than the two default workers:
        # they must not occupy the executor the rest of Spooler uses.
        await asyncio.wait_for(entered_all.wait(), 1)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 0.5) == "free"
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
        default.shutdown(wait=True)


# ── same-origin WebSocket and old-port warnings ────────────────────────────

async def _ws_session(app, path, *, headers=(), close_after_first=True):
    incoming: asyncio.Queue = asyncio.Queue()
    incoming.put_nowait({"type": "websocket.connect"})
    sent = []
    got_first = asyncio.Event()

    async def receive():
        return await incoming.get()

    async def send(msg):
        sent.append(msg)
        if msg["type"] == "websocket.send":
            got_first.set()

    scope = {
        "type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": list(headers), "client": ("127.0.0.1", 1234), "server": ("test", 80),
        "subprotocols": [],
    }
    task = asyncio.create_task(app(scope, receive, send))
    if close_after_first:
        await asyncio.wait_for(got_first.wait(), 2)
    incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
    try:
        await asyncio.wait_for(task, 2)
    except TimeoutError:
        task.cancel()
    return sent


@pytest.mark.parametrize("path", ["/ws", "/"])
async def test_same_origin_websocket_accepts_and_sends_initial_state(app, monkeypatch, path):
    import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    sent = await _ws_session(app, path)
    assert any(m["type"] == "websocket.accept" for m in sent)
    frames = [json.loads(m["text"]) for m in sent if m["type"] == "websocket.send"]
    assert any(f.get("type") == "tray_map" for f in frames)


async def test_same_origin_websocket_rejects_no_session(app, monkeypatch):
    import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    sent = await _ws_session(app, "/ws", close_after_first=False)
    assert any(m["type"] == "websocket.accept" for m in sent)
    assert any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)


async def test_the_legacy_slash_websocket_warns_and_is_recorded(app, monkeypatch):
    import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        await _ws_session(app, "/")
        await _ws_session(app, "/")
        recs = [r for r in diagnostics.recent_records() if r["code"] == "legacy_ws_path"]
        assert len(recs) == 1 and "removed in 3.1" in recs[0]["message"]
    finally:
        transport.reset_legacy_ws_warnings()


async def test_same_origin_websocket_accepts_a_valid_session(app, monkeypatch):
    import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    token = auth._create_session("viewer")
    try:
        sent = await _ws_session(app, "/ws", headers=[(b"cookie", f"spooler_sid={token}".encode())])
        assert any(m["type"] == "websocket.send" for m in sent)
        assert not any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)
    finally:
        auth._sessions.clear()


def test_the_old_port_warns_once_per_client_and_records_the_removal_release(caplog):
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        with caplog.at_level("WARNING"):
            transport.warn_legacy_ws_client("192.0.2.7")
            transport.warn_legacy_ws_client("192.0.2.7")
        lines = [r.getMessage() for r in caplog.records if "removed in 3.1" in r.getMessage()]
        assert len(lines) == 1
        recs = [r for r in diagnostics.recent_records() if r["code"] == "legacy_ws_port"]
        assert len(recs) == 1 and "removed in 3.1" in recs[0]["message"]
    finally:
        transport.reset_legacy_ws_warnings()


async def test_legacy_handler_uses_the_same_protocol_with_the_warning(monkeypatch):
    import ws_handler
    seen = []

    async def fake_handler(websocket):
        seen.append(websocket)

    class FakeWS:
        remote_address = ("192.0.2.7", 4321)

    monkeypatch.setattr(ws_handler, "browser_handler", fake_handler)
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        ws = FakeWS()
        await transport.legacy_browser_handler(ws)
        assert seen == [ws]
        assert any(r["code"] == "legacy_ws_port" for r in diagnostics.recent_records())
    finally:
        transport.reset_legacy_ws_warnings()
