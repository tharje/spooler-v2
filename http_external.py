"""
Stats, history, Spoolman-ledger, API-token and external-API routes.

Mixin for http_handler.SPHandler; split out of http_handler.py unchanged.
"""

import http_common
import logging
from http_common import HandlerBase
import api_tokens
import asyncio
import export
import job_queue
import prints
import slicer_upload
import uploads
import json
import ledger
import re
import state
import stats
import users
import time
import urllib.error
import visibility
import urllib.parse
import urllib.request
from auth import current_user, has_permission
from features import is_enabled, requires_feature
from persistence import (
    get_history_entry, load_history, query_history, query_history_page, snapshot_path,
)
from spoolman import get_spool_index

log = logging.getLogger(__name__)


EXTERNAL_MAX_BODY = 16 * 1024  # the external API only ever takes a few bytes of JSON


class ExternalRoutesMixin(HandlerBase):
    def _stats_params(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        one = lambda k: (q.get(k) or [""])[0].strip() or None
        return one("from"), one("to"), one("printer")

    def _ledger_changed(self) -> None:
        ledger.kick()
        loop = http_common.ws_loop()
        if loop is not None:
            asyncio.run_coroutine_threadsafe(
                state.broadcast_to_browsers({"type": "ledger_update", **ledger.summary()}), loop)

    @requires_feature("spoolman")
    def _handle_ledger_list(self):
        """Deductions not (yet) taken by Spoolman, plus recent ones that were
        discarded, so it is visible when filament use wasn't counted. With
        them, what Spoolman has of a print still listed (its parts, #142, so
        the total is whole) and a sent part a corrected link asks to check."""
        names = {p.id: p.name for p in state.printers.values()}
        files = {e.get("id"): e.get("filename") for e in load_history()}
        cutoff = time.time() - 30 * 86400
        entries = ledger.all_entries()
        open_prints = {e.get("history_id") for e in entries if e["status"] in ledger.UNSENT}
        items = []
        for e in entries:
            keep = (e["status"] in ledger.UNSENT
                    or (e["status"] == "discarded" and e.get("created_at", 0) >= cutoff)
                    or (e["status"] == "sent" and (e.get("check") or e.get("history_id") in open_prints)))
            if not keep:
                continue
            items.append({**e, "printer_name": names.get(e.get("printer_id")) or e.get("location"),
                          "filename": files.get(e.get("history_id"))})
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        self._json({"summary": ledger.summary(), "items": items})

    @requires_feature("spoolman")
    def _handle_ledger_action(self, action: str):
        self._read_body()
        rest = urllib.parse.unquote(self.path[len("/api/spoolman-ledger/"):].split("?")[0])
        eid = rest[:-len("/retry")] if action == "retry" else rest
        ok = ledger.retry_now(eid) if action == "retry" else (ledger.discard(eid, "Discarded by the user") or ledger.dismiss(eid))
        if not ok:
            self._json({"error": "No such deduction waiting to be sent"}, 404)
            return
        self._ledger_changed()
        self._json({"ok": True})

    def _handle_rotate_api_token(self):
        self._read_body()
        path = self.path.split("?")[0]
        token_id = urllib.parse.unquote(
            path[len("/api/api-tokens/"):-len("/rotate")])
        if not token_id or "/" in token_id:
            self._json({"error": "No such key"}, 404)
            return
        record = api_tokens.get_token(token_id)
        if record is None:
            self._json({"error": "No such key"}, 404)
            return
        if not all(has_permission(self, p) for p in api_tokens.scopes_of(record)):
            self._json({"error": "You can't make a key that does more than you may do"}, 403)
            return
        allowed = self._token_printer_scope()
        old_printers = record.get("printers")
        if allowed != users.ALL_PRINTERS and (
                old_printers in (None, users.ALL_PRINTERS)
                or not isinstance(old_printers, (list, tuple))
                or any(str(p) not in allowed for p in old_printers)):
            self._json({"error": "You can't make a key that does more than you may do"}, 403)
            return
        try:
            result = api_tokens.rotate(token_id, owner=current_user(self) or None)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        if result is None:
            self._json({"error": "No such key"}, 404)
            return
        key, new, old = result
        self._json({"key": key, "token": new, "previous": old})

    def _handle_create_api_token(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            scope = str(body.get("scope", "read"))
            # a key never does more than its creator may (a slicer key queues or starts prints)
            if not all(has_permission(self, p) for p in api_tokens.ALIASES.get(scope, ())):
                self._json({"error": "You can't make a key that does more than you may do"}, 403)
                return
            printers = self._token_printer_scope()
            printer = body.get("printer")
            if printer is not None:
                # a key for one printer (a slicer's Moonraker key, #145): only one the creator sees
                printer = str(printer)
                if printer not in state.printers or (printers != users.ALL_PRINTERS and printer not in printers):
                    raise ValueError("No such printer.")
                printers = [printer]
            if scope == "print.start":
                # sends straight to the printer: one printer, and one that can take files
                if printer is None:
                    raise ValueError("A key that sends to a printer needs a printer.")
                if "upload" not in (state.printers[printer].to_dict().get("capabilities") or []):
                    raise ValueError("This printer can't receive files from Spooler.")
            key, record = api_tokens.create(str(body.get("name", "")), scope, printers=printers,
                                            owner=current_user(self) or None)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        self._json({"key": key, "token": record})      # the only time the key is ever shown

    def _apply_reference(self, entry_id: str, body) -> tuple:
        """Shared by the browser and the external API: set one print's
        reference number. Returns (status, payload)."""
        entry = get_history_entry(entry_id) if entry_id else None
        if entry is None:
            return 404, {"error": "No such print"}
        if not isinstance(body, dict) or set(body) - {"reference"}:
            return 400, {"error": "Only 'reference' can be changed"}
        try:
            record = prints.edit(entry_id, {"reference": body.get("reference")})
        except prints.PrintEditError as e:
            return (404 if e.not_found else 400), {"error": str(e)}
        fields = {"reference": record.get("reference") or ""}
        http_common.broadcast_history_update(entry_id, entry.get("printer_id"), fields)
        return 200, {"ok": True, **fields}

    def _handle_history_update(self):
        """Edit the user-owned fields of one print. Only `reference` for now.

        The caller's permission is checked at the route (`history.edit`, #185);
        the statistics feature is not needed to label a print."""
        entry_id = urllib.parse.unquote(self.path[len("/api/history/"):].split("?")[0])
        entry = get_history_entry(entry_id)
        if entry is None or (entry.get("printer_id") and not self._can_see_printer(entry["printer_id"])):
            self._json({"error": "No such print"}, 404)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        code, payload = self._apply_reference(entry_id, body)
        self._json(payload, code)

    def _external_entry(self, entry: dict, query: dict) -> dict:
        """One print for the external API, with spool names looked up in
        Spoolman (when it's reachable) and the stored entry attached on request."""
        index = get_spool_index() if entry.get("spools") and is_enabled("spoolman") else None
        include = (query.get("include") or [""])[0].split(",")
        return stats.public_entry(entry, spool_index=index, include_raw="raw" in include)

    def _external_scope(self, owner: dict) -> visibility.PrinterScope:
        """The printers a key may see: unrestricted for a key made before keys
        recorded a printer set, or for a user who sees every printer."""
        stored = owner.get("printers")
        if stored is not None and stored != visibility.ALL_PRINTERS and not isinstance(stored, (list, tuple)):
            log.warning("API key %s has a malformed printer set; it sees no printer",
                        owner.get("id", "?"))
        return visibility.PrinterScope.from_stored(stored)

    def _external_filters(self, owner: dict, **filters) -> dict | None:
        """Add the key's printer visibility; None when it names a printer the
        key cannot see (which returns nothing even when named explicitly). Bad
        bounds are rejected before that shortcut."""
        stats.parse_bound(filters.get("from_ts"), "from")
        stats.parse_bound(filters.get("to_ts"), "to", end_of_day=True)
        if filters.get("ended_after") not in (None, ""):
            stats.parse_bound(filters["ended_after"], "ended_after")
        scope = self._external_scope(owner)
        if not scope.unrestricted:
            printer = filters.get("printer_id")
            if printer and not scope.allows_printer(printer):
                return None
            filters["printer_ids"] = scope.id_set()
        return filters

    def _external_query(self, owner: dict, **filters) -> list:
        """query_history limited to the printers a key may see."""
        scoped = self._external_filters(owner, **filters)
        return [] if scoped is None else query_history(**scoped)

    def _visible_stats_rows(self, lo, hi, printer) -> list:
        """The rows behind the browser's stats/CSV routes, filtered in SQL by
        period and this session's printer visibility."""
        filters: dict = {"from_ts": lo, "to_ts": hi}
        visible = self._visible_history_printer_ids()
        if printer:
            if visible is not None and printer not in visible:
                return []
            filters["printer_id"] = printer
        elif visible is not None:
            filters["printer_ids"] = visible
        return query_history(**filters)

    def _external_can_see_entry(self, owner: dict, entry: dict) -> bool:
        return self._external_scope(owner).allows(entry.get("printer_id"))

    def _octoprint_auth(self) -> dict | None:
        """The upload key a slicer sent (X-Api-Key, or Authorization: Bearer),
        or None after answering 401/403/429."""
        client = self.client_address[0]
        if api_tokens.is_blocked(client):
            self._json({"error": "Too many failed attempts, try again later"}, 429)
            return None
        header = self.headers.get("Authorization", "")
        key = (self.headers.get("X-Api-Key") or "").strip() or (header[7:].strip() if header[:7].lower() == "bearer " else "")
        owner = api_tokens.verify(key)
        if owner is None:
            api_tokens.record_failure(client)
            self._json({"error": "Missing or invalid API key: make one with the scope 'upload' under Settings -> API access"}, 401)
            return None
        if not api_tokens.has_scope(owner, "print.queue"):
            self._json({"error": "This key can't upload: make one with the scope 'upload'"}, 403)
            return None
        return owner

    def _handle_octoprint(self, method: str) -> None:
        """The two OctoPrint calls a slicer makes (slicer_upload.py)."""
        path = urllib.parse.urlparse(self.path).path.rstrip("/")[len(slicer_upload.PREFIX):]
        if not is_enabled("slicer_upload") or not is_enabled("job_queue"):
            self._json({"error": "feature_disabled", "feature": "slicer_upload"}, 403)
            return
        owner = self._octoprint_auth()
        if owner is None:
            return
        if method == "GET" and path in ("/api/version", "/api/server"):
            self._json(slicer_upload.VERSION)
        elif method == "POST" and path == "/api/files/local":
            self._octoprint_upload(owner)
        else:
            self._json({"error": "Not found"}, 404)

    def _octoprint_upload(self, owner: dict) -> None:
        part = None
        try:
            fields, filename, part = slicer_upload.read_upload(self)
            project, name = slicer_upload.project_and_name(filename, fields.get("path", ""))
            name = uploads.sanitize_filename(name)
            to_queue = slicer_upload.is_true(fields.get("print"))
            print_owner, via = api_tokens.attribution(owner)
            job = job_queue.add_job(part, name, {
                "printer_type": "auto", "project": project, "inbox": not to_queue,
                "owner": print_owner, "via": via,
            })
            part = None                     # add_job moved it into the queue folder
            log.info(f"[Queue] {name} sent from a slicer ({owner['name']})"
                  f"{' into the queue' if to_queue else ' into the inbox'}")
            self._json({"done": True, "files": {"local": {"name": name, "origin": "local",
                                                          "refs": {"resource": f"/api/queue/{job['id']}"}}}}, 201)
        except (slicer_upload.MultipartError, uploads.UploadError, job_queue.QueueError, ValueError) as e:
            self._json({"error": str(e)}, slicer_upload.refused_status(e))
        except Exception as e:
            log.warning(f"[Queue] upload from a slicer failed: {type(e).__name__}: {e}")
            self._json({"error": f"Could not add to the queue: {e}"}, 500)
        finally:
            if part is not None:
                part.unlink(missing_ok=True)

    def _external_body(self) -> dict | None:
        """The JSON object sent to the external API, or None after an error was sent."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            self._json({"error": "Bad Content-Length"}, 400)
            return None
        if length > EXTERNAL_MAX_BODY:
            self._json({"error": "Request body too large"}, 413)
            return None
        try:
            body = json.loads(self.rfile.read(length) if length else b"{}")
        except Exception:
            body = None
        if not isinstance(body, dict):
            self._json({"error": "Bad request"}, 400)
            return None
        return body

    def _handle_external(self, method: str) -> None:
        self._cors = True
        base = "/api/external/v1"
        wanted = urllib.parse.unquote(urllib.parse.urlparse(self.path).path).rstrip("/")
        # Print requests from outside go with the print_requests feature, not API access
        # (as a slicer's upload goes with slicer_upload): a "requests" key is all they need.
        asking = wanted == f"{base}/requests" or wanted.startswith(f"{base}/requests/")
        if not asking and not is_enabled("external_api"):
            self._json({"error": "feature_disabled", "feature": "external_api"}, 403)
            return
        client = self.client_address[0]
        if api_tokens.is_blocked(client):
            self._json({"error": "Too many failed attempts, try again later"}, 429)
            return
        header = self.headers.get("Authorization", "")
        key = header[7:].strip() if header[:7].lower() == "bearer " else ""
        owner = api_tokens.verify(key)
        if owner is None:
            api_tokens.record_failure(client)
            body = json.dumps({"error": "Missing or invalid API key (send 'Authorization: Bearer <key>')"}).encode()
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Bearer realm="spooler"')
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
            return

        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path).rstrip("/")
        # Print requests (http_requests.py): a "requests" key is made to sit in a
        # public page or a web shop, so it reaches nothing else.
        if path == f"{base}/requests" or path.startswith(f"{base}/requests/"):
            self._external_requests(method, owner, path[len(f"{base}/requests"):], self._external_body)
            return
        q = urllib.parse.parse_qs(parsed.query)
        one = lambda k: (q.get(k) or [""])[0].strip() or None
        m = re.fullmatch(re.escape(base) + r"/history/([0-9a-f]{32})(/picture)?", path)

        # A key made for one job stays in it, whatever method or path: asking
        # for prints and uploading are the two scopes that reach the API
        # without `view` or `history.edit`.
        if not (api_tokens.has_scope(owner, "view") or api_tokens.has_scope(owner, "history.edit")):
            if api_tokens.has_scope(owner, "print.request"):
                self._json({"error": "This key can only ask for prints"}, 403)
            elif api_tokens.has_scope(owner, "print.queue"):
                self._json({"error": "This key can only send files to the queue"}, 403)
            else:
                self._json({"error": "This key can't read: make one with the scope 'read'"}, 403)
            return
        if method not in ("GET", "PATCH"):              # POST is only for asking for prints, above
            self._json({"error": "Not found"}, 404)
            return
        if method == "PATCH":                           # a change needs `history.edit`, not `view`
            if not m or m.group(2):
                self._json({"error": "Not found"}, 404)
                return
            if not api_tokens.has_scope(owner, "history.edit"):
                self._json({"error": "This key is read-only"}, 403)
                return
            changes = self._external_body()
            if changes is None:
                return
            entry = get_history_entry(m.group(1))
            if entry is None or not self._external_can_see_entry(owner, entry):
                self._json({"error": "No such print"}, 404)
                return
            code, payload = self._apply_reference(m.group(1), changes)
            self._json(payload, code)
            return
        if not api_tokens.has_scope(owner, "view"):
            self._json({"error": "This key can't read: make one with the scope 'read'"}, 403)
            return

        if path == base:
            self._json({"name": "Spooler external API", "version": 1, "scope": owner["scope"],
                        "scopes": owner["scopes"],
                        "endpoints": ["GET /history", "GET /history/{id}", "GET /history/{id}/picture",
                                      "PATCH /history/{id}", "GET /stats", "GET /printers",
                                      "POST /requests", "POST /requests/{token}/files", "GET /requests/{token}"]})
        elif path == f"{base}/history":
            try:
                limit = min(500, max(1, int(one("limit") or 50)))
                offset = max(0, int(one("offset") or 0))
            except ValueError:
                self._json({"error": "limit and offset must be numbers"}, 400)
                return
            result = one("result")
            if result not in (None, "complete", "cancelled", "error"):
                self._json({"error": "result must be complete, cancelled or error"}, 400)
                return
            order = one("order")
            if order not in (None, "asc", "desc"):
                self._json({"error": "order must be asc or desc"}, 400)
                return
            try:
                filters = self._external_filters(
                    owner, from_ts=one("from"), to_ts=one("to"), printer_id=one("printer"),
                    text=one("q"), reference=one("reference"), result=result,
                    ended_after=one("ended_after"), newest_first=(order != "asc"))
                if filters is None:
                    page: list = []
                    total = 0
                else:
                    page, total = query_history_page(
                        limit=limit, offset=offset, **filters)
            except ValueError as e:
                self._json({"error": str(e)}, 400)
                return
            self._json({"total": total, "limit": limit, "offset": offset,
                        "items": [self._external_entry(e, q) for e in page]})
        elif path == f"{base}/printers":
            items = []
            scope = self._external_scope(owner)
            for p in state.printers.values():
                if not scope.allows_printer(p.id):
                    continue
                d = p.to_dict()
                items.append({
                    "id": p.id, "name": p.name, "type": p.printer_type,
                    "connected": p.connected, "state": d.get("state"),
                    "offline_reason": d.get("offline_reason"),
                    "offline_since": d.get("offline_since"),
                    "gcode_pauses": d.get("gcode_pauses") or [],
                    "gcode_layers": d.get("gcode_layers"),
                    "trays": [{
                        "tray_id": t.get("tray_id"),
                        "spool_id": t.get("spool_id"),
                        "name": t.get("name"),
                        "material": t.get("material"),
                        "vendor": t.get("vendor"),
                        "color_hex": t.get("color_hex"),
                        "remaining_g": t.get("remaining_g"),
                        "total_g": t.get("total_g"),
                        "remaining_pct": t.get("remaining_pct"),
                        "archived": t.get("archived"),
                        "stale": t.get("stale"),
                        "status": t.get("link_status", "unlinked"),
                    } for t in (d.get("tray_spools") or [])],
                })
            self._json({"items": items})
        elif path == f"{base}/stats":
            try:
                rows = self._external_query(
                    owner, from_ts=one("from"), to_ts=one("to"), printer_id=one("printer"))
            except ValueError as e:
                self._json({"error": str(e)}, 400)
                return
            self._json(stats.compute_stats(rows, one("from"), one("to"), one("printer")))
        elif m:
            entry = get_history_entry(m.group(1))
            if entry is None or not self._external_can_see_entry(owner, entry):
                self._json({"error": "No such print"}, 404)
            elif not m.group(2):
                self._json(self._external_entry(entry, q))
            else:
                picture = snapshot_path(m.group(1)) if entry.get("snapshot") else None
                try:
                    data = picture.read_bytes() if picture else None
                except OSError:
                    data = None
                if data is None:
                    self._json({"error": "No picture for that print"}, 404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "private, max-age=86400")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data)
        else:
            self._json({"error": "Not found"}, 404)

    @requires_feature("statistics")
    def _handle_stats(self):
        lo, hi, printer = self._stats_params()
        try:
            data = stats.compute_stats(
                self._visible_stats_rows(lo, hi, printer), lo, hi, printer)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        self._json(data)

    @requires_feature("statistics")
    def _handle_history_csv(self):
        lo, hi, printer = self._stats_params()
        try:
            data = stats.history_csv(
                self._visible_stats_rows(lo, hi, printer), lo, hi, printer)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="spooler-history.csv"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_history_export(self):
        """The history as the 2.x history.json (the documented downgrade path),
        limited to the printers this session may see."""
        history = load_history(printer_ids=self._visible_history_printer_ids())
        data = export.history_json(history).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="history.json"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    @requires_feature("print_snapshot")
    def _handle_snapshot(self):
        entry_id = urllib.parse.unquote(self.path[len("/api/snapshot/"):].split("?")[0])
        entry = get_history_entry(entry_id)
        visible = entry is not None and not (
            entry.get("printer_id") and not self._can_see_printer(entry["printer_id"]))
        path = snapshot_path(entry_id) if visible else None
        try:
            data = path.read_bytes() if path else None
        except OSError:
            data = None
        if data is None:
            self._json({"error": "No picture for that print"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        self.wfile.write(data)
