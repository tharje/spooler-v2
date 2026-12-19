"""HTTP routes for Spooler as a Moonraker host (moonraker_host.py, #145)."""

import asyncio
import json
import logging
import urllib.parse

import api_tokens
import http_common
import job_queue
import moonraker_host
import printer_actions
import plugins.checks as plugin_checks
import slicer_upload
import state
import uploads
from features import is_enabled
from http_common import HandlerBase

log = logging.getLogger(__name__)

START_MAX_BODY = 65536          # {"filename": ...}; far more than a file name needs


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
        if not api_tokens.has_scope(owner, "print.queue"):
            self._json({"error": "This key can't send prints: make one with the scope 'upload'"}, 403)
            return None
        return owner

    def _handle_moonraker(self, method: str) -> None:
        # "Upload from slicer" requires the queue (features.py), so turning the
        # queue off turns this off too, filament sync included.
        if not is_enabled("slicer_upload"):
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
        part = None
        try:
            fields, filename, part = slicer_upload.read_upload(self)
            project, name = slicer_upload.project_and_name(filename)
            name = uploads.sanitize_filename(name)
            to_queue = slicer_upload.is_true(fields.get("print"))
            if api_tokens.has_scope(owner, "print.start"):
                self._moonraker_send(owner, printer, part, name, to_queue, fields.get("root"))
                return
            print_owner, via = api_tokens.attribution(owner)
            job_queue.add_job(part, name, {
                "printer_type": "auto", "printer_id": printer.id, "project": project,
                "inbox": not to_queue, "owner": print_owner, "via": via,
            })
            part = None                     # add_job moved it into the queue folder
            log.info(f"[Queue] {name} sent from a slicer as Moonraker ({owner['name']}, {printer.id})"
                     f"{' into the queue' if to_queue else ' into the inbox'}")
            self._json({"item": {"path": name, "root": fields.get("root") or "gcodes"},
                        "print_started": False, "print_queued": to_queue, "action": "create_file"}, 201)
        except (slicer_upload.MultipartError, uploads.UploadError, job_queue.QueueError, ValueError) as e:
            self._json({"error": str(e)}, slicer_upload.refused_status(e))
        except Exception as e:
            log.warning(f"[Upload] Moonraker upload from a slicer failed: {type(e).__name__}: {e}")
            self._json({"error": f"Could not take the upload: {e}"}, 500)
        finally:
            if part is not None:
                part.unlink(missing_ok=True)

    def _moonraker_send(self, owner: dict, printer, local_path, name: str, start: bool, root) -> None:
        """A print.start key: the file goes straight to the printer through the
        same checks, reservation and send as the printer card's upload, and
        starts when Orca asked for "Upload and print". The caller deletes
        local_path."""
        refused = uploads.refusal(printer, start)
        if refused:
            self._json({"error": refused[1]}, refused[0])
            return
        with uploads.reserved(printer.id) as got:
            if not got:
                self._json({"error": "An upload to this printer is already in progress"}, 409)
                return
            loop = http_common.ws_loop()
            if loop is None:
                self._json({"error": "Server not ready"}, 503)
                return
            uploads.on_file_uploaded(printer.id, local_path, name)
            print_owner, via = api_tokens.attribution(owner)
            try:
                sent = uploads.send(
                    printer, local_path, name, start, print_owner, loop, via=via,
                    source="upload", permissions=set(api_tokens.scopes_of(owner)))
            except plugin_checks.PrintStartBlocked as e:
                self._json({"error": str(e)}, 409)
                return
            except TimeoutError:
                self._json({"error": "The printer did not take the file in time"}, 504)
                return
            if not sent:
                self._json({"error": "Upload succeeded but starting the print failed"}, 502)
                return
            log.info(f"[Upload] {name} sent from a slicer as Moonraker ({owner['name']}) to {printer.id}"
                     f"{' and started' if start else ''}")
            self._json({"item": {"path": name, "root": root or "gcodes"},
                        "print_started": start, "print_queued": False, "action": "create_file"}, 201)

    def _moonraker_start(self, owner: dict, printer) -> None:
        """POST /printer/print/start {"filename"}: start a file already on the
        printer. Only a print.start key; a queued file starts from Spooler once
        the plate is clear, so Orca is told print_queued and does not ask."""
        if not api_tokens.has_scope(owner, "print.start"):
            self._json({"error": "This key queues prints and can't start them"}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            if length > START_MAX_BODY:
                self.close_connection = True        # the body is left unread
                self._json({"error": "Request body too large"}, 413)
                return
            body = json.loads(self.rfile.read(length) or b"{}")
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
            print_owner, via = api_tokens.attribution(owner)
            return await printer_actions.start_print(
                printer, str(body.get("filename") or ""), source="direct",
                permissions=set(api_tokens.scopes_of(owner)), owner=print_owner, via=via)
        try:
            error = asyncio.run_coroutine_threadsafe(start(), loop).result(timeout=30)
        except plugin_checks.PrintStartBlocked as e:
            self._json({"error": str(e)}, 409)
            return
        except TimeoutError:
            self._json({"error": "The printer did not answer in time"}, 504)
            return
        except Exception as e:
            log.warning(f"[Upload] start from a slicer on {printer.id} failed: {type(e).__name__}: {e}")
            self._json({"error": f"Could not start the print: {e}"}, 502)
            return
        if error is None:
            self._json({"result": "ok"})
        elif error in (printer_actions.ERR_NO_FILENAME, printer_actions.ERR_BAD_FILENAME):
            self._json({"error": error}, 400)
        else:
            self._json({"error": error}, 502)
