"""
One place every notification goes through.

Callers describe *what happened* (a Notification); this module decides
whether it should be sent (master switch, per-event setting, spam guard),
then hands it to every active channel on a worker thread so a slow or dead
service can never stall printer monitoring or the other channels.
"""

import concurrent.futures
import logging
import threading
import uuid
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import TypedDict

from . import notifiers, push
import state
from features import is_enabled
from .push import load_notif_settings

log = logging.getLogger(__name__)

#: Every plugin notification uses this event key and its own shared/user
#: preference key: `plugin.<plugin_id>.<template_id>`.
PLUGIN_EVENT_PREFIX = "plugin."

# event -> key in notification_settings.json that switches it on/off
EVENT_SETTING = {
    "print_started":   "started",
    "planned_start_cancelled": "started",   # a planned start (#313) that didn't happen
    "print_complete":  "finished",
    "print_cancelled": "finished",
    "print_paused":    "paused",
    "print_error":     "error",
    "printer_fault":   "error",
    "filament_runout": "filament_runout",
    "printer_offline": "offline",
    "printer_online":  "offline",
    "firmware_changed": "firmware",
    "nozzle_hot_idle": "nozzle_idle",
    "nozzle_cooled":   "nozzle_cooled",
    "bed_cooled":      "bed_cooled",
    "auto_power_off":  "auto_power_off",
    "nozzle_overheat": "nozzle_printing",
    "layer_reached":   "layer",
    "spool_low":       "spool_low",
    "spool_short":     "spool_low",     # too little for the print just started (#141)
    "service_due":     "service",
    "spaghetti":       "spaghetti",
    "request_new":     "requests",
}
# Events that may carry a camera picture (when their setting asks for one).
IMAGE_EVENTS = {"print_started", "print_complete", "print_cancelled", "print_paused",
                "print_error", "printer_fault", "filament_runout", "layer_reached", "spaghetti"}
# Never suppressed by the spam guard: each one is a distinct, important moment.
# print_started belongs here because it is one-shot per print (published only on
# the transition into a genuine new print), so a cancel-and-restart must announce
# the restart — the guard had been dropping it as if it were a condition re-firing.
# print_paused is one per pause segment too (a resume clears the reason, so the
# next pause publishes a new event): a second pause in one file — to drop in
# another insert — is exactly the moment the guard must not swallow.
ALWAYS_SEND = {"print_started", "planned_start_cancelled", "print_complete", "print_cancelled", "print_paused",
               "print_error", "printer_fault", "spaghetti", "test", "request_new"}
MIN_INTERVAL_S = 10 * 60

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="notify")
_last_sent: dict = {}
_lock = threading.Lock()


# ── message registry ─────────────────────────────────────────────────────────
# The only place prose exists for printer events. Templates are data: a
# future translation is a second dict plus a language selector, nothing
# else. {printer} is the printer's name; other fields are the event's data
# facts. Where the old inline prose had a fallback ("A print has started."
# when no filename), the entry is a small function — the literals inside it
# are still translatable strings.

def _reason_text(reason: dict) -> str:
    parts = []
    if reason.get("message"):
        parts.append(reason["message"])
    if reason.get("code") not in (None, ""):
        parts.append(f"(code {reason['code']})")
    if reason.get("action"):
        parts.append(reason["action"])
    return " ".join(parts)


class _Message(TypedDict):
    """One prose-registry entry: title is a format string, body either a
    format string or a callable of the event data."""
    title: str
    body: "str | Callable[[dict], str]"


MESSAGES: dict[str, _Message] = {
    "print_started":   {"title": "{printer} — Print started",
                        "body": lambda d: d.get("filename") or "A print has started."},
    "planned_start_cancelled": {"title": "{printer} — Planned print not started",
                                "body": lambda d: (f"{d['filename']}: " if d.get("filename") else "")
                                + (d.get("reason") or "The planned start was called off.")},
    "print_complete":  {"title": "{printer} — Print complete",
                        "body": lambda d: (f"{d['filename']} is done." if d.get("filename")
                                           else "Your print is complete.")},
    "print_cancelled": {"title": "{printer} — Print cancelled",
                        "body": lambda d: (f"{d['filename']} was cancelled." if d.get("filename")
                                           else "Your print was cancelled.")},
    "print_error":     {"title": "{printer} — Print error",
                        "body": lambda d: _reason_text(d.get("reason") or {}) or "The printer reported an error."},
    "print_paused":    {"title": "{printer} — Print paused",
                        "body": lambda d: _reason_text(d.get("reason") or {}) or "The print was paused."},
    "filament_runout": {"title": "{printer} — Filament ran out",
                        "body": lambda d: _reason_text(d.get("reason") or {}) or "Load filament and resume."},
    "printer_fault":   {"title": "{printer} — Printer fault",
                        "body": lambda d: _reason_text(d.get("reason") or {}) or "The printer reported a fault."},
    "printer_online":  {"title": "{printer} — Printer online",
                        "body": "The printer is connected again."},
    "printer_offline": {"title": "{printer} — Printer offline",
                        "body": "No contact with the printer for {minutes:g} minutes."},
    "nozzle_hot_idle": {"title": "{printer} — Nozzle hot",
                        "body": lambda d: f"Nozzle is {round(d['temp'])}°C while idle."},
    "nozzle_cooled":   {"title": "{printer} — Nozzle cooled down",
                        "body": lambda d: f"Nozzle is down to {round(d['temp'])}°C."},
    "bed_cooled":      {"title": "{printer} — Bed cooled down",
                        "body": lambda d: f"Bed is down to {round(d['temp'])}°C."},
    "auto_power_off":  {"title": "{printer} — Switched off after cooldown",
                        "body": lambda d: f"Nozzle cooled to {round(d['temp'])}°C; the plug was switched off."},
    "nozzle_overheat": {"title": "{printer} — Nozzle overheat",
                        "body": lambda d: f"Nozzle is {round(d['temp'])}°C during print."},
    # #148: a spool at or under the spool_low threshold while it prints, by
    # Spooler's estimate (Spoolman's own weight moves when the print ends).
    "spool_low":       {"title": "{printer} — Spool almost empty",
                        "body": lambda d: f"{d['name']} has about {d['remaining_g']} g left."},
    "spool_short":     {"title": "{printer} — Too little filament",
                        "body": lambda d: d.get("message") or "The spool has less left than this print needs."},
    "layer_reached":   {"title": "{printer} — Layer {target} reached",
                        "body": "Currently on layer {layer}."},
    "firmware_changed": {"title": "{printer} — Firmware changed",
                         "body": lambda d: (f"{d['from']} → {d['to']}."
                                            + (" It has not been tested with this version of Spooler."
                                               if d.get("tested") is False else ""))},
    "service_due":     {"title": "{printer} — Service due: {task}",
                        "body": "{since:g} {unit} since last time (every {interval} {unit})."},
    "spaghetti":       {"title": "{printer} — Possible print failure",
                        "body": "The detector thinks this print may be failing (spaghetti). Check the printer."},
}


def _render(event: str, printer_name: str, data: dict) -> tuple[str, str]:
    m = MESSAGES[event]
    fields = {"printer": printer_name, **data}
    title = m["title"].format(**fields)
    body = m["body"](data) if callable(m["body"]) else m["body"].format(**fields)
    return title, body


# ── bus subscriber: the notification channel reads the events ────────────────

def _details(event: str, data: dict) -> dict:
    """What receivers see as `details` (schema_version 1: fields may be added,
    never removed or renamed). The bus carries the whole reason dict as one
    fact, but the legacy flat keys stay at the top level — existing receivers
    read details["code"] — with the reason dict alongside as the richer form.
    A standalone fault has no "initiated_by" (there's no print to attribute)."""
    reason = data.get("reason")
    if not isinstance(reason, dict):
        return data
    details = {"category": reason.get("category"), "code": reason.get("code")}
    if event != "printer_fault":
        details["initiated_by"] = reason.get("initiated_by")
    return {**details, "reason": reason}


async def _on_event(payload: dict) -> None:
    event = payload["event"]
    if not is_enabled("notifications") or not is_event_on(event):
        return
    data = dict(payload["data"])
    pr = state.printers.get(payload["printer_id"])
    name = (((payload.get("printer") or {}).get("name")) or getattr(pr, "name", "")
            or payload["printer_id"])
    image = None
    if wants_image(event) and pr is not None:
        image = await pr._camera_picture()
    title, body = _render(event, name, data)
    notify(Notification(event, payload["printer_id"], title, body, image,
                        data.pop("priority", "default"), name, _details(event, data)))


def wire() -> None:
    """Subscribe the notification channel to every event it renders.
    Called from channels.wire() at startup."""
    for event in MESSAGES:
        state.subscribe(event, _on_event)


@dataclass
class Notification:
    event: str
    printer_id: str
    title: str
    body: str = ""
    image: bytes | None = None
    priority: str = "default"          # low | default | high | urgent
    printer_name: str = ""
    extra: dict = field(default_factory=dict)
    time: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    # One id per event (not per channel), so a receiver can spot the same event twice.
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    # Only users with this permission get it on their own devices/channels
    # (e.g. new print requests go to those who manage them). "" = anyone.
    audience: str = ""
    # Only this user's devices get it (notify_user). "" = everyone who wants it.
    only_user: str = ""
    # Plugin notifications (#144 §8): the producing plugin and its template id.
    plugin_id: str = ""
    template: str = ""


def setting_key(event: str) -> str | None:
    """The notification_settings.json/preference key for an event.

    Core events map through EVENT_SETTING; plugin events are their own key."""
    if event.startswith(PLUGIN_EVENT_PREFIX):
        return event
    return EVENT_SETTING.get(event)


def is_plugin_event(event: str) -> bool:
    return event.startswith(PLUGIN_EVENT_PREFIX)


def event_settings(event: str) -> dict:
    key = setting_key(event)
    return (load_notif_settings().get(key) or {}) if key else {}


def shared_on(event: str) -> bool:
    """Switched on in the shared settings, which drive the shared channels
    (ntfy, Telegram, Discord, webhook, MQTT) and devices of users without own choices."""
    return bool(event_settings(event).get("enabled"))


def key_wanted(key: str) -> bool:
    """Some recipient wants this setting key: the shared settings or any user's own choices."""
    return bool((load_notif_settings().get(key) or {}).get("enabled")) or push.any_user_wants(key)


def is_event_on(event: str) -> bool:
    """Cheap pre-check (before a camera picture is taken): master switch on and
    someone wants this event. Doesn't touch the spam guard."""
    key = setting_key(event)
    return is_enabled("notifications") and key is not None and key_wanted(key)


def _selected_channels(n: Notification, shared: dict | None = None) -> list:
    """The channels `notify()` would send `n` to, without queueing it."""
    if shared is None:
        shared = load_notif_settings()
    channels = notifiers.active_channels()
    if n.event != "test" and not _shared_on_with(n.event, shared):
        # Only some users' own choices want it: just their devices and channels.
        channels = [c for c in channels if c == "webpush"]
    if n.event != "test":
        channels = channels + _user_channels(n)
    return channels


def has_delivery_target(n: Notification) -> bool:
    """Whether at least one active channel and recipient would get `n`."""
    if not is_enabled("notifications"):
        return False
    key = setting_key(n.event)
    if not key or not key_wanted(key):
        return False
    shared = load_notif_settings()
    selected = _selected_channels(n, shared)
    if any(channel != "webpush" for channel in selected):
        return True
    return "webpush" in selected and push.has_matching_push(key, n.printer_id, shared)


def _shared_on_with(event: str, shared: dict) -> bool:
    key = setting_key(event)
    return bool((shared.get(key) or {}).get("enabled")) if key else False


def wants_image(event: str) -> bool:
    return event in IMAGE_EVENTS and bool(event_settings(event).get("image"))


def should_send(n: Notification) -> bool:
    if not is_enabled("notifications"):
        log.debug("[Notify] %s suppressed: notifications are off", n.event)
        return False
    if n.event != "test" and not is_event_on(n.event):
        log.debug("[Notify] %s suppressed: the event is switched off", n.event)
        return False
    if (n.event != "test" and not is_plugin_event(n.event)
            and n.event not in ALWAYS_SEND):
        key = (n.printer_id, n.event)
        now = time.monotonic()
        with _lock:
            last = _last_sent.get(key)
            if last is not None and now - last < MIN_INTERVAL_S:
                log.debug("[Notify] %s suppressed: last one %.0f s ago (guard %d s)",
                          n.event, now - last, MIN_INTERVAL_S)
                return False
            _last_sent[key] = now
    return True


def _deliver(n: Notification, channels: list) -> None:
    """`channels`: shared channel names, or (label, channel, settings lookup)
    for a user's own channel."""
    for ch in channels:
        label, name, get = ch if isinstance(ch, tuple) else (ch, ch, None)
        try:
            if get is None:
                notifiers.send(name, n)
            else:
                notifiers.send(name, n, get)
        except notifiers.NotifierError as e:
            log.warning(f"[Notify] {label} failed: {e}")
        except Exception as e:  # a bug in one channel must not hide the others
            log.warning(f"[Notify] {label} error: {type(e).__name__}")


def _user_channels(n: Notification) -> list:
    """Users' own channels that should get `n`: the user wants this event,
    may see the printer and is still allowed to have own channels."""
    from . import user_channels
    import users
    key = setting_key(n.event)
    shared = load_notif_settings()
    out = []
    for user in user_channels.users_with_channels():
        if not users.has_permission(user, user_channels.PERMISSION):
            continue
        if n.audience and not users.has_permission(user, n.audience):
            continue
        if not push._may_receive(user, key, n.printer_id, shared):
            continue
        out += [(f"{user}/{name}", name, get) for name, get in user_channels.active(user)]
    return out


def notify(n: Notification) -> bool:
    """Queue `n` for every active channel. Returns False when it was filtered
    out (or nothing is listening), True when it was handed to the worker."""
    if not should_send(n):
        return False
    channels = _selected_channels(n)
    if not channels:
        return False
    names = [c[0] if isinstance(c, tuple) else c for c in channels]
    log.info(f"[Notify] {n.event} ({n.printer_name or n.printer_id}) -> {', '.join(names)}")
    _executor.submit(_deliver, n, channels)
    return True


def notify_user(user: str, n: Notification) -> bool:
    """Send `n` to one user only: their own devices and own channels, whatever
    the shared event settings say (they asked for it, e.g. on a print request).
    Still nothing when notifications are switched off altogether."""
    from . import user_channels
    import users
    if not is_enabled("notifications") or not user:
        return False
    n.only_user = user
    channels: list = ["webpush"] if "webpush" in notifiers.active_channels() else []
    if users.has_permission(user, user_channels.PERMISSION):
        channels += [(f"{user}/{name}", name, get) for name, get in user_channels.active(user)]
    if not channels:
        return False
    log.info(f"[Notify] {n.event} -> {user}")
    _executor.submit(_deliver, n, channels)
    return True


def send_test(channel: str, get=None) -> None:
    """Send a test message through one channel right now (not queued), so the
    caller can report success or the readable failure. Ignores event settings."""
    n = Notification(event="test", printer_id="", title="Spooler — test notification",
                     body="If you can read this, this channel works.")
    notifiers.send(channel, n, get)


def reset_spam_guard() -> None:
    with _lock:
        _last_sent.clear()
