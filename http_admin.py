"""
Push, import, diagnostics, upload, backup/restore, features, integrations.

Mixin for http_handler.SPHandler; split out of http_handler.py unchanged.
"""

import http_common
import logging
from http_common import HandlerBase
import asyncio
import config
import diagnostics
import job_queue
import planned
import printer_actions
import json
import math
import re
from notify import notifiers
import notify
import prints
import service
import dataset
import spaghetti
import update_check
import os
import state
import tempfile
import threading
import time
import uploads
import slicer_upload
from notify import user_channels
import users
import urllib.error
import urllib.parse
import urllib.request
import auth
from auth import current_user, has_permission
from backup import (
    BACKUP_DIR, RestoreError, create_backup_zip, list_auto_backups, restore_from_zip,
)
from features import FeatureError
from features import describe_all as describe_all_features, is_enabled, requires_feature, set_enabled
from pathlib import Path
import plugins.checks as plugin_checks
from plugins import host as plugin_host
from plugins import install as plugin_install
import me
from notify import push
from notify.push import WEBPUSH_AVAILABLE, add_subscription, has_subscriptions, remove_subscription, save_notif_settings, send_push_all
from snapshot import grab_jpeg
from spoolman import get_spoolman_db, get_spoolman_url, test_spoolman_connection

log = logging.getLogger(__name__)




# Why a printer can't get a planned start now (#313), by its state.
_NOT_FREE = {
    "offline": "The printer is offline. Plan a start once it is back.",
    "error":   "The printer reports an error. Plan a start once it is cleared.",
    "busy":    "The printer is busy. Plan a start once it is free and the plate is clear.",
}


def _time_field(v) -> float:
    """A time from a request body: a finite number of seconds, or ValueError.
    JSON lets NaN and Infinity through, and float() takes them."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("not a number")
    f = float(v)
    if not math.isfinite(f):
        raise ValueError("not finite")
    return f

class AdminMixin(HandlerBase):
    @requires_feature("notify_webpush")
    def _handle_push_subscribe(self):
        try:
            sub = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        endpoint = sub.get("endpoint", "")
        if not endpoint:
            self._json({"error": "Missing endpoint"}, 400)
            return
        add_subscription(sub, owner=current_user(self), device=me.device_name(self.headers.get("User-Agent", "")))
        self._json({"ok": True})

    @requires_feature("notify_webpush")
    def _handle_push_unsubscribe(self):
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        remove_subscription(body.get("endpoint", ""))
        self._json({"ok": True})

    @requires_feature("notifications")
    def _handle_notification_settings_get(self):
        data = dict(push.load_notif_settings())
        data["plugin_notifications"] = plugin_host.host.notify_metadata(shared=True)
        self._json(data)

    @requires_feature("notifications")
    def _handle_notif_settings(self):
        try:
            s = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        if not isinstance(s, dict):
            self._json({"error": "Expected a JSON object"}, 400)
            return
        s = dict(s)
        # Metadata the GET includes for the admin form, never stored as a setting.
        s.pop("plugin_notifications", None)
        existing = push.load_notif_settings()
        # An older page only submits the core events; keep plugin settings it
        # does not know about, while an explicit plugin key in `s` updates it.
        for key, value in existing.items():
            if key.startswith(notify.PLUGIN_EVENT_PREFIX) and key not in s:
                s[key] = value
        save_notif_settings(s)
        self._json({"ok": True})

    @requires_feature("notifications")
    def _handle_my_notifications_get(self):
        user = current_user(self)
        own = push.user_event_choices(user) if user else None
        shared = push.load_notif_settings()
        keys = sorted(set(notify.EVENT_SETTING.values()) | self._plugin_notification_events())
        self._json({
            "user": user,
            "custom": own is not None,
            # What this user's devices get now: their own choices, or the shared ones.
            "events": {k: push.user_wants(user, k, shared) for k in keys} if user else
                      {k: bool((shared.get(k) or {}).get("enabled")) for k in keys},
            "plugin_notifications": plugin_host.host.notify_metadata(user=user),
        })

    def _plugin_notification_events(self) -> set[str]:
        return {t["event"] for p in plugin_host.host.notify_metadata()
                for t in p["templates"]}

    @requires_feature("notifications")
    def _handle_my_notifications_set(self):
        """Save the signed-in user's own event choices ({"events": {key: bool}},
        or {"events": null} to follow the shared settings again)."""
        user = current_user(self)
        if not user:
            self._json({"error": "Sign in with an account to choose your own notifications."}, 400)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        if not isinstance(body, dict):
            self._json({"error": "Expected a JSON object"}, 400)
            return
        events = body.get("events")
        if events is not None and not isinstance(events, dict):
            self._json({"error": "events must be an object"}, 400)
            return
        valid = set(notify.EVENT_SETTING.values()) | self._plugin_notification_events()
        push.save_user_event_choices(user, None if events is None else
                                     {k: bool(v) for k, v in events.items() if k in valid})
        self._json({"ok": True})

    def _my_channels_user(self) -> str | None:
        """The signed-in user, when they may have own channels (sends the error otherwise)."""
        user = current_user(self)
        if not user:
            self._json({"error": "Sign in with an account to set up your own channels."}, 400)
            return None
        if not users.has_permission(user, user_channels.PERMISSION):
            self._json({"error": "forbidden", "need": user_channels.PERMISSION}, 403)
            return None
        return user

    @requires_feature("notifications")
    def _handle_my_channels_get(self):
        user = self._my_channels_user()
        if user:
            self._json({"channels": user_channels.describe(user)})

    @requires_feature("notifications")
    def _handle_my_channels_update(self):
        """{"channel": "telegram", "enabled": true, "values": {...}, "clear": [...]}"""
        user = self._my_channels_user()
        if not user:
            return
        try:
            body = json.loads(self._read_body() or b"{}")
            values, clear = body.get("values") or {}, body.get("clear") or []
            if not isinstance(values, dict) or not isinstance(clear, list):
                raise ValueError("Bad request.")
            enabled = body.get("enabled")
            user_channels.update(user, str(body.get("channel", "")),
                                 None if enabled is None else bool(enabled), values, clear)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        self._json({"ok": True, "channels": user_channels.describe(user)})

    @requires_feature("notifications")
    def _handle_my_channel_test(self, channel: str):
        self._read_body()
        user = self._my_channels_user()
        if not user:
            return
        vals = (user_channels.channels_of(user).get(channel) or {}).get("values") or {}
        if not user_channels.is_configured(channel, vals):
            msg = ("Spooler has no shared Telegram bot yet: ask an admin to set one up, or enter your own bot token."
                   if channel == "telegram" and vals.get("telegram.chat_id") else "Fill in the channel's settings first.")
            self._json({"ok": False, "message": msg}, 400)
            return
        try:
            notify.send_test(channel, notifiers.user_getter(vals, channel))
            self._json({"ok": True, "message": "Sent. Check your " + channel + "."})
        except notifiers.NotifierError as e:
            self._json({"ok": False, "message": str(e)}, 502)

    @requires_feature("notify_webpush")
    def _handle_push_test(self):
        self._read_body()
        if not WEBPUSH_AVAILABLE:
            self._json({"error": "Web Push not available on server"}, 503)
            return
        # Only to the tester's own devices ("" = login off: every device).
        owner = current_user(self)
        if not has_subscriptions(owner):
            self._json({"error": "No push subscriptions registered"}, 400)
            return
        send_push_all("Spooler — Test notification", "Push notifications are working!", owner=owner)
        self._json({"ok": True})

    @requires_feature("spoolman")
    def _handle_import_filaments(self):
        try:
            req_body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        brand = req_body.get("brand", "").strip()
        if not brand:
            self._json({"error": "brand required"}, 400)
            return
        db      = get_spoolman_db()
        entries = [f for f in db if f.get("manufacturer", "").lower() == brand.lower()]
        if not entries:
            self._json({"error": f"No filaments found for '{brand}'"}, 404)
            return
        try:
            vurl = f"{get_spoolman_url()}/api/v1/vendor?name={urllib.parse.quote(brand)}"
            with urllib.request.urlopen(vurl, timeout=5) as r:
                vendors = json.loads(r.read())
            if vendors:
                vendor_id = vendors[0]["id"]
            else:
                vreq = urllib.request.Request(
                    f"{get_spoolman_url()}/api/v1/vendor",
                    data=json.dumps({"name": brand}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(vreq, timeout=5) as r:
                    vendor_id = json.loads(r.read())["id"]
        except Exception as e:
            self._json({"error": f"Vendor error: {e}"}, 500)
            return
        try:
            with urllib.request.urlopen(
                f"{get_spoolman_url()}/api/v1/filament?limit=10000", timeout=5
            ) as r:
                existing = {f["article_number"] for f in json.loads(r.read()) if f.get("article_number")}
        except Exception:
            existing = set()
        created = skipped = 0
        for f in entries:
            article = f.get("id", "")
            if article and article in existing:
                skipped += 1
                continue
            body: dict = {
                "vendor_id": vendor_id,
                "material":  f.get("material", ""),
                "density":   f.get("density")  or 1.24,
                "diameter":  f.get("diameter") or 1.75,
                "weight":    f.get("weight")   or 1000,
            }
            if f.get("name"):          body["name"]                  = f["name"]
            if f.get("spool_weight"):  body["spool_weight"]           = f["spool_weight"]
            if f.get("color_hex"):     body["color_hex"]              = f["color_hex"].lstrip("#")
            if f.get("extruder_temp"): body["settings_extruder_temp"] = f["extruder_temp"]
            if f.get("bed_temp"):      body["settings_bed_temp"]      = f["bed_temp"]
            if article:                body["article_number"]         = article
            try:
                freq = urllib.request.Request(
                    f"{get_spoolman_url()}/api/v1/filament",
                    data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(freq, timeout=5) as r:
                    r.read()
                created += 1
            except Exception:
                skipped += 1
        log.info(f"[Import] {brand}: {created} created, {skipped} skipped")
        self._json({"brand": brand, "created": created, "skipped": skipped, "total": len(entries)})

    @requires_feature("report_problem")
    def _handle_diagnostics(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        # Plugin status and records carry a handler's free text (file names, a
        # printer it saw), like the log tee: maintenance only.
        maintenance = has_permission(self, "maintenance")
        data = diagnostics.build_report(
            qs.get("printer", [""])[0],
            self._visible_printer_ids(),
            include_logs=maintenance,
            plugins=plugin_host.host.status() if maintenance else None,
            include_plugin_records=maintenance,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="spooler-diagnostics.txt"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    @requires_feature("file_upload")
    def _handle_upload(self):
        """POST /api/upload/<printer_id>?name=<file>&start=0|1 with the raw
        file as the request body. The body is streamed to DATA_DIR/uploads/
        in chunks, then handed to the printer connection."""
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        printer_id = urllib.parse.unquote(parsed.path[len("/api/upload/"):])
        printer = state.printers.get(printer_id)
        if not printer or not self._can_see_printer(printer_id):
            self._json({"error": "Printer not found"}, 404)
            return
        start_after = params.get("start", ["0"])[0] in ("1", "true")
        refused = uploads.refusal(printer, start_after)
        if refused:
            self._json({"error": refused[1]}, refused[0])
            return
        with uploads.reserved(printer_id) as got:
            if not got:
                self._json({"error": "An upload to this printer is already in progress"}, 409)
                return
            self._upload_to_printer(printer, printer_id, params, start_after)

    def _upload_to_printer(self, printer, printer_id: str, params: dict, start_after: bool) -> None:
        local_path = None
        try:
            name = uploads.sanitize_filename(params.get("name", [""])[0])
            length = int(self.headers.get("Content-Length", 0))
            try:
                local_path = uploads.save_stream(self.rfile, length, name)
            except uploads.UploadError as e:
                # An oversized/invalid body was not read; the connection can't
                # be reused safely.
                self.close_connection = True
                self._json({"error": str(e)}, 413 if "too large" in str(e) else 400)
                return
            uploads.on_file_uploaded(printer_id, local_path, name)
            loop = http_common.ws_loop()
            if loop is None:
                self._json({"error": "Server not ready"}, 503)
                return
            # the owner attributes the print in history (Me page)
            if uploads.send(printer, local_path, name, start_after, current_user(self), loop,
                            source="upload", permissions=auth.caller_permissions(self)):
                self._json({"ok": True, "filename": name, "started": start_after})
            else:
                self._json({"error": "Upload succeeded but starting the print failed",
                            "filename": name}, 502)
        except plugin_checks.PrintStartBlocked as e:
            self._json({"error": str(e)}, 409)
        except uploads.UploadError as e:
            self._json({"error": str(e)}, 400 if str(e).startswith(("Invalid", "Unsupported")) else 502)
        except Exception as e:
            log.warning(f"[Upload] {printer_id} failed: {e}")
            self._json({"error": f"Upload failed: {e}"}, 500)
        finally:
            if local_path is not None:
                local_path.unlink(missing_ok=True)

    @requires_feature("job_queue")
    def _handle_queue_list(self):
        jobs = job_queue.list_jobs()
        try:
            warnings = job_queue.filament_warnings(jobs)
        except Exception as e:      # a check that can't be made is no reason to hide the queue
            log.warning(f"[Queue] filament check failed: {e}")
            warnings = {}
        for job in jobs:
            if job["id"] in warnings:
                job["filament_warning"] = warnings[job["id"]]
        self._json({"jobs": jobs})

    @requires_feature("job_queue")
    def _handle_queue_thumbnail(self):
        """GET /api/queue/<job id>/thumbnail -- the slicer's preview picture of a
        queued file, for anyone who may see the queue."""
        job_id = urllib.parse.unquote(self.path.split("?")[0][len("/api/queue/"):-len("/thumbnail")])
        found = job_queue.thumbnail(job_id) if re.fullmatch(r"[0-9a-f]{32}", job_id) else None
        if found is None:
            self._json({"error": "No picture"}, 404)
            return
        path, mime = found
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    @requires_feature("job_queue")
    def _handle_queue_upload(self):
        """POST /api/queue/upload?name=<file>&printer_type=&printer_id=&material=&colour=&quantity=&priority=&note=&project=&reference=&due=&not_before=&finish_by=
        with the raw file as the request body -- same streaming pattern as
        _handle_upload, but the file goes into the queue instead of straight
        to a printer."""
        qs = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(qs)
        local_path = None
        try:
            name = uploads.sanitize_filename(params.get("name", [""])[0])
            length = int(self.headers.get("Content-Length", 0))
            try:
                local_path = uploads.save_stream(self.rfile, length, name)
            except uploads.UploadError as e:
                self.close_connection = True
                self._json({"error": str(e)}, 413 if "too large" in str(e) else 400)
                return
            requirements = {k: params.get(k, [""])[0] for k in
                             ("printer_type", "printer_id", "material", "colour", "quantity", "priority", "note", "project", "reference", "due",
                              "not_before", "finish_by")}
            pid = (requirements.get("printer_id") or "").strip()
            if pid and not self._can_see_printer(pid):
                self._json({"error": "Printer not found"}, 404)
                return
            requirements["owner"] = current_user(self)
            job = job_queue.add_job(local_path, name, requirements)
            local_path = None  # add_job() moved it into the queue folder
            self._json({"ok": True, "job": job})
        except (uploads.UploadError, job_queue.QueueError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.warning(f"[Queue] upload failed: {e}")
            self._json({"error": f"Could not add to the queue: {e}"}, 500)
        finally:
            if local_path is not None:
                local_path.unlink(missing_ok=True)

    @requires_feature("job_queue")
    def _handle_queue_from_printer(self):
        """POST /api/queue/from-printer {printer_id, filename, quantity?, priority?,
        material?, colour?, note?, project?, reference?} -- queue a file that's already on that printer."""
        try:
            body = json.loads(self._read_body() or b"{}")
            printer_id = (body.get("printer_id") or "").strip()
            filename = (body.get("filename") or "").strip()
            if not printer_id or not filename:
                self._json({"error": "printer_id and filename are required"}, 400)
                return
            if not self._can_see_printer(printer_id):
                self._json({"error": "Printer not found"}, 404)
                return
            body["owner"] = current_user(self)
            job = job_queue.add_existing_job(printer_id, filename, body)
            self._json({"ok": True, "job": job})
        except job_queue.QueueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": f"Could not add to the queue: {e}"}, 500)

    @requires_feature("job_queue")
    def _handle_queue_update(self):
        """PATCH /api/queue/<job id> {priority?, quantity?, move: "up"|"down"?, status: "cancelled"?, note?, project?, reference?, result: "ok"|"failed"|null?, not_before?, finish_by?}"""
        job_id = urllib.parse.unquote(self.path[len("/api/queue/"):])
        try:
            changes = json.loads(self._read_body() or b"{}")
            if not isinstance(changes, dict):
                self._json({"error": "Bad request"}, 400)
                return
            job = job_queue.get_job(job_id)
            if job is None:
                self._json({"error": "Job not found"}, 404)
                return
            if self._labels_follow_the_print(changes):
                print_id = self._print_id_of(job)
                if print_id is not None:
                    if set(changes) - job_queue.PRINT_LABEL_FIELDS:
                        self._json({"error": "This job's print owns its labels now; "
                                              "edit the print."}, 400)
                        return
                    if not self._may_edit_print(print_id):
                        return
                    self._edit_print_of(print_id, job, changes)
                    return
            if not self._may_touch_job(job_id, cancelling=changes.get("status") == "cancelled",
                                       note=bool(changes) and set(changes) <= set(job_queue.LABEL_FIELDS)):
                return
            job = job_queue.update_job(job_id, changes)
            self._json({"ok": True, "job": job})
        except job_queue.QueueError as e:
            self._json({"error": str(e)}, 404 if "not found" in str(e).lower() else 400)
        except Exception as e:
            self._json({"error": f"Could not update the job: {e}"}, 500)

    def _labels_follow_the_print(self, changes: dict) -> bool:
        """Whether the change touches a field a print owns once it started.

        Whether it *has* started is decided by `_print_id_of`: before that the
        job owns the fields and the queue's own permission applies."""
        return bool(set(changes) & job_queue.PRINT_LABEL_FIELDS)

    def _print_id_of(self, job: dict) -> str | None:
        """The print this job started, or None before it started.

        `history_id` marks the finished row; `print_id` is set from
        `print_started`, so it covers the gap before the row exists. The live
        record is the last fallback for the moment between the two events."""
        if job.get("history_id"):
            return job["history_id"]
        if job.get("print_id"):
            return job["print_id"]
        record = prints.current(job.get("assigned_printer_id") or "")
        if record is not None and record.get("job_id") == job["id"]:
            return record["print_id"]
        return None

    def _may_edit_print(self, print_id: str) -> bool:
        """The print side's gate once a job is linked to its print (#185): the
        print is visible (by its own printer id, which survives a cancel that
        clears the job's) and the caller may edit a print (`history.edit`).
        The queue's ownership rule no longer applies on that side."""
        record = prints.get(print_id)
        if record is None:
            self._json({"error": "No such print"}, 404)
            return False
        printer_id = record.get("printer_id")
        if printer_id and not self._can_see_printer(printer_id):
            self._json({"error": "No such print"}, 404)
            return False
        if not has_permission(self, "history.edit"):
            self._json({"error": "forbidden", "need": "history.edit"}, 403)
            return False
        return True

    def _edit_print_of(self, print_id: str, job: dict, changes: dict) -> None:
        """Send a linked job's label edit through `prints.edit`, the one write path."""
        fields = {("verdict" if key == "result" else key): value
                  for key, value in changes.items()}
        try:
            record = prints.edit(print_id, fields)
        except prints.PrintEditError as e:
            self._json({"error": str(e)}, 404 if e.not_found else 400)
            return
        if job.get("history_id"):
            http_common.broadcast_history_update(
                print_id, record.get("printer_id"),
                {key: record.get(key) for key in prints.EDITABLE_FIELDS if key in fields})
        self._json({"ok": True, "job": job_queue.get_job(job["id"])})

    @requires_feature("job_queue")
    def _handle_queue_again(self):
        """POST /api/queue/<job id>/again -- queue a finished job's file once more,
        as the person asking."""
        job_id = urllib.parse.unquote(self.path[len("/api/queue/"):-len("/again")])
        try:
            old = job_queue.get_job(job_id)
            if old is None:
                self._json({"error": "Job not found"}, 404)
                return
            if old.get("printer_id") and not self._can_see_printer(old["printer_id"]):
                self._json({"error": "Printer not found"}, 404)
                return
            job = job_queue.print_again(job_id, owner=current_user(self))
            self._json({"ok": True, "job": job})
        except job_queue.QueueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": f"Could not queue it again: {e}"}, 500)

    @requires_feature("job_queue")
    def _handle_queue_delete(self):
        job_id = urllib.parse.unquote(self.path[len("/api/queue/"):])
        if not self._may_touch_job(job_id, cancelling=True):
            return
        try:
            job_queue.delete_job(job_id)
            self._json({"ok": True})
        except job_queue.QueueError as e:
            self._json({"error": str(e)}, 404)

    def _may_touch_job(self, job_id: str, cancelling: bool, note: bool = False) -> bool:
        """Authorise cancelling/removing a queued job by its owner. Reordering or
        re-prioritising (not cancelling) needs the general queue.manage permission;
        cancelling needs job.cancel_own (for your own) or job.cancel_any. Writing
        the job's note, project, reference, result or time bounds (note=True) is allowed to whoever may cancel it or manage the queue. Sends the
        error response and returns False when not allowed. No-ops (returns True)
        when login is off or the request carries no identity (single-admin/tests)."""
        from auth import AUTH_ENABLED
        user = current_user(self)
        if not AUTH_ENABLED or not user:
            return True
        job = job_queue.get_job(job_id)
        if job is None:
            self._json({"error": "Job not found"}, 404)
            return False
        if (cancelling or note) and users.can_cancel_job(user, job.get("owner")):
            return True
        if not cancelling and users.has_permission(user, "queue.manage"):
            return True
        self._json({"error": "forbidden",
                    "need": "job.cancel_any" if cancelling else "queue.manage"}, 403)
        return False

    @requires_feature("job_queue")
    def _handle_queue_confirm(self):
        """POST /api/queue/<printer id>/confirm {print_opts?, job_id?} -- the user has cleared
        the plate; upload and start this printer's assigned job now, or job_id when that is
        another waiting job this printer may print (it takes the printer), with the start dialog's
        choices (filament slots, leveling, timelapse, plate)."""
        printer_id = urllib.parse.unquote(self.path[len("/api/queue/"):-len("/confirm")])
        if not self._can_see_printer(printer_id):
            self._json({"error": "Printer not found"}, 404)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        print_opts = job_queue.clean_print_opts(body.get("print_opts") if isinstance(body, dict) else None)
        job_id = body.get("job_id") if isinstance(body, dict) and isinstance(body.get("job_id"), str) else None
        loop = http_common.ws_loop()
        if loop is None:
            self._json({"error": "Server not ready"}, 503)
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(
                job_queue.confirm_plate_cleared(
                    printer_id, print_opts, job_id, started_by=current_user(self),
                    permissions=auth.caller_permissions(self)), loop)
            job = fut.result(timeout=120)
            self._json({"ok": True, "job": job})
        except job_queue.QueueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.warning(f"[Queue] confirm failed for {printer_id}: {e}")
            self._json({"error": f"Could not start the print: {e}"}, 500)

    # ── plugin settings, secrets and actions (#144 §7) ──────────────────────

    def _plugin_error(self, exc: Exception, code: int = 400):
        from plugins import data as plugin_data
        from plugins import manifest as plugin_manifest
        from plugins import notifications as plugin_notifications
        if isinstance(exc, (plugin_data.PluginDataError, plugin_manifest.PluginError,
                            plugin_notifications.NotifyError)):
            self._json({"error": str(exc)}, code)
        else:
            log.error("[Plugins] request failed: %s", diagnostics.redact(str(exc)),
                      exc_info=(type(exc), exc, exc.__traceback__))
            self._json({"error": f"Plugin settings failed: {diagnostics.redact(str(exc))}"}, 500)

    def _plugin_json_body(self):
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return None
        if not isinstance(body, dict):
            self._json({"error": "Expected a JSON object"}, 400)
            return None
        return body

    def _handle_ui_get(self):
        try:
            self._json(plugin_host.host.ui_snapshot_for_user(current_user(self)))
        except Exception as e:
            self._plugin_error(e)

    def _handle_plugin_list(self):
        try:
            self._json({
                "plugins": plugin_host.host.list_settings_views(),
                "refused": plugin_host.host.refused_plugins(),
                "upload_enabled": plugin_install.upload_enabled() and auth.AUTH_ENABLED,
            })
        except Exception as e:
            self._plugin_error(e)

    def _handle_plugin_settings_get(self, plugin_id: str):
        try:
            self._json(plugin_host.host.settings_view(plugin_id))
        except plugin_host.PluginNotFound:
            self._json({"error": "Plugin not found"}, 404)
        except Exception as e:
            self._plugin_error(e)

    def _handle_plugin_settings_patch(self, plugin_id: str):
        body = self._plugin_json_body()
        if body is None:
            return
        values = body.get("values", {})
        clear = body.get("clear", [])
        if not isinstance(values, dict) or not isinstance(clear, list):
            self._json({"error": 'Expected {"values": {...}, "clear": [...]}'}, 400)
            return
        try:
            changed = plugin_host.host.patch_settings(plugin_id, values, clear)
            view = plugin_host.host.settings_view(plugin_id)
        except plugin_host.PluginNotFound:
            self._json({"error": "Plugin not found"}, 404)
        except Exception as e:
            self._plugin_error(e)
        else:
            self._json({"ok": True, "changed": changed, "settings": view})

    def _handle_plugin_notify_patch(self, plugin_id: str):
        body = self._plugin_json_body()
        if body is None:
            return
        if set(body) != {"enabled"} or not isinstance(body.get("enabled"), bool):
            self._json({"error": 'Expected {"enabled": true or false}'}, 400)
            return
        try:
            enabled = plugin_host.host.set_notify_consent(plugin_id, body["enabled"])
        except plugin_host.PluginNotFound:
            self._json({"error": "Plugin not found"}, 404)
        except Exception as e:
            self._plugin_error(e)
        else:
            self._json({"ok": True, "plugin_id": plugin_id, "enabled": enabled})

    def _handle_plugin_action(self, plugin_id: str, action_key: str):
        body = self._plugin_json_body()
        if body is None:
            return
        values = body.get("values", {})
        if not isinstance(values, dict):
            self._json({"error": 'Expected {"values": {...}}'}, 400)
            return
        printer_id = body.get("printer_id")
        print_id = body.get("print_id")
        for name, value in (("printer_id", printer_id), ("print_id", print_id)):
            if value is not None and (not isinstance(value, str) or not value):
                self._json({"error": f"{name} must be a non-empty string"}, 400)
                return
        try:
            resolved = plugin_host.host.resolve_action(
                plugin_id, action_key, printer_id=printer_id, print_id=print_id)
        except plugin_host.PluginNotFound:
            if has_permission(self, "settings.manage"):
                self._json({"error": "Plugin not found"}, 404)
            else:
                self._json({"error": "forbidden", "need": "settings.manage"}, 403)
            return
        except plugin_host.ActionNotFound as e:
            if has_permission(self, "settings.manage"):
                self._plugin_error(e)
            else:
                self._json({"error": "forbidden", "need": "settings.manage"}, 403)
            return
        except Exception as e:
            self._plugin_error(e)
            return
        if not self._require(resolved.permission):
            return
        context = resolved.context
        if "printer_id" in context:
            pid = context["printer_id"]
            if pid not in state.printers or not self._can_see_printer(pid):
                self._json({"error": "Printer not found"}, 404)
                return
        if "print_id" in context:
            print_record = prints.get(context["print_id"])
            if print_record is None or (
                    print_record.get("printer_id")
                    and not self._can_see_printer(print_record["printer_id"])):
                self._json({"error": "Print not found"}, 404)
                return

        async def run():
            return await plugin_host.host.run_resolved_action(resolved, values)

        try:
            result = self._run_plugin_coroutine(
                run(), timeout=plugin_host.host.action_timeout + 5.0)
        except plugin_host.PluginNotFound:
            self._json({"error": "Plugin not found"}, 404)
        except TimeoutError:
            self._json({"error": "The plugin action timed out"}, 504)
        except Exception as e:
            self._plugin_error(e)
        else:
            self._json(result)

    # ── plugin install/upgrade/remove from a zip (#324) ─────────────────────

    def _run_plugin_coroutine(self, coro, timeout: float = 120.0):
        loop = http_common.ws_loop()
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return future.result(timeout=timeout)
            except TimeoutError:
                future.cancel()
                raise
        return asyncio.run(coro)

    def _require_plugin_upload(self) -> bool:
        """Login and the zip-upload switch gate the install routes."""
        if not auth.AUTH_ENABLED:
            self._json({"error": "Turn login on to install or remove plugins."}, 403)
            return False
        if not plugin_install.upload_enabled():
            self._json({"error": "Plugin upload is disabled (SPOOLER_PLUGIN_UPLOAD=0)."}, 403)
            return False
        return True

    def _handle_plugin_install_upload(self):
        if not self._require_plugin_upload():
            return
        body = None
        try:
            boundary = slicer_upload.boundary_of(self.headers.get("Content-Type", ""))
            length = int(self.headers.get("Content-Length", 0) or 0)
            if length <= 0:
                raise plugin_install.PluginInstallError("Choose a .zip file.")
            limit = plugin_install.MAX_ZIP_BYTES + plugin_install.MAX_FIELD_BYTES
            try:
                body = uploads.save_stream(self.rfile, length, "plugin-upload", max_bytes=limit)
            except uploads.UploadError as e:
                self.close_connection = True
                if "too large" in str(e):
                    self._json({"error": "The zip is too large."}, 413)
                else:
                    self._json({"error": str(e)}, 400)
                return
            with tempfile.TemporaryDirectory(prefix="spooler-plugin-zip-") as td:
                _fields, found = slicer_upload.split_multipart(
                    body, boundary, Path(td), max_field=plugin_install.MAX_FIELD_BYTES)
                if found is None:
                    raise plugin_install.PluginInstallError("Choose a .zip file.")
                filename, zip_path = found
                preview = plugin_install.stage(plugin_host.host, zip_path, filename)
        except plugin_install.PluginInstallError as e:
            self._json({"error": str(e)}, 413 if isinstance(e, plugin_install.PluginTooLarge) else 400)
        except slicer_upload.MultipartError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.error("[Plugins] install upload failed: %s", diagnostics.redact(str(e)),
                      exc_info=(type(e), e, e.__traceback__))
            self._json({"error": f"Upload failed: {diagnostics.redact(str(e))}"}, 500)
        else:
            self._json(preview)
        finally:
            if body is not None:
                body.unlink(missing_ok=True)

    def _handle_plugin_install_confirm(self, token: str):
        if not self._require_plugin_upload():
            return
        try:
            result = self._run_plugin_coroutine(
                plugin_install.confirm(plugin_host.host, token, user=current_user(self) or ""))
        except plugin_install.NoSuchUpload:
            self._json({"error": "That upload has expired or is no longer staged."}, 404)
        except plugin_install.PluginInstallError as e:
            self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            log.error("[Plugins] install failed: %s", diagnostics.redact(str(e)),
                      exc_info=(type(e), e, e.__traceback__))
            self._json({"error": f"Install failed: {diagnostics.redact(str(e))}"}, 500)
        else:
            self._json(result)

    def _handle_plugin_install_discard(self, token: str):
        if not self._require_plugin_upload():
            return
        if plugin_install.discard(token):
            self._json({"ok": True})
        else:
            self._json({"error": "No such upload"}, 404)

    def _handle_plugin_uninstall(self, plugin_id: str, remove_data: bool):
        if not auth.AUTH_ENABLED:
            self._json({"error": "Turn login on to install or remove plugins."}, 403)
            return
        try:
            result = self._run_plugin_coroutine(
                plugin_install.uninstall(plugin_host.host, plugin_id,
                                         remove_data=remove_data,
                                         user=current_user(self) or ""))
        except plugin_host.PluginNotFound:
            self._json({"error": "Plugin not found"}, 404)
        except (plugin_host.PluginRequired, plugin_install.PluginInstallError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            log.error("[Plugins] uninstall failed: %s", diagnostics.redact(str(e)),
                      exc_info=(type(e), e, e.__traceback__))
            self._json({"error": f"Could not remove the plugin: {diagnostics.redact(str(e))}"}, 500)
        else:
            self._json(result)

    def _handle_planned(self, method: str):
        """POST /api/planned/<printer id> {filename | job_id, print_opts?, start_at, finish_at?}
        plans a start (#313): the plate is clear, start it then. DELETE calls the plan off.
        The browser has turned a "finish by" into start_at already."""
        printer_id = urllib.parse.unquote(self.path.split("?")[0][len("/api/planned/"):])
        printer = state.printers.get(printer_id)
        if printer is None or not self._can_see_printer(printer_id):
            self._json({"error": "Printer not found"}, 404)
            return
        if method == "DELETE":
            plan = planned.remove(printer_id)
            if plan is not None:
                log.info(f"[Planned] {plan.filename} on {printer.name} cancelled by {current_user(self) or '?'}")
            self._json({"ok": True})
            return
        raw = self._read_body()
        if raw is None and int(self.headers.get("Content-Length", 0) or 0) > 0:
            return      # refused (413) and answered already
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
            filename = str(body.get("filename") or "").strip()
            job_id = body.get("job_id") if isinstance(body.get("job_id"), str) else None
            start_at = _time_field(body["start_at"])
            finish_at = _time_field(body["finish_at"]) if body.get("finish_at") is not None else None
        except (ValueError, TypeError, KeyError):
            self._json({"error": "Bad request"}, 400)
            return
        if filename and printer_actions.bad_filename(filename):
            self._json({"error": "Bad filename"}, 400)
            return
        st = printer.to_dict().get("state")
        if st not in planned.FREE:
            self._json({"error": _NOT_FREE.get(st, _NOT_FREE["busy"])}, 400)
            return
        plan = planned.Plan(printer_id=printer_id, filename=filename, job_id=job_id,
                            print_opts=job_queue.clean_print_opts(body.get("print_opts")),
                            start_at=start_at, finish_at=finish_at, by=current_user(self) or "")
        try:
            planned.validate(plan, time.time())
            planned.add(plan)
        except planned.PlanError as e:
            self._json({"error": str(e)}, 400)
            return
        self._json({"ok": True, "planned": planned.view(printer_id)})

    @requires_feature("backup")
    def _handle_backup_download(self):
        qs = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(qs)
        include_secrets = params.get("include_secrets", ["0"])[0].lower() in ("1", "true", "yes")
        include_plugin_secrets = params.get("include_plugin_secrets", ["1"])[0].lower() in ("1", "true", "yes")
        include_files = params.get("include_files", ["0"])[0].lower() in ("1", "true", "yes")
        tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip")
        os.close(tmp_fd)
        try:
            try:
                manifest = create_backup_zip(Path(tmp_name), include_secrets=include_secrets,
                                             include_files=include_files,
                                             include_plugin_secrets=include_plugin_secrets)
            except Exception as e:
                self._json({"error": f"Backup failed: {e}"}, 500)
                return
            date = time.strftime("%Y-%m-%d")
            filename = f"spooler-backup-{manifest['spooler_version']}-{date}.zip"
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            if manifest.get("skipped"):
                skipped = "; ".join(
                    f"{item['name']} ({item['reason']})" for item in manifest["skipped"])
                self.send_header("X-Spooler-Backup-Skipped", skipped)
            self.send_header("Content-Length", str(os.path.getsize(tmp_name)))
            self.end_headers()
            with open(tmp_name, "rb") as f:       # streamed: with the g-code files it can be large
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    self.wfile.write(chunk)
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    @requires_feature("backup")
    def _handle_backup_file_download(self):
        # Only ever resolve by exact match against what list_auto_backups()
        # itself already reports -- the requested name is never joined onto
        # a filesystem path, so a "../.." in it just fails to match anything.
        name = urllib.parse.unquote(self.path[len("/api/backups/"):].split("?")[0])
        if name not in {b["name"] for b in list_auto_backups()}:
            self._json({"error": "Not found"}, 404)
            return
        data = (BACKUP_DIR / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @requires_feature("backup")
    def _handle_restore(self):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            self._json({"error": "No file uploaded"}, 400)
            return
        body = self._read_body()
        if body is None:
            return  # _read_body() already sent a 413 if the body was too large
        tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip")
        try:
            with os.fdopen(tmp_fd, "wb") as f:
                f.write(body)
            manifest = restore_from_zip(Path(tmp_name))
        except RestoreError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception as e:
            self._json({"error": f"Restore failed: {e}"}, 500)
            return
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        self._json({
            "ok": True,
            "manifest": manifest,
            "message": "Restored. Spooler is restarting — reload this page in a few seconds.",
        })
        # In-memory state (loaded printer connections and their live asyncio
        # tasks, the cached VAPID key, auth sessions) can't be safely swapped
        # out from under a running process -- a controlled restart is the
        # robust way to pick up the restored files everywhere. Delayed so the
        # response above actually reaches the client first. Docker's
        # restart: unless-stopped brings the container back automatically;
        # outside Docker the process needs restarting by hand.
        threading.Timer(1.0, lambda: os._exit(0)).start()

    @requires_feature("service_log")
    def _handle_service_get(self):
        self._json(service.overview({p.id: {"name": p.name, "type": p.printer_type}
                                      for p in state.printers.values()}))

    @requires_feature("service_log")
    def _handle_service_post(self, what: str):
        try:
            body = json.loads(self._read_body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        try:
            # The service layer validates and raises ServiceError for missing
            # fields; an absent JSON value is the same as an empty one.
            printer_id = str(body.get("printer_id") or "")
            if what == "hours":
                item = {"hours": service.set_print_hours(printer_id, body.get("hours"))}
            elif what == "tasks":
                item = service.add_task(printer_id, str(body.get("name") or ""), body.get("interval"),
                                        str(body.get("kind") or "other"),
                                        str(body.get("unit") or "hours"))
            else:
                item = service.add_log(printer_id, str(body.get("kind") or ""),
                                       str(body.get("note") or ""),
                                       body.get("date"), body.get("task_id"))
        except service.ServiceError as e:
            self._json({"error": str(e)}, 400)
            return
        self._json({"ok": True, "item": item})

    @requires_feature("service_log")
    def _handle_service_delete(self):
        parts = self.path.split("?")[0].split("/")          # ['', 'api', 'service', 'tasks'|'log', id]
        what, item_id = (parts[3], parts[4]) if len(parts) == 5 else ("", "")
        ok = service.delete_task(item_id) if what == "tasks" else service.delete_log(item_id) if what == "log" else False
        self._json({"ok": True} if ok else {"error": "Not found"}, 200 if ok else 404)

    def _handle_patch_features(self):
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        key = body.get("key")
        enabled = body.get("enabled")
        if not isinstance(key, str) or not isinstance(enabled, bool):
            self._json({"error": "Expected {\"key\": str, \"enabled\": bool}"}, 400)
            return
        try:
            cascaded = set_enabled(key, enabled)
        except FeatureError as e:
            self._json({"error": str(e)}, 400)
            return
        features = describe_all_features()
        self._json({"ok": True, "features": features, "cascaded": cascaded})
        # Broadcasting runs on the asyncio loop, this handler runs on its own
        # HTTP request thread -- http_common.ws_loop() is the same loop reference the combo
        # WebSocket adopter below already uses to bridge threads safely.
        loop = http_common.ws_loop()
        if loop is not None:
            asyncio.run_coroutine_threadsafe(
                state.broadcast_to_browsers({"type": "features_changed", "features": features}),
                loop,
            )

    def _handle_patch_integrations(self):
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        values = body.get("values", {})
        clear_keys = body.get("clear", [])
        if not isinstance(values, dict) or not isinstance(clear_keys, list):
            self._json({"error": 'Expected {"values": {...}, "clear": [...]}'}, 400)
            return

        errors = {}
        for key, value in values.items():
            field = config.FIELDS.get(key)
            if field is None:
                errors[key] = "Unknown field"
                continue
            if field.type == "secret" and value == "":
                continue  # blank secret field on save means "leave unchanged"
            try:
                config.set(key, value)
            except config.ConfigError as e:
                errors[key] = str(e)
        for key in clear_keys:
            try:
                config.clear(key)
            except config.ConfigError as e:
                errors[key] = str(e)

        if errors:
            self._json({"error": "Some fields could not be updated", "fields": errors}, 400)
            return
        self._json({"ok": True, "fields": config.describe_all()})

    def _handle_test_notifier(self, channel: str):
        self._read_body()
        feature = notifiers.CHANNELS[channel][0]
        if not is_enabled(feature):
            self._json({"error": "feature_disabled", "feature": feature}, 403)
            return
        ok, message = True, "Test message sent."
        try:
            notify.send_test(channel)
        except notifiers.NotifierError as e:
            ok, message = False, str(e)
        config.record_test_result(channel, ok, message)
        self._json({"ok": ok, "message": message})

    @requires_feature("update_check")
    def _handle_update_skip(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            update_check.skip(str(body.get("version") or ""))
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        self._json({"ok": True})

    @requires_feature("dataset_collection")
    def _handle_dataset_label(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            printer = state.printers.get(body.get("printer_id"))
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        if printer is None:
            self._json({"error": "Unknown printer"}, 404)
            return
        try:
            dataset.label_now(printer, body.get("label"))
        except dataset.DatasetError as e:
            self._json({"error": str(e)}, 409)
            return
        self._json({"ok": True})

    @requires_feature("spoolman")
    @requires_feature("spaghetti_detection")
    def _handle_test_spaghetti(self):
        self._read_body()
        jpeg = None
        for p in list(state.printers.values()):          # a real camera picture is the better test
            if p.camera_url and p.connected:
                jpeg = grab_jpeg(p.camera_url)
                if jpeg:
                    break
        result = spaghetti.test_connection(jpeg)
        config.record_test_result("spaghetti", result["ok"], result["message"])
        self._json(result)

    def _handle_test_spoolman(self):
        self._read_body()
        result = test_spoolman_connection()
        config.record_test_result("spoolman", result["ok"], result["message"])
        self._json(result)

    # ── Users & roles (RBAC admin) ───────────────────────────────────────────

    def _handle_users_list(self):
        self._json({"users": users.list_users(), "current": current_user(self)})

    def _handle_users_create(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            u = users.create_user(body.get("username", ""), body.get("password", ""),
                                  body.get("role", ""), printers=body.get("printers"))
            self._json({"ok": True, "user": u})
        except ValueError as e:
            self._json({"error": str(e)}, 400)

    def _handle_users_update(self, username: str):
        try:
            body = json.loads(self._read_body() or b"{}")
            if body.get("password"):
                users.set_password(username, body["password"])
                # The old password's sessions end (the admin's own, if it's their own account, stays).
                auth.sign_out_other_sessions(username, auth._parse_sid(self.headers.get("Cookie", "")))
            if body.get("role"):
                users.set_role(username, body["role"])
            if "printers" in body:
                users.set_user_printers(username, body["printers"])
            self._json({"ok": True, "user": users.get_user(username)})
        except ValueError as e:
            self._json({"error": str(e)}, 400)

    def _handle_users_delete(self, username: str):
        try:
            users.delete_user(username)
            auth.sign_out_other_sessions(username, "")     # a deleted user's cookie stops working at once
            push.remove_owner(username)
            user_channels.remove_user(username)
            self._json({"ok": True})
        except ValueError as e:
            self._json({"error": str(e)}, 400)

    def _handle_roles_list(self):
        self._json({"roles": users.list_roles(),
                    "permissions": [{"key": k, "label": lbl} for k, lbl in users.PERMISSIONS]})

    def _handle_roles_create(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            r = users.create_role(body.get("name", ""), body.get("permissions", []),
                                  body.get("label", ""),
                                  printers=body.get("printers", users.ALL_PRINTERS))
            self._json({"ok": True, "role": r})
        except ValueError as e:
            self._json({"error": str(e)}, 400)

    def _handle_roles_update(self, name: str):
        try:
            body = json.loads(self._read_body() or b"{}")
            users.update_role(name, permissions=body.get("permissions"),
                              label=body.get("label"), printers=body.get("printers"))
            self._json({"ok": True})
        except ValueError as e:
            self._json({"error": str(e)}, 400)

    def _handle_roles_delete(self, name: str):
        try:
            users.delete_role(name)
            self._json({"ok": True})
        except ValueError as e:
            self._json({"error": str(e)}, 400)
