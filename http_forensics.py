"""HTTP routes for forensics evidence capture.

GET    /api/forensics                         status, active and saved sessions
GET    /api/forensics/recent?limit=&printer=  the always-on recent timeline (redacted)
GET    /api/forensics/export?id=&raw=0|1      zip bundle (no id = recent timeline)
POST   /api/forensics/start                   {note, printer_id?, raw, pre_roll}
POST   /api/forensics/stop                    {id}
DELETE /api/forensics/sessions/<id>           delete a saved/active session

All routes need the maintenance permission. Raw frames are local-only and only
included in an explicit raw=1 download; a session's printer must be visible.
"""

import asyncio
import json
import urllib.parse

import forensics
import http_common
import state
from auth import has_permission
from http_common import HandlerBase


def _broadcast_forensics_changed() -> None:
    """Tell browsers to refetch capture status (a pill appears on the printer card)."""
    loop = http_common.ws_loop()
    if loop is None or loop.is_closed():
        return
    try:
        asyncio.run_coroutine_threadsafe(
            state.broadcast_to_browsers({"type": "forensics_update"}), loop)
    except Exception:
        pass


class ForensicsMixin(HandlerBase):
    def _forensics_query(self) -> dict:
        parsed = urllib.parse.urlparse(self.path)
        return urllib.parse.parse_qs(parsed.query)

    def _forensics_body(self) -> dict:
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            raise ValueError("Bad request")
        if not isinstance(body, dict):
            raise ValueError("Bad request")
        return body

    def _forensics_visible(self) -> set[str]:
        return set(self._visible_printer_ids())

    def _forensics_allowed(self) -> bool:
        if has_permission(self, "maintenance"):
            return True
        self._json({"error": "forbidden", "need": "maintenance"}, 403)
        return False

    def _forensics_sessions_for_me(self) -> tuple[list[dict], list[dict]]:
        """Saved and active sessions whose target printer this caller may see."""
        visible = self._forensics_visible()
        def shown(session: dict) -> bool:
            target = session.get("printer_id")
            return target is None or target in visible
        return ([s for s in forensics.list_sessions() if shown(s)],
                [s for s in forensics.active_sessions() if shown(s)])

    def _handle_forensics_status(self) -> None:
        if not self._forensics_allowed():
            return
        sessions, active = self._forensics_sessions_for_me()
        self._json({
            "recent_count": len(forensics.recent()),
            "recent_limit": forensics.RECENT_LIMIT,
            "session_limit": forensics.SESSION_LIMIT,
            "sessions": sessions,
            "active": active,
            "captures_enabled": forensics.captures_enabled(),
            "probes": forensics.capture_probes(),
            "captures": forensics.list_captures(self._forensics_visible()),
            "capture_limits": {
                "per_capture_bytes": forensics.CAPTURE_MAX_BYTES,
                "total_bytes": forensics.CAPTURE_TOTAL_BYTES,
                "keep_days": forensics.CAPTURE_KEEP_DAYS,
                "max_probes": forensics.CAPTURE_MAX_ACTIVE_PROBES,
            },
        })

    def _handle_forensics_recent(self) -> None:
        if not self._forensics_allowed():
            return
        q = self._forensics_query()
        try:
            limit = int((q.get("limit") or ["100"])[0])
        except ValueError:
            self._json({"error": "limit must be a number"}, 400)
            return
        limit = max(1, min(500, limit))
        printer = (q.get("printer") or [""])[0].strip() or None
        visible = self._forensics_visible()
        if printer and printer not in visible:
            self._json({"error": "Printer not found"}, 404)
            return
        items = forensics.recent(limit=limit, printer_id=printer)
        items = [r for r in items if r.get("printer_id") in (None, *visible)]
        self._json({"records": items, "limit": limit})

    def _handle_forensics_start(self) -> None:
        if not self._forensics_allowed():
            return
        try:
            body = self._forensics_body()
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        printer_id = body.get("printer_id")
        if printer_id not in (None, ""):
            printer_id = str(printer_id)
            if printer_id not in self._forensics_visible():
                self._json({"error": "Printer not found"}, 404)
                return
        else:
            printer_id = None
        try:
            session = forensics.start_session(
                note=str(body.get("note") or ""),
                printer_id=printer_id,
                raw=bool(body.get("raw", False)),
                pre_roll=bool(body.get("pre_roll", True)),
            )
        except Exception as e:
            self._json({"error": str(e)}, 400)
            return
        _broadcast_forensics_changed()
        self._json({"ok": True, "session": session})

    def _handle_forensics_stop(self) -> None:
        if not self._forensics_allowed():
            return
        try:
            body = self._forensics_body()
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        sid = str(body.get("id") or "")
        if not sid:
            self._json({"error": "id is required"}, 400)
            return
        sessions, active = self._forensics_sessions_for_me()
        if not any(s["id"] == sid for s in sessions + active):
            self._json({"error": f"no active session {sid!r}"}, 404)
            return
        try:
            meta = forensics.stop_session(sid)
        except forensics.ForensicsError as e:
            self._json({"error": str(e)}, 404)
            return
        _broadcast_forensics_changed()
        self._json({"ok": True, "session": meta})

    def _handle_forensics_export(self) -> None:
        if not self._forensics_allowed():
            return
        q = self._forensics_query()
        sid = (q.get("id") or [""])[0].strip() or None
        include_raw = (q.get("raw") or ["0"])[0] in ("1", "true", "yes")
        try:
            data = forensics.export_bundle(sid, include_raw=include_raw,
                                           printer_ids=self._forensics_visible())
        except forensics.ForensicsError as e:
            self._json({"error": str(e)}, 404)
            return
        name = f"spooler-forensics-{sid or 'recent'}.zip"
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_forensics_captures_enabled(self) -> None:
        if not self._forensics_allowed():
            return
        try:
            body = self._forensics_body()
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        if not isinstance(body.get("enabled"), bool):
            self._json({"error": "enabled must be true or false"}, 400)
            return
        try:
            enabled = forensics.set_captures_enabled(body["enabled"])
        except forensics.ForensicsError as e:
            self._json({"error": str(e)}, 400)
            return
        _broadcast_forensics_changed()
        self._json({"ok": True, "enabled": enabled})

    def _handle_forensics_capture_get(self) -> None:
        if not self._forensics_allowed():
            return
        path = urllib.parse.urlparse(self.path).path
        rest = urllib.parse.unquote(path[len("/api/forensics/captures/"):])
        download = rest.endswith("/download")
        cid = rest[:-len("/download")] if download else rest
        if not cid or "/" in cid:
            self._json({"error": "No such capture"}, 404)
            return
        visible = self._forensics_visible()
        if download:
            try:
                data = forensics.export_capture_bundle(cid, printer_ids=visible)
            except forensics.ForensicsError:
                self._json({"error": "No such capture"}, 404)
                return
            name = f"spooler-diagnostic-capture-{cid}.zip"
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        try:
            rec = forensics.read_capture(cid, printer_ids=visible)
        except forensics.ForensicsError:
            self._json({"error": "No such capture"}, 404)
            return
        self._json({"capture": rec})

    def _handle_forensics_capture_delete(self) -> None:
        if not self._forensics_allowed():
            return
        cid = urllib.parse.unquote(self.path.split("?")[0][len("/api/forensics/captures/"):])
        if not cid or "/" in cid:
            self._json({"error": "Not found"}, 404)
            return
        if not forensics.delete_capture(cid, printer_ids=self._forensics_visible()):
            self._json({"error": "No such capture"}, 404)
            return
        _broadcast_forensics_changed()
        self._json({"ok": True})

    def _handle_forensics_delete(self) -> None:
        if not self._forensics_allowed():
            return
        sid = urllib.parse.unquote(self.path.split("?")[0][len("/api/forensics/sessions/"):])
        if not sid or "/" in sid:
            self._json({"error": "Not found"}, 404)
            return
        sessions, active = self._forensics_sessions_for_me()
        if not any(s["id"] == sid for s in sessions + active):
            self._json({"error": "No such session"}, 404)
            return
        if not forensics.delete_session(sid):
            self._json({"error": "No such session"}, 404)
            return
        _broadcast_forensics_changed()
        self._json({"ok": True})
