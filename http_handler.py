"""
HTTP request handler: static files + /api/ routes.
"""

import asyncio
import json
import mimetypes
import posixpath
import logging
import ssl
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from collections.abc import Callable
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import os
import diagnostics
import state
import visibility
from auth import (
    AUTH_ENABLED, BCRYPT_AVAILABLE, SECURE_COOKIES, SESSION_COOKIE,
    _auth_ok, _check_rate_limit, _create_session, _invalidate_session,
    _parse_sid, _reset_rate_limit, current_user, has_permission,
)
import users
from backup import list_auto_backups
from features import describe_all as describe_all_features, is_enabled
from persistence import DATA_DIR, current_version, load_history
from notify.push import WEBPUSH_AVAILABLE, get_public_key
from spoolman import get_spoolman_db, get_spoolman_url, spoolman_ui_url
import http_common
from http_external import ExternalRoutesMixin
from http_proxy import ProxyMixin
from http_forensics import ForensicsMixin
from http_admin import AdminMixin
from http_requests import RequestsMixin
from http_moonraker import MoonrakerMixin
import moonraker_host
import config
import control
import idle_guard
import auth
import job_queue
import me
import persistence
from notify import push
from notify import user_channels
import api_tokens
import spaghetti
import update_check
from notify import notifiers

log = logging.getLogger(__name__)

try:
    import bcrypt as _bcrypt
except ImportError:
    _bcrypt = None  # type: ignore

CERT_FILE = DATA_DIR / "cert.pem"
KEY_FILE  = DATA_DIR / "key.pem"

MAX_BODY = 100 * 1024 * 1024  # 100 MB
EXTERNAL_MAX_BODY = 16 * 1024  # the external API only ever takes a few bytes of JSON

_current_version = current_version  # kept as a module-local alias; call sites unchanged

def proxy_spoolman_enabled() -> bool:
    # Read live (not a module constant) so a change in Settings -> Integrations
    # takes effect immediately -- every call site below already calls this
    # function rather than checking a cached value.
    return config.get("spoolman.proxy")


def _server_settings_readonly() -> dict:
    """Server network/auth settings -- deliberately never editable from the
    UI (a wrong value here could lock the user out), shown read-only in
    Settings -> Integrations alongside the fields that ARE editable there."""
    return {
        "HTTP_PORT":     os.getenv("HTTP_PORT", "8080"),
        "HTTPS_PORT":    os.getenv("HTTPS_PORT", "8443"),
        "WS_PORT":       os.getenv("WS_PORT", "8765"),
        "WSS_PORT":      os.getenv("WSS_PORT", "8766"),
        "HTTPS_ENABLED": os.getenv("HTTPS_ENABLED", "true"),
        "AUTH_ENABLED":  os.getenv("AUTH_ENABLED", "true"),
        "DATA_DIR":      str(DATA_DIR),
    }


def ensure_ssl_cert() -> bool:
    if CERT_FILE.exists() and KEY_FILE.exists():
        return True
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "127.0.0.1"
    try:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(KEY_FILE), "-out", str(CERT_FILE),
                "-days", "3650", "-nodes",
                "-subj", "/CN=spooler.local",
                "-addext", f"subjectAltName=IP:{local_ip},IP:127.0.0.1,DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )
        log.info(f"[SSL] Certificate generated (IP: {local_ip})")
        return True
    except Exception as e:
        log.warning(f"[SSL] Could not generate certificate: {e}")
        return False


# The frontend's directories live in http_common.py: the /ask page
# (http_requests) needs them too, and importing this module for them made an
# import cycle (issue #224).
# What a signed-out browser may load of the frontend: the sign-in page,
# the files it is built from, and what an installed app fetches on its own.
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


class SPHandler(ExternalRoutesMixin, ProxyMixin, AdminMixin, ForensicsMixin, RequestsMixin, MoonrakerMixin, SimpleHTTPRequestHandler):
    """Serve the frontend (web/build) and handle /api/ calls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(http_common.WEB_BUILD_DIR), **kwargs)

    def log_message(self, fmt, *args):
        pass  # silence access log

    def _serve_web(self) -> None:
        """web/build at /. A page is its prerendered file (/me is me.html); any
        other path gets index.html, so the app's own routes work on reload.
        The hashed files under _app/immutable/ never change and can be cached
        for good; everything else is checked on every load."""
        root = http_common.WEB_BUILD_DIR.resolve()
        target = _web_target(self.path) or root / "index.html"
        immutable = target.relative_to(root).parts[:2] == ("_app", "immutable")
        self._serve_file(target, immutable)

    def _serve_file(self, target: Path, immutable: bool = False) -> None:
        data = target.read_bytes()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable" if immutable else "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _serve_not_built(self) -> None:
        """A checkout that has not built the frontend: say how, instead of a blank page."""
        data = _NOT_BUILT_HTML.encode()
        self.send_response(503)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _record_server_error(self, status: int) -> None:
        """A 5xx is a boundary worth keeping in the diagnostics records; the
        query string is dropped because it can carry a token."""
        if status < 500:
            return
        method = getattr(self, "command", "") or "-"
        path = getattr(self, "path", "").split("?", 1)[0]
        diagnostics.record("http", str(status), f"{method} {path}")

    def _send_text(self, status: int, text: str) -> None:
        self._record_server_error(status)
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── Auth helpers ─────────────────────────────────────────────────────────

    def _check_auth(self) -> bool:
        if _auth_ok(self):
            return True
        if self.path.startswith("/api/"):
            self._json({"error": "Unauthorized"}, 401)
        else:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
        return False

    def _require(self, perm: str) -> bool:
        """Authenticated AND the user's role grants `perm`. Sends 401 (not
        logged in) or 403 (logged in, lacks the permission) and returns False
        otherwise. When login is off, or a single open/admin session has no
        bound identity, this is just the login check."""
        if not self._check_auth():
            return False
        if has_permission(self, perm):
            return True
        self._json({"error": "forbidden", "need": perm}, 403)
        return False

    # The API key reading a camera or snapshot (#149), set by _camera_gate on
    # this request only; None everywhere else.
    _camera_key: dict | None = None

    def _camera_gate(self) -> bool:
        """The camera and snapshot reads' login check: a browser session as
        before, or an API key with `view` as the Basic password (#149). Sends
        the refusal and returns False otherwise."""
        reader = auth.camera_reader(self, keys_on=is_enabled("external_api"))
        if reader.kind == "refused":
            if reader.status == 429:
                self._json({"error": "Too many failed attempts, try again later"}, 429)
                return False
            body = json.dumps({"error": "Unauthorized"}).encode()
            self._record_server_error(401)
            self.send_response(401)
            if reader.challenge:
                self.send_header("WWW-Authenticate", 'Basic realm="Spooler"')
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False
        if reader.kind == "key":
            if not api_tokens.has_scope(reader.key or {}, "view"):
                self._json({"error": "This key can't read cameras: make one with the scope 'read'"}, 403)
                return False
            self._camera_key = reader.key
        return True

    def _can_see_printer(self, printer_id: str) -> bool:
        """Whether the signed-in user is allowed to see/act on this printer.
        Login off or no bound identity (single-admin/tests) → yes. A camera
        read by API key (#149): the key's own printer set."""
        if self._camera_key is not None:
            return api_tokens.covers(self._camera_key, printer_id)
        if not AUTH_ENABLED:
            return True
        user = current_user(self)
        if not user:
            return True
        return users.can_see_printer(user, printer_id)

    def _me_profile(self) -> dict:
        """Everything the signed-in user's "Me" page shows (only their own data)."""
        user = current_user(self)
        ids = self._visible_printer_ids()
        u = users.get_user(user) if user else None
        roles = {r["name"]: r for r in users.list_roles()}
        role = roles.get((u or {}).get("role", ""))
        perms = users.permissions_for(user) if user else set(users.PERMISSION_KEYS)
        own = push.user_event_choices(user) if user else None
        if own is not None:
            events_on = sum(1 for v in own.values() if v)
        else:
            events_on = sum(1 for v in push.load_notif_settings().values() if isinstance(v, dict) and v.get("enabled"))
        visible = [{"id": pid, "name": p.name} for pid, p in state.printers.items() if pid in ids]
        return me.profile(
            user, role=role, permission_labels=dict(users.PERMISSIONS), permissions=perms,
            printers=sorted(visible, key=lambda x: x["name"].lower()),
            all_printers=len(visible) == len(state.printers),
            jobs=job_queue.list_jobs(),
            commands=control.read_log(ids, {pid: p.name for pid, p in state.printers.items()}, limit=200),
            subs=list(push._push_subs),
            history=self._visible_history(persistence.load_history()),
            events_own=own is not None, events_on=events_on,
            channels_on=len(user_channels.active(user)) if user else 0,
            sessions=auth.user_session_count(user) if user else 0)

    def _visible_printer_ids(self) -> set:
        if not AUTH_ENABLED:
            return set(state.printers)
        user = current_user(self)
        if not user:
            return set(state.printers)
        return users.visible_printer_ids(user, list(state.printers))

    def _visible_history_printer_ids(self) -> set | None:
        """The history printer ids this caller may see, or None when login is
        off/unbound (no filtering). Derived from the history itself so removed
        or offline printers keep their prints."""
        if not AUTH_ENABLED:
            return None
        user = current_user(self)
        if not user:
            return None
        # Include configured printers too: a print finishing between this query
        # and the history load on a newly seen printer must not be omitted.
        candidates = persistence.history_printer_ids() | set(state.printers)
        return users.visible_printer_ids(user, candidates)

    def _visible_history(self, history: list) -> list:
        """Only the prints of printers this caller may see.

        The candidates come from the history itself, not from the connected
        printers, so a printer that was removed or is offline keeps its prints
        with the users who may see it. An entry with no printer id (older
        history) is left in: it cannot be attributed to one.
        """
        visible = self._visible_history_printer_ids()
        if visible is None:
            return history
        scope = visibility.PrinterScope(frozenset(visible))
        return [e for e in history if scope.allows(e.get("printer_id"))]

    def _token_printer_scope(self):
        """What a key made in this session may see: "*" when the caller sees
        every printer (login off, no bound identity, or an all-printer role),
        else the printer ids their role or own override allows."""
        if not AUTH_ENABLED:
            return users.ALL_PRINTERS
        user = current_user(self)
        if not user:
            return users.ALL_PRINTERS
        return users.printer_scope_for(user, state.printers)

    def _require_printer(self, printer_id: str) -> bool:
        """Guard a per-printer endpoint; 403 (as 'not found' so hidden printers
        stay invisible) when the user may not see it."""
        if self._can_see_printer(printer_id):
            return True
        self._json({"error": "Printer not found"}, 404)
        return False

    def _session_cookie(self, token: str, clear: bool = False) -> str:
        is_secure = SECURE_COOKIES or getattr(self.server, "_is_https", False)
        if clear:
            value = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        else:
            # SameSite=Lax (not Strict) so an installed PWA keeps its session:
            # Strict withholds the cookie on the PWA's cold-start navigation
            # (icon tap), so "/" 302s to /login even though the session is still
            # valid. Lax still blocks CSRF on cross-site POST/fetch. Max-Age
            # matches the server-side SESSION_TTL so the cookie also survives the
            # OS killing the app in the background.
            value = f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={auth.SESSION_TTL}"
        if is_secure:
            value += "; Secure"
        return value

    def _read_body(self) -> bytes | None:
        raw = int(self.headers.get("Content-Length", 0))
        if raw > MAX_BODY:
            self._json({"error": "Request body too large"}, 413)
            return None
        return self.rfile.read(raw) if raw else None

    def _handle_login(self):
        ip = self.client_address[0]
        if not _check_rate_limit(ip):
            self._json({"error": "Too many login attempts, try again later"}, 429)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        username = body.get("username", "")
        password = body.get("password", "")

        ok = AUTH_ENABLED and users.authenticate(username, password)
        if not ok:
            self._json({"error": "Invalid credentials"}, 401)
            return

        _reset_rate_limit(ip)
        token = _create_session(username)
        resp = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.send_header("Set-Cookie", self._session_cookie(token))
        self.end_headers()
        self.wfile.write(resp)

    def _handle_logout(self):
        token = _parse_sid(self.headers.get("Cookie", ""))
        _invalidate_session(token)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.send_header("Set-Cookie", self._session_cookie("", clear=True))
        self.end_headers()
        self.wfile.write(b"{}")

    def _handle_setup(self):
        if users.any_users():
            self._json({"error": "Already configured"}, 403)
            return
        if not BCRYPT_AVAILABLE or not _bcrypt:
            self._json({"error": "bcrypt not installed on server"}, 500)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        username = body.get("username", "").strip()
        password = body.get("password", "")
        if not username or not password:
            self._json({"error": "Username and password are required"}, 400)
            return
        if len(password) < 8:
            self._json({"error": "Password must be at least 8 characters"}, 400)
            return
        try:
            users.create_user(username, password, users.ADMIN_ROLE)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception as e:
            self._json({"error": str(e)}, 500)
            return
        token = _create_session(username)
        resp = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.send_header("Set-Cookie", self._session_cookie(token))
        self.end_headers()
        self.wfile.write(resp)
        log.info(f"[Auth] Initial password set for user '{username}'")

    def _handle_change_password(self):
        if not BCRYPT_AVAILABLE or not _bcrypt:
            self._json({"error": "bcrypt not installed on server"}, 500)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        password = body.get("password", "")
        if len(password) < 8:
            self._json({"error": "Password must be at least 8 characters"}, 400)
            return
        username = current_user(self)
        if not username:
            self._json({"error": "Not signed in"}, 401)
            return
        try:
            users.set_password(username, password)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception as e:
            self._json({"error": str(e)}, 500)
            return
        # Anyone signed in with the old password elsewhere is signed out; this session stays.
        auth.sign_out_other_sessions(username, _parse_sid(self.headers.get("Cookie", "")))
        self._json({"ok": True})
        log.info(f"[Auth] Password changed for user '{username}'")

    # ── Camera proxy ──────────────────────────────────────────────────────────

    # ── External API (other programs, API-key auth) ──────────────────────────

    # ── Thumbnail proxy ───────────────────────────────────────────────────────
    # CC1: http://{ip}:80/thumbnail/{bare_filename}  (no auth needed)
    # CC2: no accessible thumbnail endpoint — skipped client-side

    # ── Spoolman proxy ────────────────────────────────────────────────────────

    # ── HTTP verbs ────────────────────────────────────────────────────────────

    def do_GET(self):
        if self.path.startswith("/api/external/"):
            self._handle_external("GET")
            return
        if self.path.startswith("/octoprint/"):       # a slicer, with its own API key (slicer_upload.py)
            self._handle_octoprint("GET")
            return
        if self.path.startswith(moonraker_host.PATHS):   # OrcaSlicer's Moonraker printer, by API key (#145)
            self._handle_moonraker("GET")
            return
        # Print requests from outside: the request page and one request by its token (http_requests.py)
        if self.path.split("?")[0] in ("/ask", "/ask.html"):
            self._handle_ask_page()
            return
        if self.path.startswith("/api/public/requests/"):
            self._handle_public_request()
            return
        # Camera endpoints sit above the session gate: they carry their own
        # guards — per-user visibility (with the session check the global gate
        # would have done). The snapshot URL carries a print's history id; the
        # handler resolves its printer and checks visibility. Home Assistant
        # gets the camera through MQTT instead.
        if self.path.startswith("/api/snapshot/"):
            # The id is a print's history id, not a printer id: the handler
            # resolves it and checks whether its printer is visible.
            if self._camera_gate():
                self._handle_snapshot()
            return
        if self.path.startswith("/api/camera/"):
            pid = urllib.parse.unquote(self.path[len("/api/camera/"):].split("?")[0])
            if self._camera_gate() and self._require_printer(pid):
                self._proxy_camera()
            return
        # Auth-exempt routes
        if self.path == "/cert.pem":
            data = CERT_FILE.read_bytes() if CERT_FILE.exists() else b""
            self.send_response(200)
            self.send_header("Content-Type", "application/x-pem-file")
            self.send_header("Content-Disposition", 'attachment; filename="spooler-cert.pem"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if _web_built() and self.path.split("?")[0].rstrip("/") in ("/login", "/login.html"):
            self._serve_web()
            return
        if self.path in ("/login", "/login.html"):
            self._serve_not_built()
            return
        if self.path in ("/manifest.json", "/icon.svg", "/sw.js", "/favicon.ico", "/icon-192.png", "/icon-512.png"):
            # The installed app's files, at the same addresses as ever, so an installed
            # app and its push subscription carry on: from the build, or web/static.
            if _web_built() and _web_target(self.path):
                self._serve_web()
            elif (http_common.WEB_STATIC_DIR / self.path.lstrip("/")).is_file():
                self._serve_file(http_common.WEB_STATIC_DIR / self.path.lstrip("/"))
            else:
                super().do_GET()
            return
        if self.path == "/config.js":
            ws_port  = int(os.getenv("WS_PORT",  "8765"))
            wss_port = int(os.getenv("WSS_PORT", "8766"))
            ws_host  = os.getenv("WS_HOST", "")
            body = (
                f"window.SPOOLER_WS_PORT  = {ws_port};\n"
                f"window.SPOOLER_WSS_PORT = {wss_port};\n"
                f"window.SPOOLER_WS_HOST  = {json.dumps(ws_host)};\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/auth-status":
            resp: dict[str, object] = {"setup_required": not users.any_users()}
            if _auth_ok(self):
                resp["spoolman_url"] = spoolman_ui_url()
                user = current_user(self)
                resp["user"] = user
                if AUTH_ENABLED and user:
                    resp["permissions"] = sorted(users.permissions_for(user))
                    u = users.get_user(user)
                    resp["role"] = u["role"] if u else ""
                else:
                    # login off, or a single open/admin session with no bound identity
                    resp["permissions"] = list(users.PERMISSION_KEYS)
                    resp["role"] = users.ADMIN_ROLE
            self._json(resp)
            return

        if self.path == "/api/health":
            # No auth required — this is what Docker's HEALTHCHECK and external
            # monitoring hit, which won't carry a session cookie. Only reports
            # connection liveness, nothing sensitive (no IPs, no access codes).
            import time as _time
            self._json({
                "status":   "ok",
                "version":  _current_version(),
                "uptime_s": round(_time.time() - state.START_TIME),
                "printers": [
                    {
                        "id":        p.id,
                        "name":      p.name,
                        "type":      p.printer_type,
                        "connected": p.connected,
                    }
                    for p in state.printers.values()
                ],
            })
            return

        if self.path.startswith("/api/spaghetti-image/"):
            # One-time address for the detector container, which has no session. The random
            # address is the credential: it works once, for a few seconds, for one picture.
            jpeg = spaghetti.take_image(self.path.split("?")[0].rsplit("/", 1)[1])
            if jpeg is None:
                self._json({"error": "Not found"}, 404)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(jpeg)
            return

        if self.path == "/api/push-public-key":
            # Public key is safe to expose without auth — it's literally a public key.
            # Service workers need it to renew expired subscriptions without a session cookie.
            if WEBPUSH_AVAILABLE and get_public_key():
                self._json({"publicKey": get_public_key()})
            else:
                self._json({"error": "Web Push not available"}, 503)
            return

        if self.path == "/api/notification-settings":
            if not self._check_auth():
                return
            self._handle_notification_settings_get()
            return

        bare, _, query = self.path.partition("?")
        # The new frontend was at /new/ while it was being built: same page, at /.
        if bare == "/new" or bare.startswith("/new/"):
            self.send_response(301)
            self.send_header("Location", (bare[len("/new"):] or "/") + (f"?{query}" if query else ""))
            self.end_headers()
            return

        # Signed out, the new frontend opens only its sign-in page and the files
        # that page needs; any other page sends you there, and back after.
        if _web_built() and not self.path.startswith("/api/") and not _auth_ok(self):
            if _web_is_open(self.path):
                self._serve_web()
            else:
                self.send_response(302)
                self.send_header("Location", "/login?next=" + urllib.parse.quote(self.path, safe="/"))
                self.end_headers()
            return

        if not self._check_auth():
            return

        # The previous interface (/old/) is gone: a bookmark lands on the page that replaced it.
        if bare == "/old" or bare.startswith("/old/"):
            rel = bare[len("/old"):].lstrip("/")
            rel = "" if rel in ("index.html", "style.css") or rel.startswith("app-") else rel
            self.send_response(301)
            self.send_header("Location", "/" + rel + (f"?{query}" if query else ""))
            self.end_headers()
            return

        # The new frontend's own pages and files come first, ahead of the
        # Spoolman UI proxy's catch-all below (which would take /spools).
        if _web_built() and bare != "/" and not bare.startswith("/api/") and _web_target(bare):
            self._serve_web()
            return

        # Spoolman — either proxy through our server or redirect directly to it.
        # After the login check: Spoolman has no login of its own, so through the
        # proxy it is only as private as Spooler is.
        if self.path in ("/spoolman", "/spoolman/"):
            if proxy_spoolman_enabled():
                if self.path == "/spoolman":
                    self.send_response(302)
                    self.send_header("Location", "/spoolman/")
                    self.end_headers()
                else:
                    self._proxy_spoolman_ui("GET", "/")
            else:
                self.send_response(302)
                self.send_header("Location", get_spoolman_url() + "/")
                self.end_headers()
            return
        if proxy_spoolman_enabled() and self.path.startswith("/spoolman/"):
            sm_path = self.path[len("/spoolman"):]
            self._proxy_spoolman_ui("GET", sm_path or "/")
            return
        # Spoolman's own JS calls /api/v1/ directly — only proxy when enabled
        if proxy_spoolman_enabled() and self.path.startswith("/api/v1/"):
            self._proxy_spoolman_ui("GET", self.path)
            return

        if self.path == "/api/my-notifications":
            self._handle_my_notifications_get()
        elif self.path.split("?")[0] == "/api/control/log":
            # Advanced-control command log, for one printer (?printer=<id>) or all the user can see.
            if self._require("printer.advanced"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                ids = self._visible_printer_ids()
                want_list = q.get("printer") or []
                want = want_list[0] if want_list else None
                if want:
                    ids = ids & {want}
                names = {pid: p.name for pid, p in state.printers.items()}
                self._json(control.read_log(ids, names))
        elif self.path == "/api/me":
            self._json(self._me_profile())
        elif self.path == "/api/control/idle-guard":
            # Idle guard setting and, per visible printer, seconds until its heaters turn off.
            if self._require("printer.advanced"):
                self._json({"minutes": idle_guard.minutes(),
                            "can_edit": has_permission(self, "settings.manage"),
                            "printers": {pid: idle_guard.seconds_left(pid) for pid in self._visible_printer_ids()}})
        elif self.path == "/api/my-channels":
            self._handle_my_channels_get()
        elif self.path == "/api/features":
            self._json(describe_all_features())
        elif self.path.split("?")[0] == "/api/ui":
            self._handle_ui_get()
        elif self.path.split("?")[0] == "/api/plugins":
            if self._require("settings.manage"):
                self._handle_plugin_list()
        elif (self.path.split("?")[0].startswith("/api/plugins/")
              and self.path.split("?")[0].endswith("/settings")):
            if self._require("settings.manage"):
                path = self.path.split("?")[0]
                rest = path[len("/api/plugins/"):-len("/settings")]
                if "/" in rest or not rest:
                    self._json({"error": "Not found"}, 404)
                else:
                    self._handle_plugin_settings_get(urllib.parse.unquote(rest))
        elif self.path.split("?")[0] == "/api/diagnostics":
            self._handle_diagnostics()
        elif self.path.split("?")[0] == "/api/forensics":
            self._handle_forensics_status()
        elif self.path.split("?")[0] == "/api/forensics/recent":
            self._handle_forensics_recent()
        elif self.path.split("?")[0] == "/api/forensics/export":
            self._handle_forensics_export()
        elif self.path.split("?")[0].startswith("/api/forensics/captures/"):
            self._handle_forensics_capture_get()
        elif self.path == "/api/integrations":
            if self._require("settings.manage"):
                self._json({
                    "fields": config.describe_all(),
                    "tests": {k: config.last_test_result(k) for k in ("spoolman", "spaghetti", *notifiers.CHANNELS)},
                    "server_settings": _server_settings_readonly(),
                })
        elif self.path == "/api/update-status":
            self._json(update_check.footer_notices())
        elif self.path == "/api/api-tokens":
            if self._require("apitokens.manage"):
                self._json({"tokens": api_tokens.list_tokens(), "max": api_tokens.MAX_TOKENS})
        elif self.path == "/api/users":
            if self._require("users.manage"):
                self._handle_users_list()
        elif self.path == "/api/roles":
            if self._require("users.manage"):
                self._handle_roles_list()
        elif self.path == "/api/spoolman-ledger":
            self._handle_ledger_list()
        elif self.path == "/api/service":
            self._handle_service_get()
        elif self.path == "/api/security-status":
            import auth
            self._json({"auth_enabled": bool(auth.AUTH_ENABLED)})
        elif self.path.split("?")[0] == "/api/stats":
            self._handle_stats()
        elif self.path.split("?")[0] == "/api/history.csv":
            self._handle_history_csv()
        elif self.path.split("?")[0] == "/api/history/export":
            self._handle_history_export()
        elif self.path.startswith("/api/thumbnail/"):
            self._proxy_thumbnail()
        elif self.path == "/api/printers":
            visible = self._visible_printer_ids()
            self._json([p.to_dict() for p in state.printers.values() if p.id in visible])
        elif self.path == "/api/history":
            self._json(load_history(printer_ids=self._visible_history_printer_ids()))
        elif self.path == "/api/queue":
            self._handle_queue_list()
        elif self.path.startswith("/api/queue/") and self.path.split("?")[0].endswith("/thumbnail"):
            self._handle_queue_thumbnail()
        elif self.path == "/api/requests":
            self._handle_requests_list()
        elif self.path.startswith("/api/requests/") and "/files/" in self.path:
            self._handle_requests_file_get()
        elif self.path.startswith("/api/lookup-ean"):
            if not is_enabled("spoolman"):
                self._json({"error": "feature_disabled", "feature": "spoolman"}, 403)
                return
            qs     = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(qs)
            ean    = params.get("ean", [""])[0].strip()
            if not ean:
                self._json({"error": "ean required"}, 400)
                return
            db = get_spoolman_db()
            for item in db:
                if ean in (item.get("ean") or []):
                    self._json(item)
                    return
            self._json({"error": "Not found"}, 404)
        elif self.path == "/api/filament-meta":
            if not is_enabled("spoolman"):
                self._json({"error": "feature_disabled", "feature": "spoolman"}, 403)
                return
            db     = get_spoolman_db()
            brands = sorted({item.get("manufacturer", "") for item in db if item.get("manufacturer")})
            mat_map: dict = {}
            for item in db:
                mat = item.get("material") or ""
                den = item.get("density")
                if mat and mat not in mat_map and den:
                    mat_map[mat] = den
            materials = [{"name": m, "density": mat_map[m]} for m in sorted(mat_map)]
            self._json({"brands": brands, "materials": materials})
        elif self.path == "/api/backup" or self.path.startswith("/api/backup?"):
            # A backup holds printer access codes, password hashes and the push key.
            if self._require("backup.manage"):
                self._handle_backup_download()
        elif self.path == "/api/backups":
            if not self._require("backup.manage"):
                return
            if not is_enabled("backup"):
                self._json({"error": "feature_disabled", "feature": "backup"}, 403)
                return
            self._json(list_auto_backups())
        elif self.path.startswith("/api/backups/"):
            if self._require("backup.manage"):
                self._handle_backup_file_download()
        elif self.path.startswith("/api/spoolman"):
            self._proxy_spoolman("GET", self.path[len("/api/spoolman"):], None)
        elif (
            # Every page of the new frontend is a prerendered file, served above;
            # any other page is still Spoolman's, as before.
            proxy_spoolman_enabled()
            and "text/html" in self.headers.get("Accept", "")
            and self.path not in ("/", "")
            and not Path(self.path.split("?")[0]).suffix
        ):
            # Spoolman SPA sub-route (e.g. /spools after client-side navigation + refresh)
            self._proxy_spoolman_ui("GET", "/")
        elif self.path.split("?")[0] in ("/", "/index.html"):
            if _web_built():
                self._serve_web()
            else:
                self._serve_not_built()
        elif _web_built() and not Path(self.path.split("?")[0]).suffix:
            self._serve_web()           # one of the app's own routes, on reload
        elif not _web_built() and not Path(self.path.split("?")[0]).suffix:
            self._serve_not_built()
        else:
            # Other paths with a file name: the changelog, or Spoolman's static assets
            # when it is proxied (favicon, kofi logo and so on, rendered without /spoolman/).
            path_part = self.path.lstrip("/").split("?")[0] or "index.html"
            if path_part == "changelog.json":
                self._serve_file(persistence.CHANGELOG_FILE)     # the footer's "what's new"
            elif proxy_spoolman_enabled() and Path(path_part).suffix:
                self._proxy_spoolman_ui("GET", self.path.split("?")[0])
            else:
                super().do_GET()

    def do_PATCH(self):
        if self.path.startswith("/api/external/"):
            self._handle_external("PATCH")
            return
        if not self._check_auth():
            return
        if self.path == "/api/features":
            if self._require("settings.manage"):
                self._handle_patch_features()
            return
        plugin_settings = self.path.split("?")[0]
        if (plugin_settings.startswith("/api/plugins/")
                and plugin_settings.endswith("/notify")):
            if self._require("settings.manage"):
                rest = plugin_settings[len("/api/plugins/"):-len("/notify")]
                if "/" in rest or not rest:
                    self._json({"error": "Not found"}, 404)
                else:
                    self._handle_plugin_notify_patch(urllib.parse.unquote(rest))
            return
        if (plugin_settings.startswith("/api/plugins/")
                and plugin_settings.endswith("/settings")):
            if self._require("settings.manage"):
                rest = plugin_settings[len("/api/plugins/"):-len("/settings")]
                if "/" in rest or not rest:
                    self._json({"error": "Not found"}, 404)
                else:
                    self._handle_plugin_settings_patch(urllib.parse.unquote(rest))
            return
        if self.path == "/api/integrations":
            if self._require("settings.manage"):
                self._handle_patch_integrations()
            return
        if self.path == "/api/my-channels":
            self._handle_my_channels_update()
            return
        if self.path.startswith("/api/users/"):
            if self._require("users.manage"):
                self._handle_users_update(urllib.parse.unquote(self.path[len("/api/users/"):]))
            return
        if self.path.startswith("/api/roles/"):
            if self._require("users.manage"):
                self._handle_roles_update(urllib.parse.unquote(self.path[len("/api/roles/"):]))
            return
        if self.path.startswith("/api/history/"):
            if self._require("history.edit"):
                self._handle_history_update()
            return
        if self.path.startswith("/api/queue/"):
            self._handle_queue_update()
            return
        if self.path.startswith("/api/requests/"):
            self._handle_requests_update()
            return
        if proxy_spoolman_enabled() and self.path.startswith("/api/v1/"):
            self._proxy_spoolman_ui("PATCH", self.path, self._read_body())
            return
        if self.path.startswith("/api/spoolman"):
            self._proxy_spoolman("PATCH", self.path[len("/api/spoolman"):], self._read_body())
        else:
            self._json({"error": "Not found"}, 404)

    def do_DELETE(self):
        if not self._check_auth():
            return
        if self.path.startswith("/api/me/devices/"):
            # Remove one of the signed-in user's own push devices.
            dev = self.path.rsplit("/", 1)[-1]
            user = current_user(self)
            before = len(push._push_subs)
            push._push_subs[:] = [x for x in push._push_subs
                                  if not (x.get("owner", "") == user and me.device_id(x.get("endpoint", "")) == dev)]
            if len(push._push_subs) == before:
                self._json({"error": "No such device"}, 404)
                return
            push._save_subs()
            self._json({"ok": True})
            return
        if self.path.startswith("/api/forensics/captures/"):
            self._handle_forensics_capture_delete()
            return
        if self.path.startswith("/api/forensics/sessions/"):
            self._handle_forensics_delete()
            return
        if self.path.startswith("/api/spoolman-ledger/"):
            if self._require("filament.manage"):
                self._handle_ledger_action("discard")
            return
        if self.path.startswith("/api/plugins/install/"):
            token = urllib.parse.unquote(self.path.split("?")[0][len("/api/plugins/install/"):])
            if not token or "/" in token:
                self._json({"error": "Not found"}, 404)
            elif self._require("plugins.install"):
                self._handle_plugin_install_discard(token)
            return
        if self.path.startswith("/api/plugins/"):
            if not self._require("plugins.install"):
                return
            plugin_id = urllib.parse.unquote(self.path.split("?")[0][len("/api/plugins/"):])
            if not plugin_id or "/" in plugin_id:
                self._json({"error": "Not found"}, 404)
                return
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            remove_data = (query.get("data", ["0"])[0] or "").lower() in ("1", "true", "yes")
            self._handle_plugin_uninstall(plugin_id, remove_data)
            return
        if self.path.startswith("/api/service/"):
            if self._require("maintenance"):
                self._handle_service_delete()
            return
        if self.path.startswith("/api/planned/"):
            if self._require("print.start"):
                self._handle_planned("DELETE")
            return
        if self.path.startswith("/api/queue/"):
            self._handle_queue_delete()
            return
        if self.path.startswith("/api/requests/"):
            self._handle_requests_delete()
            return
        if self.path.startswith("/api/users/"):
            if self._require("users.manage"):
                self._handle_users_delete(urllib.parse.unquote(self.path[len("/api/users/"):]))
            return
        if self.path.startswith("/api/roles/"):
            if self._require("users.manage"):
                self._handle_roles_delete(urllib.parse.unquote(self.path[len("/api/roles/"):]))
            return
        if self.path.startswith("/api/api-tokens/"):
            if not self._require("apitokens.manage"):
                return
            ok = api_tokens.revoke(urllib.parse.unquote(self.path[len("/api/api-tokens/"):]))
            self._json({"ok": True} if ok else {"error": "No such key"}, 200 if ok else 404)
            return
        if proxy_spoolman_enabled() and self.path.startswith("/api/v1/"):
            self._proxy_spoolman_ui("DELETE", self.path)
            return
        if self.path.startswith("/api/spoolman"):
            self._proxy_spoolman("DELETE", self.path[len("/api/spoolman"):], None)
        else:
            self._json({"error": "Not found"}, 404)

    def do_POST(self):
        if self.path.startswith("/octoprint/"):       # a slicer, with its own API key (slicer_upload.py)
            self._handle_octoprint("POST")
            return
        if self.path.startswith(moonraker_host.PATHS):   # OrcaSlicer's Moonraker printer, by API key (#145)
            self._handle_moonraker("POST")
            return
        if self.path.startswith("/api/external/"):
            self._handle_external("POST")
            return
        # Auth-exempt
        if self.path == "/api/login":
            self._handle_login()
            return
        if self.path == "/api/logout":
            self._handle_logout()
            return
        if self.path == "/api/setup":
            self._handle_setup()
            return

        if not self._check_auth():
            return

        if self.path == "/api/change-password":
            self._handle_change_password()
        elif self.path == "/api/users":
            if self._require("users.manage"):
                self._handle_users_create()
        elif self.path == "/api/roles":
            if self._require("users.manage"):
                self._handle_roles_create()
        elif self.path == "/api/me/sign-out-others":
            user = current_user(self)
            if not user:
                self._json({"error": "Not signed in"}, 400)
                return
            n = auth.sign_out_other_sessions(user, auth._parse_sid(self.headers.get("Cookie", "")))
            self._json({"ok": True, "signed_out": n})
        elif self.path == "/api/push-subscribe":
            self._handle_push_subscribe()
        elif self.path == "/api/push-unsubscribe":
            self._handle_push_unsubscribe()
        elif self.path.split("?")[0] == "/api/forensics/start":
            self._handle_forensics_start()
        elif self.path.split("?")[0] == "/api/forensics/stop":
            self._handle_forensics_stop()
        elif self.path.split("?")[0] == "/api/forensics/captures/enabled":
            self._handle_forensics_captures_enabled()
        elif self.path == "/api/notification-settings":
            # The shared settings (thresholds, photos, shared channels' events).
            if self._require("settings.manage"):
                self._handle_notif_settings()
        elif self.path == "/api/my-notifications":
            self._handle_my_notifications_set()
        elif self.path.startswith("/api/my-channels/") and self.path.endswith("/test") \
                and self.path.split("/")[3] in notifiers.USER_CHANNELS:
            self._handle_my_channel_test(self.path.split("/")[3])
        elif self.path == "/api/push-test":
            self._handle_push_test()
        elif self.path in ("/api/service/tasks", "/api/service/log", "/api/service/hours"):
            if self._require("maintenance"):
                self._handle_service_post(self.path.rsplit("/", 1)[1])
        elif self.path == "/api/api-tokens":
            if self._require("apitokens.manage"):
                self._handle_create_api_token()
        elif self.path.split("?")[0].startswith("/api/api-tokens/") \
                and self.path.split("?")[0].endswith("/rotate"):
            if self._require("apitokens.manage"):
                self._handle_rotate_api_token()
        elif self.path.startswith("/api/spoolman-ledger/") and self.path.endswith("/retry"):
            if self._require("filament.manage"):
                self._handle_ledger_action("retry")
        elif self.path == "/api/import-filaments":
            if self._require("filament.manage"):
                self._handle_import_filaments()
        elif self.path == "/api/integrations/spoolman/test":
            if self._require("settings.manage"):
                self._handle_test_spoolman()
        elif self.path == "/api/integrations/spaghetti/test":
            if self._require("settings.manage"):
                self._handle_test_spaghetti()
        elif self.path == "/api/update-skip":
            self._handle_update_skip()
        elif self.path == "/api/dataset/label":
            self._handle_dataset_label()
        elif self.path.startswith("/api/integrations/") and self.path.endswith("/test") \
                and self.path.split("/")[3] in notifiers.CHANNELS:
            if self._require("settings.manage"):
                self._handle_test_notifier(self.path.split("/")[3])
        elif self.path == "/api/restore":
            if self._require("backup.manage"):
                self._handle_restore()
        elif self.path.split("?")[0] == "/api/plugins/install":
            if self._require("plugins.install"):
                self._handle_plugin_install_upload()
        elif self.path.split("?")[0].startswith("/api/plugins/install/"):
            token = urllib.parse.unquote(
                self.path.split("?")[0][len("/api/plugins/install/"):])
            if not token or "/" in token:
                self._json({"error": "Not found"}, 404)
            elif self._require("plugins.install"):
                self._handle_plugin_install_confirm(token)
        elif (self.path.split("?")[0].startswith("/api/plugins/")
              and "/actions/" in self.path.split("?")[0]):
            path = self.path.split("?")[0]
            rest = path[len("/api/plugins/"):]
            plugin_id, _, action_key = rest.partition("/actions/")
            if (not plugin_id or not action_key or "/" in plugin_id
                    or "/" in action_key):
                self._json({"error": "Not found"}, 404)
            else:
                self._handle_plugin_action(urllib.parse.unquote(plugin_id),
                                           urllib.parse.unquote(action_key))
        elif proxy_spoolman_enabled() and self.path.startswith("/api/v1/"):
            self._proxy_spoolman_ui("POST", self.path, self._read_body())
        elif self.path.startswith("/api/spoolman"):
            self._proxy_spoolman("POST", self.path[len("/api/spoolman"):], self._read_body())
        elif self.path.startswith("/api/upload/"):
            if self._require("print.start"):
                self._handle_upload()
        elif self.path.split("?")[0] == "/api/queue/upload":     # the file's name and requirements come in the query
            if self._require("print.queue"):
                self._handle_queue_upload()
        elif self.path == "/api/queue/from-printer":
            if self._require("print.queue"):
                self._handle_queue_from_printer()
        elif self.path.startswith("/api/queue/") and self.path.endswith("/again"):
            if self._require("print.queue"):
                self._handle_queue_again()
        elif self.path.startswith("/api/queue/") and self.path.endswith("/confirm"):
            if self._require("print.start"):
                self._handle_queue_confirm()
        elif self.path.startswith("/api/planned/"):
            if self._require("print.start"):
                self._handle_planned("POST")
        elif self.path == "/api/requests":
            self._handle_requests_create()
        elif self.path.startswith("/api/requests/") and self.path.split("?")[0].endswith("/files"):
            self._handle_requests_file_upload()
        else:
            self._json({"error": "Not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    # ── Complex POST handlers ─────────────────────────────────────────────────

    # ── Backup / restore ─────────────────────────────────────────────────────

    # ── Feature flags ─────────────────────────────────────────────────────────

    # ── Integrations config ──────────────────────────────────────────────────

    # ── Response helper ───────────────────────────────────────────────────────

    def _json(self, data, code: int = 200):
        log.debug("[HTTP] %s %s -> %s", self.command, self.path.split("?")[0], code)
        self._record_server_error(code)
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if getattr(self, "_cors", False):
            self.send_header("Access-Control-Allow-Origin", "*")   # token-only API: no cookies involved
        self.end_headers()
        self.wfile.write(body)


# ── WebSocket-on-the-same-port ("combo") ─────────────────────────────────────
#
# The browser WebSocket normally lives on its own port (WS_PORT/WSS_PORT).
# That's unreachable through single-port reverse proxies / tunnels (e.g. a
# Cloudflare Tunnel hostname mapped to just http://<ip>:8080), so the plain
# HTTP server here can also adopt WebSocket upgrade requests and hand the raw
# socket off to the asyncio WS server — same origin, same port, no extra
# tunnel/proxy config needed. HTTPS is not combo'd: TLS must be terminated
# before the request line is visible, so PWA installs over the self-signed
# cert on HTTPS_PORT keep using the separate WSS_PORT.

_ws_loop: asyncio.AbstractEventLoop | None = None
_ws_connection_factory: Callable[..., Any] | None = None


def set_ws_adopter(loop, connection_factory) -> None:
    """Register the asyncio loop + WS connection factory that combo mode
    hands adopted sockets to. Must be called before run_http()'s server
    starts accepting connections."""
    global _ws_loop, _ws_connection_factory
    _ws_loop = loop
    http_common.set_ws_loop(loop)
    _ws_connection_factory = connection_factory


def _looks_like_ws_upgrade(sock, timeout: float = 1.0) -> bool:
    """Peek (non-destructively) at the start of a freshly accepted connection
    to see if it's an HTTP WebSocket upgrade request, without consuming any
    bytes — so the request is still intact for whichever handler takes it."""
    deadline = time.time() + timeout
    sock.settimeout(0.2)
    data = b""
    try:
        while time.time() < deadline:
            try:
                data = sock.recv(4096, socket.MSG_PEEK)
            except TimeoutError:
                continue
            except OSError:
                break
            if not data or b"\r\n\r\n" in data or len(data) > 1024:
                break
    finally:
        sock.settimeout(None)
    head = data.split(b"\r\n\r\n", 1)[0].lower()
    return b"upgrade" in head and b"websocket" in head


def _adopt_ws_socket(sock, client_address) -> None:
    loop = _ws_loop
    factory = _ws_connection_factory
    if loop is None or factory is None:   # never adopted without a loop; be honest
        try:
            sock.close()
        except Exception:
            pass
        return

    async def _do():
        try:
            await loop.connect_accepted_socket(factory, sock)
        except Exception as e:
            log.warning(f"[WS] Combo adopt failed for {client_address}: {e}")
            try:
                sock.close()
            except Exception:
                pass
    asyncio.run_coroutine_threadsafe(_do(), loop)


class ComboHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that also accepts WebSocket upgrades on the same
    port (see module note above)."""

    # Set on the HTTPS server instance; read via getattr in _check_auth.
    _is_https: bool = False

    def process_request(self, request, client_address):
        if _ws_loop is None:
            super().process_request(request, client_address)
            return
        # _looks_like_ws_upgrade() blocks for up to ~1s on a slow/silent
        # client. process_request() runs on the server's single accept-loop
        # thread (socketserver dispatches to a new thread *inside*
        # ThreadingHTTPServer.process_request, not before it), so peeking
        # here directly would stall accepting any other connection while it
        # waits. Hand off to a thread immediately instead, same as
        # ThreadingMixIn normally does for the HTTP-only path.
        t = threading.Thread(target=self._route_request, args=(request, client_address), daemon=True)
        t.start()

    def _route_request(self, request, client_address):
        if _looks_like_ws_upgrade(request):
            _adopt_ws_socket(request, client_address)
            return
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)


def run_http(port: int) -> None:
    server = ComboHTTPServer(("0.0.0.0", port), SPHandler)
    log.info(f"[HTTP] Serving on http://0.0.0.0:{port}")
    server.serve_forever()


class HTTPSOnlyServer(ThreadingHTTPServer):
    """Plain ThreadingHTTPServer for the HTTPS port. It never adopts WebSocket
    upgrades (the browser WS ports are separate); SPHandler reads _is_https to
    mark cookies secure."""

    _is_https = True


def run_https(port: int) -> None:
    if not ensure_ssl_cert():
        return
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(CERT_FILE), str(KEY_FILE))
    server = HTTPSOnlyServer(("0.0.0.0", port), SPHandler)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    log.info(f"[HTTPS] Serving on https://0.0.0.0:{port}")
    server.serve_forever()
