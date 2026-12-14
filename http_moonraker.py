"""HTTP routes for Spooler as a Moonraker host (moonraker_host.py, #145)."""

import asyncio
import json
import logging
import urllib.parse

import api_tokens
import http_admin
import http_common
import job_queue
import moonraker_host
import printer_actions
import slicer_upload
import state
import uploads
from features import is_enabled
from http_common import HandlerBase

log = logging.getLogger(__name__)


class MoonrakerMixin(HandlerBase):

    def _moonraker_owner(self) -> dict | None:
        """The key Orca sent (X-Api-Key), or None after answering 401/403/429."""
        client = self.client_address[0]
        if api_tokens.is_blocked(client):
            self._json({"error": "Too many failed attempts, try again later"}, 429)
            return None
        owner = api_tokens.verify((self.headers.get("X-Api-Key") or "").strip())
        if owner is None:
            api_tokens.record_failure(client)
            self._json({"error": "Missing or invalid API key: make one for this printer "
                                 "under Settings -> API access"}, 401)
            return None
        if not api_tokens.allows(owner, "print.queue"):
            self._json({"error": "This key can't send prints: make one with the scope 'upload'"}, 403)
            return None
        return owner

    def _handle_moonraker(self, method: str) -> None:
        if not is_enabled("slicer_upload") or not is_enabled("job_queue"):
            self._json({"error": "feature_disabled", "feature": "slicer_upload"}, 403)
            return
        owner = self._moonraker_owner()
        if owner is None:
            return
        try:
            printer_id = moonraker_host.bound_printer(owner)
        except moonraker_host.KeyRefused as e:
            self._json({"error": str(e)}, e.status)
            return
        printer = state.printers.get(printer_id)
        if printer is None:
            self._json({"error": "The printer this key is for no longer exists"}, 404)
            return
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if method == "GET" and path == "/server/info":
            self._json(moonraker_host.server_info(printer.to_dict()))
        elif method == "GET" and path == "/server/database/item":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("namespace") == ["lane_data"]:
                self._json(moonraker_host.lane_data(printer.to_dict()))
            else:
                self._json({"error": "Namespace not found"}, 404)
        elif method == "POST" and path == "/server/files/upload":
            self._moonraker_upload(owner, printer)
        elif method == "POST" and path == "/printer/print/start":
            self._moonraker_start(owner, printer)
        elif path == "/printer/gcode/script":
            # raw G-code from a slicer is never needed for upload or filament sync
            self._json({"error": "Spooler does not run G-code sent from a slicer"}, 403)
        else:
            self._json({"error": "Not found"}, 404)

    def _moonraker_upload(self, owner: dict, printer) -> None:
        """POST /server/files/upload, the multipart Moonraker::upload sends
        (root, print, file). "Upload" goes to the Inbox for the key's printer,
        "Upload and print" straight into its queue: Spooler starts it once the
        plate is confirmed clear, and print_queued tells Orca not to start it."""
        body = part = None
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            try:
                # read the whole body first, even one we'll refuse (see _octoprint_upload)
                body = uploads.save_stream(self.rfile, length, "slicer-body")
            except uploads.UploadError as e:
                self.close_connection = True
                self._json({"error": str(e)}, 413 if "too large" in str(e) else 400)
                return
            boundary = slicer_upload.boundary_of(self.headers.get("Content-Type", ""))
            fields, found = slicer_upload.split_multipart(body, boundary, uploads.UPLOAD_DIR)
            if found is None:
                self._json({"error": "No file in the upload"}, 400)
                return
            filename, part = found
            project, name = slicer_upload.project_and_name(filename)
            name = uploads.sanitize_filename(name)
            to_queue = slicer_upload.is_true(fields.get("print"))
            if api_tokens.allows(owner, "print.start"):
                self._moonraker_send(owner, printer, part, name, to_queue, fields.get("root"))
                return
            job_queue.add_job(part, name, {
                "printer_type": "auto", "printer_id": printer.id, "project": project,
                "inbox": not to_queue, "owner": f"{owner['name']} (slicer)",
            })
            part = None                     # add_job moved it into the queue folder
            log.info(f"[Queue] {name} sent from a slicer as Moonraker ({owner['name']}, {printer.id})"
                     f"{' into the queue' if to_queue else ' into the inbox'}")
            self._json({"item": {"path": name, "root": fields.get("root") or "gcodes"},
                        "print_started": False, "print_queued": to_queue, "action": "create_file"}, 201)
        except (slicer_upload.MultipartError, uploads.UploadError, job_queue.QueueError, ValueError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.warning(f"[Queue] Moonraker upload from a slicer failed: {type(e).__name__}: {e}")
            self._json({"error": f"Could not add to the queue: {e}"}, 500)
        finally:
            for leftover in (body, part):
                if leftover is not None:
                    leftover.unlink(missing_ok=True)

    def _moonraker_send(self, owner: dict, printer, local_path, name: str, start: bool, root) -> None:
        """A print.start key: the file goes straight to the printer through the
        same path and checks as the printer card's upload, and starts when
        Orca asked for "Upload and print". The caller deletes local_path."""
        refused = uploads.refusal(printer, start)
        if refused:
            self._json({"error": refused[1]}, refused[0])
            return
        with http_admin._uploads_lock:
            if printer.id in http_admin._uploads_active:
                self._json({"error": "An upload to this printer is already in progress"}, 409)
                return
            http_admin._uploads_active.add(printer.id)
        try:
            loop = http_common.ws_loop()
            if loop is None:
                self._json({"error": "Server not ready"}, 503)
                return
            uploads.on_file_uploaded(printer.id, local_path, name)
            if start:
                printer._pending_owner = f"{owner['name']} (slicer)"   # attribute the print in history
                printer._pending_job_id = None                          # sent directly, not a queue job
            fut = asyncio.run_coroutine_threadsafe(printer.upload_file(local_path, name, start), loop)
            if not fut.result(timeout=uploads.forward_timeout(local_path.stat().st_size) + 30):
                if start:
                    printer._pending_owner = None
                self._json({"error": "Upload succeeded but starting the print failed"}, 502)
                return
            log.info(f"[Upload] {name} sent from a slicer as Moonraker ({owner['name']}) to {printer.id}"
                     f"{' and started' if start else ''}")
            self._json({"item": {"path": name, "root": root or "gcodes"},
                        "print_started": start, "print_queued": False, "action": "create_file"}, 201)
        finally:
            with http_admin._uploads_lock:
                http_admin._uploads_active.discard(printer.id)

    def _moonraker_start(self, owner: dict, printer) -> None:
        """POST /printer/print/start {"filename"}: start a file already on the
        printer. Only a print.start key; a queued file starts from Spooler once
        the plate is clear, so Orca is told print_queued and does not ask."""
        if not api_tokens.allows(owner, "print.start"):
            self._json({"error": "This key queues prints and can't start them"}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._json({"error": "Send JSON: {\"filename\": \"<file on the printer>\"}"}, 400)
            return
        if not isinstance(body, dict):
            self._json({"error": "Send JSON: {\"filename\": \"<file on the printer>\"}"}, 400)
            return
        refused = uploads.refusal(printer, True)
        if refused:
            self._json({"error": refused[1]}, refused[0])
            return
        loop = http_common.ws_loop()
        if loop is None:
            self._json({"error": "Server not ready"}, 503)
            return

        async def start():
            # the same start as the printer page, attributed to the key in the history
            printer_actions.ACTOR.set(f"{owner['name']} (slicer)")
            return await printer_actions.start_print(printer, str(body.get("filename") or ""))
        try:
            error = asyncio.run_coroutine_threadsafe(start(), loop).result(timeout=30)
        except TimeoutError:
            self._json({"error": "The printer did not answer in time"}, 504)
            return
        if error is None:
            self._json({"result": "ok"})
        elif error in (printer_actions.ERR_NO_FILENAME, printer_actions.ERR_BAD_FILENAME):
            self._json({"error": error}, 400)
        else:
            self._json({"error": error}, 502)
