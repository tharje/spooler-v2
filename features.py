"""
Feature flag registry — toggle non-core functionality on/off, enforced on
the server (not just hidden in the UI).

Only features that actually exist in the codebase today are registered here:
camera, spoolman, notifications, notify_webpush. The project's roadmap
sketches a much larger eventual list (print snapshots, maintenance
reminders, failure detection, Home Assistant, a job queue, ...), but none of
that code exists yet — those belong to later tasks, which should register
their own Feature entries here when they're actually built, rather than this
module pre-declaring switches for functionality that isn't there to switch.

Core functionality is never gated here: login, printer connection/discovery,
status display (including pause/error reason), print control (start/pause/
resume/stop), the file browser, and the settings page itself always work
regardless of feature state.
"""

import functools
import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass

from persistence import DATA_DIR, _atomic_write

log = logging.getLogger(__name__)

FEATURES_FILE = DATA_DIR / "features.json"
_lock = threading.Lock()


@dataclass(frozen=True)
class Feature:
    key: str
    name: str
    description: str
    default: bool
    requires: tuple = ()          # other feature keys that must be on first
    requires_config: tuple = ()   # config keys that must be set (see config.py)
    risky: bool = False           # UI should confirm before turning this on
    # Can act on the printers (heat, move, ...) or hand out access to them: only
    # allowed while login is on, since without it anyone on the network could.
    requires_auth: bool = False


FEATURES: dict = {
    "camera": Feature(
        key="camera", name="Camera", default=True,
        description="Live camera feed on each printer card.",
    ),
    "backup": Feature(
        key="backup", name="Backup & restore", default=True,
        description="Manual backup/restore and automatic daily + pre-upgrade backups.",
    ),
    "spoolman": Feature(
        key="spoolman", name="Spoolman integration", default=True,
        description="Filament spool inventory, tray linking, and automatic deduction after each print.",
    ),
    "canvas_autolink": Feature(
        key="canvas_autolink", name="Canvas auto-link", default=False,
        description="When you scan a tag or set a Canvas slot on the printer, link the Spoolman "
                    "spool with that material and a close color. When it can't tell which spool "
                    "it is, the slot asks. CC2 only for now.",
        requires=("spoolman",),
    ),
    "file_upload": Feature(
        key="file_upload", name="File upload", default=True,
        description="Upload G-code from the browser to a printer (CC1, Moonraker, PrusaLink).",
    ),
    "job_queue": Feature(
        key="job_queue", name="Print queue", default=False, requires=("file_upload",),
        requires_auth=True,
        description="Queue up g-code files with requirements (printer type/material); a free, matching printer "
                    "picks up a job, but it is never uploaded or started without you confirming the plate is clear.",
    ),
    "print_requests": Feature(
        key="print_requests", name="Print requests", default=False, requires_auth=True,
        description="Let people ask for prints with a link or a model file (give them the Family role). "
                    "New requests land in the print queue's Inbox, where you approve or decline them and add their g-code; "
                    "the person who asked can follow their request until it's printed.",
    ),
    "report_problem": Feature(
        key="report_problem", name="Report problem", default=True,
        description="Footer button that builds a redacted diagnostics report and opens a prefilled GitHub issue.",
    ),
    "statistics": Feature(
        key="statistics", name="Statistics", default=True,
        description="Stats & history page: statistics, every past print with its picture and details, reference numbers, and CSV export.",
    ),
    "advanced_control": Feature(
        key="advanced_control", name="Advanced control", default=False,
        risky=True, requires_auth=True,
        description="Set temperatures and fan speeds, move and home the axes from a panel on each printer card. "
                    "You control the printer directly: changes happen immediately. Only for printers that support it.",
    ),
    "webhook_buttons": Feature(
        key="webhook_buttons", name="Webhook buttons", default=True,
        requires_auth=True,
        description="Admin-defined buttons on printer cards and in the menu that send an HTTP request when "
                    "pressed — for example a Home Assistant webhook that toggles the smart plug powering a printer.",
    ),
    "print_snapshot": Feature(
        key="print_snapshot", name="Print pictures", default=True,
        description="Take a camera picture when a print ends and keep it with the print in the history.",
        requires=("camera",),
    ),
    "service_log": Feature(
        key="service_log", name="Service logbook", default=True,
        description="Keep a log of service done on each printer and get reminders after a set number of print hours.",
    ),
    "spaghetti_detection": Feature(
        key="spaghetti_detection", name="Spaghetti detection", default=False,
        description="Watch running prints through the camera with an Obico detector you run yourself, and send a notification with a picture if a print looks like it is failing. Set up under Integrations.",
        requires=("camera",),
    ),
    "dataset_collection": Feature(
        key="dataset_collection", name="Picture collection", default=False,
        description="Save a camera picture every 30 seconds during prints to a folder you choose under Integrations, with a note on how each print ended. Meant for building failure-detection data (a Centauri-specific detector is being considered); nothing is sent anywhere, and sharing pictures is always your choice.",
        requires=("camera",),
    ),
    "update_check": Feature(
        key="update_check", name="New version notice", default=False,
        description="Check GitHub once a day whether a newer Spooler release exists and show a small notice in the footer. No data about you or your printers is sent.",
    ),
    "slicer_upload": Feature(
        key="slicer_upload", name="Upload from slicer", default=False, requires=("job_queue",),
        requires_auth=True, risky=True,
        description="Send files from OrcaSlicer, Elegoo Slicer, PrusaSlicer and other slicers straight into the print queue: "
                    "add Spooler there as an OctoPrint printer (Host Type Octo/Klipper, URL ending in /octoprint) with an "
                    "upload key from Settings → API access. Sent files wait in the queue's Inbox until you sort them.",
    ),
    "external_api": Feature(
        key="external_api", name="External API", default=False,
        description="Let other programs read the print history, pictures and statistics, and change reference numbers, using an API key (create keys under Settings → API access).",
        risky=True,
    ),
    "notifications": Feature(
        key="notifications", name="Notifications", default=True,
        description="Master switch for all print notifications.",
    ),
    "notify_webpush": Feature(
        key="notify_webpush", name="Web push notifications", default=True,
        description="Browser push notifications.",
        requires=("notifications",),
    ),
    "notify_ntfy": Feature(
        key="notify_ntfy", name="ntfy notifications", default=True,
        description="Send notifications to an ntfy topic (ntfy.sh or your own server).",
        requires=("notifications",), requires_config=("ntfy.topic",),
    ),
    "notify_telegram": Feature(
        key="notify_telegram", name="Telegram notifications", default=True,
        description="Send notifications to a Telegram chat through your own bot.",
        requires=("notifications",), requires_config=("telegram.token", "telegram.chat_id"),
    ),
    "telegram_commands": Feature(
        key="telegram_commands", name="Telegram commands", default=False,
        description="Ask the Telegram bot for /status or a /picture of a printer from the chat set up under "
                    "Notifications → Telegram. Only that chat is answered, and the commands only read: "
                    "nothing can control a printer from Telegram.",
        requires_config=("telegram.token", "telegram.chat_id"),
    ),
    "notify_discord": Feature(
        key="notify_discord", name="Discord notifications", default=True,
        description="Send notifications to a Discord channel through a webhook.",
        requires=("notifications",), requires_config=("discord.webhook",),
    ),
    "notify_webhook": Feature(
        key="notify_webhook", name="Webhook notifications", default=True,
        description="POST every notification as JSON to an address you choose.",
        requires=("notifications",), requires_config=("webhook.url",),
    ),
    "notify_mqtt": Feature(
        key="notify_mqtt", name="MQTT notifications", default=True,
        description="Publish every notification as JSON to a topic on your MQTT broker "
                    "(spooler/notification), so automations on your broker can act on it.",
        requires=("notifications", "mqtt_integration"), requires_config=("mqtt.url",),
    ),
    "mqtt_integration": Feature(
        key="mqtt_integration", name="MQTT integration", default=True,
        description="Publish printer status, camera and notifications to your own MQTT broker — "
                    "one topic set per printer, readable by any MQTT consumer, with optional Home "
                    "Assistant discovery. Spooler stays the only client on each printer's own "
                    "connection. Broker address under Integrations.",
        requires_config=("mqtt.url",),
    ),
}

# A force-disabled feature can never be turned on, by anyone, until the
# environment variable itself changes (which needs a restart) -- this is an
# operator-level override, not a user setting.
_FORCE_DISABLED = {
    k.strip() for k in os.getenv("SPOOLER_FORCE_DISABLE", "").split(",") if k.strip()
}

_on_change_callbacks: dict = {}  # key -> list[callable(bool)]


class FeatureError(Exception):
    pass


def _load_overrides() -> dict:
    try:
        return json.loads(FEATURES_FILE.read_text())
    except Exception:
        return {}


def is_force_disabled(key: str) -> bool:
    return key in _FORCE_DISABLED


AUTH_LOCK_REASON = ("Requires login. This can't be used while login is switched off "
                    "(AUTH_ENABLED=false), because anyone on the network could use it.")


def _auth_on() -> bool:
    import auth     # read at call time: AUTH_ENABLED is the live setting, not a snapshot
    return bool(auth.AUTH_ENABLED)


def auth_locked(key: str) -> bool:
    """True when `key` needs login but login is off."""
    return key in FEATURES and FEATURES[key].requires_auth and not _auth_on()


def _requires_satisfied(key: str, overrides: dict) -> bool:
    feat = FEATURES[key]
    return all(_effective_enabled(r, overrides) for r in feat.requires)


def _effective_enabled(key: str, overrides: dict) -> bool:
    if key not in FEATURES:
        return False
    if is_force_disabled(key) or auth_locked(key):
        return False
    stored = overrides.get(key)
    enabled = stored if stored is not None else FEATURES[key].default
    if enabled and not _requires_satisfied(key, overrides):
        return False
    return enabled


def is_enabled(key: str) -> bool:
    if key not in FEATURES:
        raise FeatureError(f"Unknown feature: {key!r}")
    return _effective_enabled(key, _load_overrides())


def _dependents_of(key: str) -> list:
    return [k for k, f in FEATURES.items() if key in f.requires]


def set_enabled(key: str, value: bool) -> list:
    """Turn a feature on or off. Returns the list of other feature keys that
    were cascaded off as a side effect (empty if none). Raises FeatureError
    if the key is unknown, force-disabled, or being turned on while a
    required feature is off.
    """
    if key not in FEATURES:
        raise FeatureError(f"Unknown feature: {key!r}")
    if is_force_disabled(key):
        raise FeatureError(f"{key!r} is locked off by SPOOLER_FORCE_DISABLE.")
    if value and auth_locked(key):
        raise FeatureError(f"{FEATURES[key].name}: {AUTH_LOCK_REASON}")

    with _lock:
        overrides = _load_overrides()

        if value and not _requires_satisfied(key, overrides):
            missing = [r for r in FEATURES[key].requires if not _effective_enabled(r, overrides)]
            raise FeatureError(f"Cannot enable {key!r}: requires {missing} to be enabled first.")

        cascaded = []
        overrides[key] = value
        if not value:
            # Turning a feature off must also turn off anything that depends
            # on it, recursively, so the UI never shows an "enabled" switch
            # for a feature whose prerequisite just vanished.
            queue = [key]
            while queue:
                current = queue.pop()
                for dependent in _dependents_of(current):
                    if overrides.get(dependent, FEATURES[dependent].default):
                        overrides[dependent] = False
                        cascaded.append(dependent)
                        queue.append(dependent)

        _atomic_write(FEATURES_FILE, json.dumps(overrides, indent=2))

    for changed_key in [key, *cascaded]:
        for cb in _on_change_callbacks.get(changed_key, []):
            try:
                cb(is_enabled(changed_key))
            except Exception as e:
                log.warning(f"[Features] on_change callback for {changed_key!r} failed: {e}")

    return cascaded


def on_change(key: str, callback) -> Callable[[], None]:
    """Register a callback(enabled: bool) invoked whenever `key`'s effective
    state changes via set_enabled() (including cascaded changes). Lets a
    background job start/stop immediately instead of needing a restart --
    nothing currently registered here has such a job, but the registry pattern
    is ready for the first feature that does (e.g. a future MQTT connection).
    Returns a remover, so the registrant (e.g. channels.wire) can take its
    listener back when re-wired."""
    _on_change_callbacks.setdefault(key, []).append(callback)

    def remove() -> None:
        callbacks = _on_change_callbacks.get(key, [])
        if callback in callbacks:
            callbacks.remove(callback)

    return remove


def requires_feature(key: str):
    """Decorator for SPHandler (http_handler.py) methods: reject with 403
    {"error": "feature_disabled", "feature": key} when the feature is off,
    otherwise call through unchanged. The handler instance's own _json()
    helper is used for the rejection response."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            if not is_enabled(key):
                self._json({"error": "feature_disabled", "feature": key}, 403)
                return
            return fn(self, *args, **kwargs)
        # introspectable for tests
        wrapper._feature_gate = key  # type: ignore[attr-defined]
        return wrapper
    return decorator


def describe_all() -> list:
    """Everything the /api/features endpoint and the settings UI need."""
    import config  # local: config.py must stay importable without this module
    overrides = _load_overrides()
    out = []
    for key, feat in FEATURES.items():
        out.append({
            "key": key,
            "name": feat.name,
            "description": feat.description,
            "enabled": _effective_enabled(key, overrides),
            "locked": is_force_disabled(key) or auth_locked(key),
            "lock_reason": (AUTH_LOCK_REASON if auth_locked(key)
                            else "Locked off by server configuration" if is_force_disabled(key) else None),
            "missing": any(not config.get(k) for k in feat.requires_config),
            "risky": feat.risky,
            "requires": list(feat.requires),
        })
    return out
