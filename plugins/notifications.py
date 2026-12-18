"""Plugin notifications (#144 §8): consent, admission, rendering and rate limits.

A plugin declares templates in ``plugin.toml`` under ``[notify]`` and calls
``core.notify.send(intent)``. The core owns consent (off by default), the
actual event keys (``plugin.<plugin_id>.<template_id>``), rendering, the
per-plugin token bucket and duplicate window, preferences, camera capture and
delivery through the existing notification channels.

This module is deliberately independent of ``plugins.host``: the host owns an
instance of :class:`PluginNotifications` and passes loaded manifests/plugins,
while ``notify.py`` never imports anything from ``plugins``. State that must
survive a restart (consent) lives at ``DATA_DIR/notification_plugins.json``;
rate and duplicate state are in memory.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import threading
import time
from pathlib import Path
from typing import Any

import config
import diagnostics
import features
import notify
import persistence
import state
from notify import push

from . import manifest as manifest_mod

log = logging.getLogger(__name__)

EVENT_PREFIX = "plugin."
CONSENT_FILENAME = "notification_plugins.json"
DUPLICATE_WINDOW_S = 300.0
MAX_IMAGE_BYTES = manifest_mod.MAX_NOTIFY_IMAGE_BYTES
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8"
ALLOWED_INTENT_KEYS = frozenset({"template", "variables", "printer_id", "priority", "image"})
_VARIABLE_NAME_RE = manifest_mod.NOTIFY_VARIABLE_RE

_consent_lock = threading.RLock()


class NotifyError(ValueError):
    """A notification intent or plugin declaration that cannot be used."""


# ── consent (core-owned, not plugin data) ───────────────────────────────────

def event_key(plugin_id: str, template_id: str) -> str:
    return f"{EVENT_PREFIX}{plugin_id}.{template_id}"


def consent_path() -> Path:
    """``DATA_DIR/notification_plugins.json``, resolved at call time for tests."""
    return persistence.DATA_DIR / CONSENT_FILENAME


def _read_consent() -> dict[str, bool]:
    path = consent_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("[Plugins] cannot read %s: %s", CONSENT_FILENAME, e)
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        log.warning("[Plugins] %s is not valid JSON: %s", CONSENT_FILENAME, e)
        return {}
    if not isinstance(data, dict):
        log.warning("[Plugins] %s must be a JSON object", CONSENT_FILENAME)
        return {}
    return {key: value for key, value in data.items()
            if isinstance(key, str) and isinstance(value, bool)}


def _write_consent(data: dict[str, bool]) -> None:
    try:
        persistence._atomic_write(consent_path(), json.dumps(data, indent=2), mode=0o600)
    except OSError as e:
        raise NotifyError(f"cannot save {CONSENT_FILENAME}: {e}") from e


def is_consented(plugin_id: str) -> bool:
    with _consent_lock:
        return bool(_read_consent().get(plugin_id, False))


def set_consent(plugin_id: str, enabled: bool,
                spec: manifest_mod.NotifySpec) -> bool:
    """Store an admin's consent; on first enabling seed each template's shared key.

    A template that already has a value in ``notification_settings.json`` is
    left alone, and templates added by a later upgrade are not seeded later
    (they start off until an admin turns them on).
    """
    with _consent_lock:
        data = _read_consent()
        if not enabled and plugin_id not in data:
            # Off is the default (absence); a never-consented plugin has no
            # record, so its first real enabling still seeds its templates.
            return False
        was = data.get(plugin_id)
        data[plugin_id] = bool(enabled)
        _write_consent(data)
        if enabled and was is None:
            shared = push.load_notif_settings()
            changed = False
            for template in spec.templates:
                key = event_key(plugin_id, template.id)
                if key not in shared:
                    shared[key] = {"enabled": True}
                    changed = True
            if changed:
                push.save_notif_settings(shared)
        return bool(enabled)


def clear_consent(plugin_id: str) -> None:
    """Forget a removed plugin's consent so a reinstall starts off again."""
    with _consent_lock:
        data = _read_consent()
        if plugin_id in data:
            del data[plugin_id]
            _write_consent(data)


def notify_ceiling() -> int:
    """The admin ceiling for a plugin's ``per_hour`` (default 60)."""
    value = config.get("notify.plugin_per_hour")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        log.warning("[Notify] notify.plugin_per_hour is not a non-negative whole number; "
                    "using the default %d", manifest_mod.DEFAULT_NOTIFY_CEILING)
        return manifest_mod.DEFAULT_NOTIFY_CEILING
    return value


# ── metadata for the notification settings pages ────────────────────────────

def describe_plugins(plugins: Any, *, user: str | None = None,
                     shared: bool = False) -> list[dict[str, Any]]:
    """Every loaded plugin that declares `[notify]`, with consent and templates.

    ``shared`` reports the shared template setting; otherwise each template's
    ``enabled`` is the effective choice for `user` (or the shared setting when
    login is off / no user). Labels and descriptions are the manifest strings.
    """
    settings = push.load_notif_settings()
    ceiling = notify_ceiling()
    out: list[dict[str, Any]] = []
    ordered = sorted(plugins, key=lambda p: (p.manifest.name.casefold(), p.id))
    for loaded in ordered:
        spec = loaded.manifest.notify
        if spec is None:
            continue
        templates: list[dict[str, Any]] = []
        for template in spec.templates:
            key = event_key(loaded.id, template.id)
            entry = settings.get(key)
            shared_on = isinstance(entry, dict) and bool(entry.get("enabled"))
            if shared:
                enabled = shared_on
            elif user:
                enabled = push.user_wants(user, key, settings)
            else:
                enabled = shared_on
            templates.append({
                "id": template.id,
                "event": key,
                "label": template.label,
                "description": template.description,
                "priority": template.priority,
                "enabled": enabled,
            })
        out.append({
            "id": loaded.id,
            "name": loaded.manifest.name,
            "version": loaded.manifest.version,
            "state": str(loaded.state),
            "consent": is_consented(loaded.id),
            "burst": spec.burst,
            "per_hour": spec.per_hour,
            "ceiling": ceiling,
            "over_ceiling": spec.per_hour > ceiling,
            "images": True,
            "templates": templates,
        })
    return out


# ── validation helpers ──────────────────────────────────────────────────────

def _validate_variables_shape(variables: object) -> dict[str, Any]:
    if not isinstance(variables, dict):
        raise NotifyError("variables must be an object")
    if len(variables) > manifest_mod.MAX_NOTIFY_VARIABLES:
        raise NotifyError(
            f"variables has more than {manifest_mod.MAX_NOTIFY_VARIABLES} keys")
    validated: dict[str, Any] = {}
    for key, value in variables.items():
        if not isinstance(key, str) or not _VARIABLE_NAME_RE.fullmatch(key):
            raise NotifyError(
                f"invalid variable name {key!r}: lowercase letters, digits and '_' "
                "(1-32 characters)")
        if isinstance(value, (bool, int)):
            pass
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise NotifyError(f"variable {key!r} must be a finite number")
        elif isinstance(value, str):
            if len(value) > manifest_mod.MAX_NOTIFY_VARIABLE_STR:
                raise NotifyError(
                    f"variable {key!r} is longer than "
                    f"{manifest_mod.MAX_NOTIFY_VARIABLE_STR} characters")
        else:
            raise NotifyError(
                f"variable {key!r} must be a string, whole/decimal number or true/false")
        validated[key] = value
    return validated


def _validate_variables(variables: dict[str, Any],
                        template: manifest_mod.NotifyTemplate) -> dict[str, Any]:
    missing = next((name for name in template.variables if name not in variables), None)
    if missing is not None:
        raise NotifyError(f"template {template.id!r} needs variable {missing!r}")
    extra = next((key for key in variables if key not in template.variables), None)
    if extra is not None:
        raise NotifyError(f"variable {extra!r} is not used by template {template.id!r}")
    return variables


def _validate_image(raw: object) -> tuple[str | bytes | None, tuple | None]:
    if raw == "camera":
        return "camera", ("camera",)
    if isinstance(raw, bytes):
        if len(raw) > MAX_IMAGE_BYTES:
            raise NotifyError(
                f"image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MiB")
        if not (raw.startswith(PNG_MAGIC) or raw.startswith(JPEG_MAGIC)):
            raise NotifyError("image must be PNG or JPEG bytes")
        copied = bytes(raw)
        digest = hashlib.sha256(copied).hexdigest()
        return copied, ("bytes", digest)
    raise NotifyError('image must be "camera" or PNG/JPEG bytes (no URLs or file paths)')


def validate_intent_basics(intent: object) -> dict[str, Any]:
    """Validate an intent's shape (all fields except template declarations).

    Shared by the real host and FakeHost so both enforce one contract; the
    host additionally checks the template exists and its variables match."""
    if not isinstance(intent, dict):
        raise NotifyError("notification intent must be an object")
    unknown = next((key for key in intent if key not in ALLOWED_INTENT_KEYS), None)
    if unknown is not None:
        raise NotifyError(f"unknown notification intent key {unknown!r}")
    if "template" not in intent:
        raise NotifyError("notification intent needs a template")
    template_id = intent["template"]
    if not isinstance(template_id, str) or not template_id:
        raise NotifyError("template must be a non-empty string")
    variables = _validate_variables_shape(intent.get("variables", {}))

    printer_id = ""
    if "printer_id" in intent:
        raw_printer = intent["printer_id"]
        if not isinstance(raw_printer, str) or not raw_printer:
            raise NotifyError("printer_id must be a non-empty string when given")
        printer_id = raw_printer

    priority: str | None = None
    if "priority" in intent:
        raw_priority = intent["priority"]
        if (not isinstance(raw_priority, str)
                or raw_priority not in manifest_mod.NOTIFY_PRIORITIES):
            raise NotifyError(
                f"unknown priority {raw_priority!r}; must be one of "
                f"{', '.join(sorted(manifest_mod.NOTIFY_PRIORITIES))}")
        priority = raw_priority

    image_value: str | bytes | None = None
    image_kind: tuple | None = None
    if "image" in intent:
        image_value, image_kind = _validate_image(intent["image"])
    return {
        "template": template_id,
        "variables": variables,
        "printer_id": printer_id,
        "priority": priority,
        "image_value": image_value,
        "image_kind": image_kind,
    }


def _render_value(value: Any) -> str:
    return str(value)


# ── one host's admission and delivery ───────────────────────────────────────

class PluginNotifications:
    """Per-host notification admission (consent, preferences, duplicates, bucket)."""

    def __init__(self, host: Any):
        self.host = host
        self._lock = threading.RLock()
        self._buckets: dict[str, dict[str, Any]] = {}
        self._seen: dict[str, dict[tuple, float]] = {}
        self._pending: dict[str, set] = {}

    # ── lifecycle hooks ─────────────────────────────────────────────────────

    def reset_plugin(self, plugin_id: str) -> None:
        """Forget rate/duplicate state and pending work for a (re)loaded plugin."""
        self.forget(plugin_id)

    def forget(self, plugin_id: str) -> None:
        with self._lock:
            self._buckets.pop(plugin_id, None)
            self._seen.pop(plugin_id, None)
        self.drop_pending(plugin_id)

    def drop_pending(self, plugin_id: str) -> None:
        with self._lock:
            pending = list(self._pending.pop(plugin_id, ()))
        for task in pending:
            try:
                task.cancel()
            except Exception as e:
                log.warning("[Notify] %s: could not cancel a pending notification: %s: %s",
                            plugin_id, type(e).__name__, e)

    # ── admission ───────────────────────────────────────────────────────────

    def send(self, loaded: Any, intent: object) -> str:
        """Validate, filter, rate-limit and enqueue one plugin notification."""
        spec = loaded.manifest.notify
        if spec is None:
            raise NotifyError(
                f"plugin {loaded.id!r} declares no [notify] templates in plugin.toml")
        prepared = self._prepare(loaded, spec, intent)
        plugin_id = loaded.id
        event = prepared["event"]

        if not features.is_enabled("notifications"):
            return "muted"
        if not is_consented(plugin_id):
            return "muted"
        if not notify.is_event_on(event):
            return "muted"

        ceiling = notify_ceiling()
        if spec.per_hour > ceiling:
            diagnostics.record(
                "plugin", "notify_ceiling",
                f"{plugin_id}: notification limit {spec.per_hour}/h is above the admin ceiling "
                f"of {ceiling}/h")
            return "muted"

        probe = self._notification(plugin_id, prepared, None)
        if not notify.has_delivery_target(probe):
            return "muted"

        now = time.monotonic()
        rate_limited = False
        canonical = prepared["canonical"]
        with self._lock:
            seen = self._seen.setdefault(plugin_id, {})
            stale = [key for key, at in seen.items() if now - at >= DUPLICATE_WINDOW_S]
            for key in stale:
                del seen[key]
            if canonical in seen:
                return "muted"
            bucket = self._bucket_for(plugin_id, spec, now)
            if bucket["tokens"] < 1.0:
                rate_limited = True
            else:
                bucket["tokens"] -= 1.0
                seen[canonical] = now

        if rate_limited:
            log.warning("[Notify] plugin %s template %s rate limited; dropped",
                        plugin_id, prepared["template_id"])
            return "rate_limited"

        self._schedule(loaded, prepared)
        return "accepted"

    def _prepare(self, loaded: Any, spec: manifest_mod.NotifySpec,
                 intent: object) -> dict[str, Any]:
        basics = validate_intent_basics(intent)
        template_id = basics["template"]
        template = spec.template(template_id)
        if template is None:
            raise NotifyError(
                f"plugin {loaded.id!r} declares no notification template {template_id!r}")
        variables = _validate_variables(basics["variables"], template)

        printer_id = basics["printer_id"]
        printer_name = ""
        if printer_id:
            printer = state.printers.get(printer_id)
            if printer is None:
                raise NotifyError(f"unknown printer {printer_id!r}")
            printer_name = getattr(printer, "name", "") or printer_id
        if template.uses_printer and not printer_id:
            raise NotifyError(
                f"template {template.id!r} uses {{printer}}, so printer_id is required")

        priority = basics["priority"] or template.priority
        image_value = basics["image_value"]
        image_kind = basics["image_kind"]

        fields: dict[str, Any] = {"plugin": loaded.manifest.name}
        if printer_id:
            fields["printer"] = printer_name
        for key, value in variables.items():
            fields[key] = _render_value(value)
        title = manifest_mod.render_notify_text(template.title, fields)
        body = manifest_mod.render_notify_text(template.body, fields)
        body = f"{body}\nvia {loaded.manifest.name}"
        if len(title) > manifest_mod.MAX_NOTIFY_TITLE:
            raise NotifyError(
                f"template {template.id!r}: title is longer than "
                f"{manifest_mod.MAX_NOTIFY_TITLE} characters")
        if len(body) > manifest_mod.MAX_NOTIFY_BODY:
            raise NotifyError(
                f"template {template.id!r}: body is longer than "
                f"{manifest_mod.MAX_NOTIFY_BODY} characters")
        for label, text in (("title", title), ("body", body)):
            problem = manifest_mod.notify_text_problem(text)
            if problem is not None:
                raise NotifyError(f"template {template.id!r} {label}: {problem}")

        event = event_key(loaded.id, template.id)
        var_key = tuple((key, type(variables[key]).__name__, variables[key])
                        for key in sorted(variables))
        canonical = (loaded.id, template.id, printer_id, priority, var_key, image_kind)
        return {
            "template": template,
            "template_id": template.id,
            "event": event,
            "title": title,
            "body": body,
            "priority": priority,
            "printer_id": printer_id,
            "printer_name": printer_name,
            "image_value": image_value,
            "canonical": canonical,
        }

    def _bucket_for(self, plugin_id: str, spec: manifest_mod.NotifySpec,
                    now: float) -> dict[str, Any]:
        bucket = self._buckets.get(plugin_id)
        if (bucket is None or bucket["burst"] != spec.burst
                or bucket["per_hour"] != spec.per_hour):
            bucket = {"tokens": float(spec.burst), "burst": spec.burst,
                      "per_hour": spec.per_hour, "updated": now}
            self._buckets[plugin_id] = bucket
            return bucket
        elapsed = max(0.0, now - float(bucket["updated"]))
        if elapsed:
            refill = spec.per_hour / 3600.0
            bucket["tokens"] = min(float(spec.burst),
                                   float(bucket["tokens"]) + elapsed * refill)
            bucket["updated"] = now
        return bucket

    # ── delivery ────────────────────────────────────────────────────────────

    def _plugin_active(self, plugin_id: str) -> bool:
        plugins = getattr(self.host, "plugins", None) or {}
        loaded = plugins.get(plugin_id)
        if loaded is None:
            return False
        if getattr(loaded, "stopping", False):
            return False
        return str(getattr(loaded, "state", "started")) not in (
            "stopped", "suspended", "disabled", "failed")

    def _may_deliver(self, plugin_id: str) -> bool:
        return (self._plugin_active(plugin_id)
                and features.is_enabled("notifications")
                and is_consented(plugin_id))

    def _notification(self, plugin_id: str, prepared: dict[str, Any],
                      image: bytes | None) -> notify.Notification:
        return notify.Notification(
            prepared["event"], prepared["printer_id"], prepared["title"], prepared["body"],
            image, priority=prepared["priority"], printer_name=prepared["printer_name"],
            plugin_id=plugin_id, template=prepared["template_id"])

    def _schedule(self, loaded: Any, prepared: dict[str, Any]) -> None:
        plugin_id = loaded.id
        coro = self._deliver(plugin_id, prepared)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        task: Any
        if running is not None and not running.is_closed():
            task = running.create_task(coro)
        else:
            loop = getattr(self.host, "_loop", None)
            if loop is None or loop.is_closed() or not loop.is_running():
                loop = state.main_loop()
            if loop is not None and not loop.is_closed() and loop.is_running():
                task = asyncio.run_coroutine_threadsafe(coro, loop)
            else:
                coro.close()
                self._deliver_sync(plugin_id, prepared)
                return
        with self._lock:
            self._pending.setdefault(plugin_id, set()).add(task)

        def done(future: Any, pid: str = plugin_id) -> None:
            with self._lock:
                pending = self._pending.get(pid)
                if pending is not None:
                    pending.discard(future)

        task.add_done_callback(done)

    async def _deliver(self, plugin_id: str, prepared: dict[str, Any]) -> None:
        if not self._may_deliver(plugin_id):
            return
        image: bytes | None = None
        image_value = prepared["image_value"]
        if image_value == "camera":
            image = await self._camera_picture(plugin_id, prepared["printer_id"])
        elif isinstance(image_value, bytes):
            image = image_value
        self._route(plugin_id, prepared, image)

    def _deliver_sync(self, plugin_id: str, prepared: dict[str, Any]) -> None:
        if not self._may_deliver(plugin_id):
            return
        image: bytes | None = None
        image_value = prepared["image_value"]
        if image_value == "camera":
            log.info("[Notify] plugin %s: no event loop for a camera picture; "
                     "sending without a picture", plugin_id)
        elif isinstance(image_value, bytes):
            image = image_value
        self._route(plugin_id, prepared, image)

    def _route(self, plugin_id: str, prepared: dict[str, Any],
               image: bytes | None) -> None:
        if not self._may_deliver(plugin_id):
            return
        n = self._notification(plugin_id, prepared, image)
        try:
            notify.notify(n)
        except Exception as e:
            log.warning("[Notify] plugin %s delivery failed: %s: %s",
                        plugin_id, type(e).__name__, e)

    async def _camera_picture(self, plugin_id: str, printer_id: str) -> bytes | None:
        printer = state.printers.get(printer_id) if printer_id else None
        if printer is None:
            log.info("[Notify] plugin %s: no camera picture (printer %s is not there)",
                     plugin_id, printer_id or "-")
            return None
        if not getattr(printer, "camera_url", "") or not getattr(printer, "connected", False):
            log.info("[Notify] plugin %s: no camera picture (printer %s camera unavailable)",
                     plugin_id, printer_id)
            return None
        try:
            jpeg = await asyncio.wait_for(printer._camera_picture(), timeout=8.0)
        except Exception as e:
            log.info("[Notify] plugin %s: no camera picture for %s (%s: %s)",
                     plugin_id, printer_id, type(e).__name__, e)
            return None
        if not jpeg:
            log.info("[Notify] plugin %s: no camera picture for %s (camera returned nothing)",
                     plugin_id, printer_id)
            return None
        return jpeg
