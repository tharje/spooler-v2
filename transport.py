"""ASGI transport for Spooler (#184).

Slice 1: one FastAPI app on the existing HTTP/HTTPS ports, native routes for
auth/public/health/static/config.js and the same-origin WebSocket, and a
temporary streaming dispatcher to the existing stdlib handler for paths that
have not moved yet. Creating the app has no side effects.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import mimetypes
import os
import posixpath
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.routing import Route

import auth
import diagnostics
import http_common
import http_handler
import moonraker_host
import persistence
import spaghetti
import state
import users
from notify.push import WEBPUSH_AVAILABLE, get_public_key
from spoolman import spoolman_ui_url

log = logging.getLogger(__name__)

# Unported paths still run in the old handler's worker threads and include
# long-lived streams (camera MJPEG). Keep them off the loop's default executor
# so they cannot starve the rest of Spooler's asyncio.to_thread calls
# (accounting and ledger saves, login's bcrypt, static pages).
_DELEGATE_POOL = ThreadPoolExecutor(max_workers=64, thread_name_prefix="http-compat")

# Existing routes still reach the stdlib handler through this module; tests
# and production both use the same auth predicate.
_auth_ok = auth._auth_ok

_WEB_OPEN = ("/login", "/login.html", "/icon.svg", "/favicon.ico", "/sw.js", "/manifest.json",
             "/icon-192.png", "/icon-512.png")

_NOT_BUILT_HTML = (
    "<!doctype html><meta charset=utf-8><title>Spooler: the interface is not built</title>"
    "<body style='font:16px/1.5 system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem'>"
    "<h1>The interface is not built yet</h1>"
    "<p>Spooler's pages are built from <code>web/</code>. The Docker image has them built. "
    "From a checkout, run <code>scripts/install-web.sh</code> to download the build of the latest release, "
    "or <code>cd web &amp;&amp; npm ci &amp;&amp; npm run build</code>, then reload this page.</p>")


def _web_built() -> bool:
    return (http_common.WEB_BUILD_DIR / "index.html").is_file()


def _web_is_open(raw_path: str) -> bool:
    """Decided on the normalised path, so ../ can't walk from an open path to a closed one."""
    path = posixpath.normpath(urllib.parse.unquote(raw_path.split("?")[0]))
    return path in _WEB_OPEN or path.startswith("/_app/")


def _web_target(raw_path: str) -> Path | None:
    """The build's file for a path: the file itself, or a prerendered page
    (/me is me.html). None when it is neither, or would leave the build."""
    root = http_common.WEB_BUILD_DIR.resolve()
    rel = urllib.parse.unquote(raw_path.split("?")[0]).strip("/")
    if not rel:
        return root / "index.html"
    for candidate in (root / rel, root / f"{rel}.html", root / rel / "index.html"):
        c = candidate.resolve()
        if c.is_relative_to(root) and c.is_file():
            return c
    return None


def _response_json(data: Any, status: int = 200, *, headers: dict[str, str] | None = None,
                   cors: bool = False) -> Response:
    body = json.dumps(data).encode()
    hdrs = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if cors:
        hdrs["Access-Control-Allow-Origin"] = "*"
    if headers:
        hdrs.update(headers)
    return Response(content=body, status_code=status, headers=hdrs)


def _record_error(status: int, method: str, path: str) -> None:
    if status >= 500:
        diagnostics.record("http", str(status), f"{method} {path.split('?', 1)[0]}")


def _content_type(filename: str) -> str:
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json",
                                              "image/svg+xml"):
        ctype += "; charset=utf-8"
    return ctype


def _stream_file(path: Path):
    with open(path, "rb") as f:
        while chunk := f.read(64 * 1024):
            yield chunk


def _file_response(path: Path, *, immutable: bool = False, cache_control: str | None = None,
                   status: int = 200, content_type: str | None = None) -> Response:
    if not path.exists():
        return Response(status_code=404, content=b"Not Found", media_type="text/plain")
    headers = {
        "Content-Type": content_type or _content_type(path.name),
        "Content-Length": str(path.stat().st_size),
        "Cache-Control": cache_control or (
            "public, max-age=31536000, immutable" if immutable else "no-cache"),
    }
    return StreamingResponse(_stream_file(path), status_code=status, headers=headers)


def _redirect(location: str, status: int = 302) -> Response:
    return Response(status_code=status, headers={"Location": location})


def _serve_web(raw_path: str) -> Response:
    root = http_common.WEB_BUILD_DIR.resolve()
    target = _web_target(raw_path) or root / "index.html"
    immutable = target.relative_to(root).parts[:2] == ("_app", "immutable")
    return _file_response(target, immutable=immutable)


def _serve_not_built() -> Response:
    body = _NOT_BUILT_HTML.encode()
    return Response(content=body, status_code=503, headers={
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
        "Cache-Control": "no-cache",
    })


def _is_https(request: Request) -> bool:
    return request.url.scheme == "https" or bool(getattr(request, "_is_https", False))


def _client_ip(request: Request) -> str:
    client = request.scope.get("client")
    return client[0] if client else ""


async def _read_body(request: Request, limit: int = http_handler.MAX_BODY) -> bytes | None:
    try:
        raw_len = int(request.headers.get("Content-Length", 0) or 0)
    except ValueError:
        raw_len = 0
    if raw_len > limit:
        return None
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _json_body(raw: bytes) -> dict:
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise ValueError
    return body


async def _json_request(request: Request) -> tuple[dict | None, Response | None]:
    raw = await _read_body(request)
    if raw is None:
        return None, _response_json({"error": "Request body too large"}, 413)
    try:
        return _json_body(raw), None
    except Exception:
        return None, _response_json({"error": "Bad request"}, 400)


def _text_field(body: dict, key: str) -> str | None:
    value = body.get(key, "")
    return value if isinstance(value, str) else None


# ── auth and public native routes ──────────────────────────────────────────

def _auth_status(request: Request) -> Response:
    resp: dict[str, object] = {"setup_required": not users.any_users()}
    if _auth_ok(request):
        resp["spoolman_url"] = spoolman_ui_url()
        user = auth.current_user(request)
        resp["user"] = user
        if auth.AUTH_ENABLED and user:
            resp["permissions"] = sorted(users.permissions_for(user))
            u = users.get_user(user)
            resp["role"] = u["role"] if u else ""
        else:
            resp["permissions"] = list(users.PERMISSION_KEYS)
            resp["role"] = users.ADMIN_ROLE
    return _response_json(resp)


async def _login(request: Request) -> Response:
    ip = _client_ip(request)
    if not auth._check_rate_limit(ip):
        return _response_json({"error": "Too many login attempts, try again later"}, 429)
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    username = _text_field(body, "username")
    password = _text_field(body, "password")
    if username is None or password is None:
        return _response_json({"error": "Bad request"}, 400)
    ok = auth.AUTH_ENABLED and await asyncio.to_thread(users.authenticate, username, password)
    if not ok:
        return _response_json({"error": "Invalid credentials"}, 401)
    auth._reset_rate_limit(ip)
    token = auth._create_session(username)
    return _response_json({"ok": True}, headers={
        "Set-Cookie": auth.session_cookie(token, secure=_is_https(request) or auth.SECURE_COOKIES)})


async def _logout(request: Request) -> Response:
    token = auth._parse_sid(request.headers.get("Cookie", ""))
    auth._invalidate_session(token)
    body = b"{}"
    return Response(content=body, status_code=200, headers={
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "Set-Cookie": auth.session_cookie("", clear=True,
                                          secure=_is_https(request) or auth.SECURE_COOKIES),
    })


async def _setup(request: Request) -> Response:
    if await asyncio.to_thread(users.any_users):
        return _response_json({"error": "Already configured"}, 403)
    if not auth.BCRYPT_AVAILABLE:
        return _response_json({"error": "bcrypt not installed on server"}, 500)
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    raw_username = _text_field(body, "username")
    password = _text_field(body, "password")
    if raw_username is None or password is None:
        return _response_json({"error": "Bad request"}, 400)
    username = raw_username.strip()
    if not username or not password:
        return _response_json({"error": "Username and password are required"}, 400)
    if len(password) < 8:
        return _response_json({"error": "Password must be at least 8 characters"}, 400)
    try:
        await asyncio.to_thread(users.create_user, username, password, users.ADMIN_ROLE)
    except ValueError as e:
        return _response_json({"error": str(e)}, 400)
    except Exception as e:
        return _response_json({"error": str(e)}, 500)
    token = auth._create_session(username)
    log.info(f"[Auth] Initial password set for user '{username}'")
    return _response_json({"ok": True}, headers={
        "Set-Cookie": auth.session_cookie(token, secure=_is_https(request) or auth.SECURE_COOKIES)})


async def _change_password(request: Request) -> Response:
    if not _auth_ok(request):
        return _response_json({"error": "Unauthorized"}, 401)
    if not auth.BCRYPT_AVAILABLE:
        return _response_json({"error": "bcrypt not installed on server"}, 500)
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    password = _text_field(body, "password")
    if password is None:
        return _response_json({"error": "Bad request"}, 400)
    if len(password) < 8:
        return _response_json({"error": "Password must be at least 8 characters"}, 400)
    username = auth.current_user(request)
    if not username:
        return _response_json({"error": "Not signed in"}, 401)
    try:
        await asyncio.to_thread(users.set_password, username, password)
    except ValueError as e:
        return _response_json({"error": str(e)}, 400)
    except Exception as e:
        return _response_json({"error": str(e)}, 500)
    auth.sign_out_other_sessions(username, auth._parse_sid(request.headers.get("Cookie", "")))
    log.info(f"[Auth] Password changed for user '{username}'")
    return _response_json({"ok": True})


def _health() -> Response:
    return _response_json({
        "status": "ok",
        "version": persistence.current_version(),
        "uptime_s": round(time.time() - state.START_TIME),
        "printers": [
            {
                "id": p.id,
                "name": p.name,
                "type": p.printer_type,
                "connected": p.connected,
            }
            for p in state.printers.values()
        ],
    })


def _cert_pem() -> Response:
    path = http_handler.CERT_FILE
    data = path.read_bytes() if path.exists() else b""
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/x-pem-file",
        "Content-Disposition": 'attachment; filename="spooler-cert.pem"',
        "Content-Length": str(len(data)),
    })


def _config_js() -> Response:
    ws_port = int(os.getenv("WS_PORT", "8765"))
    wss_port = int(os.getenv("WSS_PORT", "8766"))
    ws_host = os.getenv("WS_HOST", "")
    body = (
        f"window.SPOOLER_WS_PORT  = {ws_port};\n"
        f"window.SPOOLER_WSS_PORT = {wss_port};\n"
        f"window.SPOOLER_WS_HOST  = {json.dumps(ws_host)};\n"
    ).encode()
    return Response(content=body, status_code=200, headers={
        "Content-Type": "application/javascript",
        "Content-Length": str(len(body)),
        "Cache-Control": "no-cache",
    })


def _push_public_key() -> Response:
    if WEBPUSH_AVAILABLE and get_public_key():
        return _response_json({"publicKey": get_public_key()})
    return _response_json({"error": "Web Push not available"}, 503)


def _spaghetti_image(token: str) -> Response:
    jpeg = spaghetti.take_image(token)
    if jpeg is None:
        return _response_json({"error": "Not found"}, 404)
    return Response(content=jpeg, status_code=200, headers={
        "Content-Type": "image/jpeg",
        "Content-Length": str(len(jpeg)),
        "Cache-Control": "no-store",
    })


def _ask_page():
    from features import is_enabled
    from http_requests import RequestsMixin

    if not is_enabled("print_requests"):
        return _response_json({"error": "Not found"}, 404)
    page = RequestsMixin._ask_page_file()
    if page is None:
        return _response_json({"error": "Not found"}, 404)
    data = page.read_bytes()
    return Response(content=data, status_code=200, headers={
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(data)),
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    })


def _public_request(token: str) -> Response:
    from features import is_enabled
    import print_requests

    if not is_enabled("print_requests"):
        return _response_json({"error": "Not found"}, 404, cors=True)
    view = print_requests.public_view(token)
    if view is None:
        return _response_json({"error": "No such request"}, 404, cors=True)
    return _response_json(view, cors=True)


# ── static/SPA native routing ──────────────────────────────────────────────

def _raw_path(scope: dict) -> str:
    raw = scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        path = bytes(raw).decode("latin-1")
    else:
        path = str(scope.get("path") or "/")
    query = scope.get("query_string") or b""
    if query:
        path += "?" + bytes(query).decode("latin-1")
    return path


def _native_static(request: Request, raw_path: str) -> Response | None:
    """The static/SPA surface that used to live in SPHandler.do_GET.

    Returns None when the path belongs to a route still handled by the
    compatibility dispatcher (API, Spoolman proxy, slicer hosts, ...)."""
    bare, _, query = raw_path.partition("?")
    path = bare

    if bare == "/new" or bare.startswith("/new/"):
        # One leading slash, and no backslash that URL parsing treats as one, so
        # /new//example.com and /new/\example.com stay here.
        target = "/" + bare[len("/new"):].lstrip("/\\") + (f"?{query}" if query else "")
        return _redirect(target, 301)

    if path in ("/login", "/login.html"):
        return _serve_web(raw_path) if _web_built() else _serve_not_built()

    if path in ("/manifest.json", "/icon.svg", "/sw.js", "/favicon.ico",
                "/icon-192.png", "/icon-512.png"):
        if _web_built() and _web_target(path):
            return _serve_web(raw_path)
        static = http_common.WEB_STATIC_DIR / path.lstrip("/")
        if static.is_file():
            return _file_response(static)
        return Response(status_code=404, content=b"Not Found", media_type="text/plain")

    if path.startswith("/api/"):
        return None
    if path.startswith("/octoprint/") or path.startswith(moonraker_host.PATHS):
        return None

    if _web_built() and not _auth_ok(request):
        if _web_is_open(raw_path):
            return _serve_web(raw_path)
        return _redirect("/login?next=" + urllib.parse.quote(raw_path, safe="/"))
    if not _auth_ok(request):
        return _redirect("/login")

    if bare == "/old" or bare.startswith("/old/"):
        rel = bare[len("/old"):].lstrip("/")
        rel = "" if rel in ("index.html", "style.css") or rel.startswith("app-") else rel
        return _redirect("/" + rel + (f"?{query}" if query else ""), 301)

    if _web_built() and bare != "/" and _web_target(bare):
        return _serve_web(raw_path)

    if path in ("/spoolman", "/spoolman/") or path.startswith("/spoolman/"):
        return None

    if (http_handler.proxy_spoolman_enabled()
            and "text/html" in request.headers.get("Accept", "")
            and raw_path not in ("/", "")
            and not Path(bare).suffix):
        return None

    if bare in ("/", "/index.html"):
        return _serve_web(raw_path) if _web_built() else _serve_not_built()
    if _web_built() and not Path(bare).suffix:
        return _serve_web(raw_path)
    if not _web_built() and not Path(bare).suffix:
        return _serve_not_built()

    path_part = raw_path.lstrip("/").split("?")[0] or "index.html"
    if path_part == "changelog.json":
        return _file_response(persistence.CHANGELOG_FILE)
    if http_handler.proxy_spoolman_enabled() and Path(path_part).suffix:
        return None
    return Response(status_code=404, content=b"Not Found", media_type="text/plain")


# ── compatibility dispatcher (stdlib handler behind ASGI) ──────────────────

class _AsgiInputStream:
    """A blocking rfile for the old handler, fed by the ASGI receive call."""

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        self._loop = loop
        self._queue = queue
        self._buf = bytearray()
        self._eof = False

    def _chunk(self) -> bytes:
        if self._eof:
            return b""
        item = asyncio.run_coroutine_threadsafe(self._queue.get(), self._loop).result()
        if item is None:
            self._eof = True
            return b""
        return item

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            chunks = []
            while True:
                chunk = self._chunk()
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        while len(self._buf) < n and not self._eof:
            chunk = self._chunk()
            if not chunk:
                break
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


class _ResponseChannel:
    """A wfile that turns the old handler's socket writes into ASGI events."""

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        self._loop = loop
        self._queue = queue
        self._status = 200
        self._headers: list[tuple[bytes, bytes]] = []
        self._started = False
        self._aborted = threading.Event()

    def abort(self) -> None:
        self._aborted.set()

    def _put(self, item: tuple[str, Any]) -> None:
        if self._aborted.is_set():
            raise ConnectionResetError("client disconnected")
        future = asyncio.run_coroutine_threadsafe(self._queue.put(item), self._loop)
        while True:
            try:
                future.result(timeout=0.2)
                return
            except TimeoutError:
                if self._aborted.is_set():
                    future.cancel()
                    raise ConnectionResetError("client disconnected") from None

    def send_response(self, code: int, message: str | None = None) -> None:
        self._status = int(code)
        self._headers = []

    def send_header(self, keyword: str, value: str) -> None:
        self._headers.append((str(keyword).lower().encode("latin-1"),
                              str(value).encode("latin-1")))

    def end_headers(self) -> None:
        if not self._started:
            self._started = True
            self._put(("start", {
                "type": "http.response.start",
                "status": self._status,
                "headers": self._headers,
            }))

    def write(self, data: Any) -> int:
        if isinstance(data, memoryview):
            data = bytes(data)
        if isinstance(data, str):
            data = data.encode()
        if not self._started:
            self.end_headers()
        if data:
            self._put(("body", bytes(data)))
        return len(data)

    def flush(self) -> None:
        pass


async def _delegate(scope: dict, receive: Any, send: Any) -> None:
    """Run one ASGI request through the existing SPHandler in a worker thread."""
    loop = asyncio.get_running_loop()
    input_queue: asyncio.Queue = asyncio.Queue(maxsize=16)
    output_queue: asyncio.Queue = asyncio.Queue(maxsize=16)
    scope["_spooler_delegated"] = True

    async def feed_input() -> None:
        try:
            while True:
                message = await receive()
                if message["type"] == "http.request":
                    body = message.get("body") or b""
                    if body:
                        await input_queue.put(body)
                    if not message.get("more_body", False):
                        break
                elif message["type"] == "http.disconnect":
                    break
            await input_queue.put(None)
        except asyncio.CancelledError:
            raise

    receiver_task = asyncio.create_task(feed_input())
    channel = _ResponseChannel(loop, output_queue)
    raw_path = _raw_path(scope)
    method = str(scope.get("method") or "GET").upper()
    headers = Headers(raw=scope.get("headers") or [])
    client = scope.get("client") or ("", 0)
    handler: Any = object.__new__(http_handler.SPHandler)
    handler.command = method
    handler.path = raw_path
    handler.request_version = str(scope.get("http_version") or "HTTP/1.1")
    handler.requestline = f"{method} {raw_path} {handler.request_version}"
    handler.headers = headers
    handler.client_address = (client[0], client[1])
    handler.rfile = _AsgiInputStream(loop, input_queue)
    handler.wfile = channel
    handler.send_response = channel.send_response
    handler.send_header = channel.send_header
    handler.end_headers = channel.end_headers
    handler.server = type("_Server", (), {"_is_https": scope.get("scheme") == "https"})()
    handler.directory = str(http_common.WEB_BUILD_DIR)
    handler.close_connection = False

    def run_handler() -> None:
        try:
            do = getattr(handler, f"do_{method}", None)
            if do is None:
                handler.send_error(501, "Unsupported method")
            else:
                do()
        except Exception as exc:
            log.warning("[HTTP] delegated %s %s failed: %s: %s", method,
                        raw_path.split("?", 1)[0], type(exc).__name__, exc)
            diagnostics.record("http", "500", f"{method} {raw_path.split('?', 1)[0]}")
            if not channel._started:
                try:
                    body = b'{"error": "Internal server error"}'
                    channel.send_response(500)
                    channel.send_header("Content-Type", "application/json")
                    channel.send_header("Content-Length", str(len(body)))
                    channel.end_headers()
                    channel.write(body)
                except Exception as exc:
                    log.warning("[HTTP] could not send fallback 500 for %s %s: %s: %s",
                                method, raw_path.split("?", 1)[0], type(exc).__name__, exc)
        finally:
            try:
                channel._put(("end", None))
            except Exception as exc:
                log.debug("[HTTP] response already closed for %s %s: %s: %s",
                          method, raw_path.split("?", 1)[0], type(exc).__name__, exc)

    work_task = loop.run_in_executor(_DELEGATE_POOL, run_handler)
    try:
        while True:
            kind, payload = await output_queue.get()
            if kind == "start":
                await send(payload)
                break
            if kind == "end":
                # A handler that wrote nothing still gets a valid empty response.
                await send({"type": "http.response.start", "status": 204, "headers": []})
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
        while True:
            kind, payload = await output_queue.get()
            if kind == "body":
                await send({"type": "http.response.body", "body": payload, "more_body": True})
            elif kind == "end":
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                break
    except BaseException:
        channel.abort()
        raise
    finally:
        receiver_task.cancel()
        await asyncio.gather(receiver_task, return_exceptions=True)
        # Unblock a handler still waiting on rfile.read after a client disconnect.
        while not input_queue.empty():
            try:
                input_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            input_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        await work_task


class _FallbackApp:
    """Catch-all ASGI endpoint: static pages natively, everything else via the
    temporary dispatcher to SPHandler."""

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        request = Request(scope, receive, send)
        method = str(scope.get("method") or "GET").upper()
        raw_path = _raw_path(scope)
        if method in ("GET", "HEAD"):
            response = await asyncio.to_thread(_native_static, request, raw_path)
            if response is not None:
                if method == "HEAD":
                    headers = dict(response.headers)
                    headers["Content-Length"] = headers.get("Content-Length", "0")
                    await Response(status_code=response.status_code, headers=headers)(
                        scope, receive, send)
                else:
                    await response(scope, receive, send)
                return
        await _delegate(scope, receive, send)


# ── WebSocket native routes ────────────────────────────────────────────────

class _StarletteWebSocket:
    """Keeps ws_handler's existing connection protocol over ASGI."""

    def __init__(self, websocket: WebSocket):
        self._ws = websocket
        self._spooler_user = ""

    @property
    def request_headers(self) -> Headers:
        return self._ws.headers

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        message = await self._ws.receive()
        if message["type"] == "websocket.disconnect":
            raise StopAsyncIteration
        if message.get("text") is not None:
            return message["text"]
        return (message.get("bytes") or b"").decode("utf-8", "replace")

    async def send(self, data: str) -> None:
        if isinstance(data, bytes):
            await self._ws.send_bytes(data)
        else:
            await self._ws.send_text(data)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        await self._ws.close(code, reason)


async def _ws_endpoint(websocket: WebSocket) -> None:
    from ws_handler import browser_handler
    if websocket.url.path == "/":
        client = websocket.client.host if websocket.client else ""
        warn_legacy_ws_client(client, surface="path /", code="legacy_ws_path")
    await websocket.accept()
    await browser_handler(_StarletteWebSocket(websocket))


# ── legacy old WebSocket ports (#186) ──────────────────────────────────────

_legacy_ws_warned: collections.OrderedDict[tuple[str, str], None] = collections.OrderedDict()
_legacy_ws_lock = threading.Lock()
_LEGACY_WS_WARNED_LIMIT = 1024


def reset_legacy_ws_warnings() -> None:
    """Test helper: forget which old-port clients have already warned."""
    with _legacy_ws_lock:
        _legacy_ws_warned.clear()


def warn_legacy_ws_client(client: str, *, surface: str = "port",
                          code: str = "legacy_ws_port") -> None:
    """Log and record a deprecated WebSocket surface once per client, with the release."""
    key = (surface, client)
    with _legacy_ws_lock:
        if key in _legacy_ws_warned:
            return
        _legacy_ws_warned[key] = None
        while len(_legacy_ws_warned) > _LEGACY_WS_WARNED_LIMIT:
            _legacy_ws_warned.popitem(last=False)
    log.warning("[WS] Old WebSocket %s used by %s; removed in 3.1. Use /ws instead.",
                surface, client)
    diagnostics.record("http", code,
                       f"old WebSocket {surface} used by {client}, removed in 3.1")


async def legacy_browser_handler(websocket: Any) -> None:
    """The 8765/8766 listener's handler: same protocol, with the #186 warning."""
    from ws_handler import browser_handler
    address = getattr(websocket, "remote_address", None)
    client = str(address[0]) if isinstance(address, (tuple, list)) and address else str(address)
    warn_legacy_ws_client(client)
    await browser_handler(websocket)


# ── app factory ────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def _cors_options(request: Request, call_next):
        if request.method == "OPTIONS":
            return Response(status_code=200, headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization",
            })
        response = await call_next(request)
        if response.status_code >= 500 and not request.scope.get("_spooler_delegated"):
            _record_error(response.status_code, request.method, request.url.path)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "Bad request"
        return _response_json({"error": detail}, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_exception(request: Request, exc: RequestValidationError):
        return _response_json({"error": "Bad request"}, 400)

    @app.exception_handler(Exception)
    async def _unhandled_exception(request: Request, exc: Exception):
        log.error("[HTTP] %s %s failed: %s: %s", request.method,
                  request.url.path, type(exc).__name__, exc)
        _record_error(500, request.method, request.url.path)
        return _response_json({"error": "Internal server error"}, 500)

    app.add_api_route("/api/health", lambda: _health(), methods=["GET"])
    app.add_api_route("/api/auth-status", _auth_status, methods=["GET"])
    app.add_api_route("/api/login", _login, methods=["POST"])
    app.add_api_route("/api/logout", _logout, methods=["POST"])
    app.add_api_route("/api/setup", _setup, methods=["POST"])
    app.add_api_route("/api/change-password", _change_password, methods=["POST"])
    app.add_api_route("/api/push-public-key", lambda: _push_public_key(), methods=["GET"])
    app.add_api_route("/api/spaghetti-image/{token}", lambda token: _spaghetti_image(token),
                      methods=["GET"])
    app.add_api_route("/api/public/requests/{token}", lambda token: _public_request(token),
                      methods=["GET"])
    app.add_api_route("/ask", lambda: _ask_page(), methods=["GET"])
    app.add_api_route("/ask.html", lambda: _ask_page(), methods=["GET"])
    app.add_api_route("/config.js", lambda: _config_js(), methods=["GET"])
    app.add_api_route("/cert.pem", lambda: _cert_pem(), methods=["GET"])

    app.add_api_websocket_route("/ws", _ws_endpoint)
    app.add_api_websocket_route("/", _ws_endpoint)

    app.router.routes.append(Route(
        "/{full_path:path}", _FallbackApp(), include_in_schema=False,
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]))
    return app


def ssl_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx
