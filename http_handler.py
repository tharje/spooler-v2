"""
Compatibility stdlib request handler for routes not yet moved to transport.py.
"""

import json
import logging
import socket
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from http.server import SimpleHTTPRequestHandler
from pathlib import Path

import os
import diagnostics
import state
import visibility
from auth import (
    AUTH_ENABLED, SECURE_COOKIES, _auth_ok, current_user, has_permission,
)
import users
from backup import list_auto_backups
from features import describe_all as describe_all_features, is_enabled
from persistence import DATA_DIR, load_history
from spoolman import get_spoolman_db, get_spoolman_url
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
import update_check
from notify import notifiers

log = logging.getLogger(__name__)

CERT_FILE = DATA_DIR / "cert.pem"
KEY_FILE  = DATA_DIR / "key.pem"

MAX_BODY = 100 * 1024 * 1024  # 100 MB
EXTERNAL_MAX_BODY = 16 * 1024  # the external API only ever takes a few bytes of JSON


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


class SPHandler(ExternalRoutesMixin, ProxyMixin, AdminMixin, ForensicsMixin, RequestsMixin, MoonrakerMixin, SimpleHTTPRequestHandler):
    """Serve the frontend (web/build) and handle /api/ calls."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(http_common.WEB_BUILD_DIR), **kwargs)

    def log_message(self, fmt, *args):
        pass  # silence access log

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
        return auth.session_cookie(token, clear=clear, secure=is_secure)

    def _read_body(self) -> bytes | None:
        raw = int(self.headers.get("Content-Length", 0))
        if raw > MAX_BODY:
            self._json({"error": "Request body too large"}, 413)
            return None
        return self.rfile.read(raw) if raw else None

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
        if self.path == "/api/notification-settings":
            if not self._check_auth():
                return
            self._handle_notification_settings_get()
            return

        if not self._check_auth():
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
        elif self.path == "/api/security-status":
            import auth
            self._json({"auth_enabled": bool(auth.AUTH_ENABLED)})
        elif self.path == "/api/spoolman-ledger":
            self._handle_ledger_list()
        elif self.path == "/api/service":
            self._handle_service_get()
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
            # Spoolman's own client-side routes, when its UI is proxied.
            proxy_spoolman_enabled()
            and "text/html" in self.headers.get("Accept", "")
            and self.path not in ("/", "")
            and not Path(self.path.split("?")[0]).suffix
        ):
            self._proxy_spoolman_ui("GET", "/")
        elif (
            # Spoolman's static assets (favicon, logos) when its UI is proxied.
            proxy_spoolman_enabled()
            and Path(self.path.lstrip("/").split("?")[0] or "index.html").suffix
        ):
            self._proxy_spoolman_ui("GET", self.path.split("?")[0])
        else:
            self._json({"error": "Not found"}, 404)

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
        if not self._check_auth():
            return

        if self.path == "/api/users":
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
