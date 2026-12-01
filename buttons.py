"""Admin-defined webhook buttons: validation, storage, firing, audit.

A button is a named HTTP request the UI can fire with one tap — for example a
Home Assistant webhook that toggles the smart plug powering a printer. Admins
configure buttons under Settings (settings.manage permission); who may *press*
them is the separate buttons.trigger permission.

Storage: DATA_DIR/buttons.json (0600), same pattern as users.json.
"""

import json
import threading
import urllib.error
import urllib.request
import uuid

import control
from persistence import DATA_DIR, _atomic_write

FIRE_TIMEOUT = 10.0   # seconds; a webhook target that hangs must not hang the UI

BUTTONS_FILE = DATA_DIR / "buttons.json"
_lock = threading.RLock()

MAX_GLOBAL_BUTTONS = 10
MAX_BUTTONS_PER_PRINTER = 3
MAX_POWER_BUTTONS_PER_PRINTER = 1
KINDS = ("webhook", "power")
MAX_LABEL = 40
MAX_URL = 500
MAX_BODY = 4096
ALLOWED_METHODS = ("GET", "POST")
METHODS_WITH_BODY = ("POST",)
WHEN_MODES = ("any", "idle")


def _load() -> list:
    try:
        data = json.loads(BUTTONS_FILE.read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(buttons: list) -> None:
    _atomic_write(BUTTONS_FILE, json.dumps(buttons, indent=2), mode=0o600)


def _validate(label, url, method, body, when, kind, placement) -> dict:
    """Validate one button definition; returns the cleaned fields.
    Raises ValueError with a user-facing message."""
    if not isinstance(label, str) or not (clean := label.strip()) or len(clean) > MAX_LABEL:
        raise ValueError(f"Label must be 1–{MAX_LABEL} characters.")
    parsed_ok = False
    if isinstance(url, str) and len(url) <= MAX_URL:
        lower = url.lower()
        parsed_ok = lower.startswith(("http://", "https://")) and len(url) > len("https://")
    if not parsed_ok:
        raise ValueError("URL must be an http(s) address.")
    if any(ch.isspace() or ord(ch) < 0x20 for ch in url):
        # http.client would raise InvalidURL at fire time, quoting the URL
        # (tokens included) into the log and the UI.
        raise ValueError("URL must not contain spaces or control characters.")
    if method not in ALLOWED_METHODS:
        raise ValueError("Method must be GET or POST.")
    if body is not None:
        if method not in METHODS_WITH_BODY:
            raise ValueError("A body is only allowed with POST.")
        if not isinstance(body, str) or len(body) > MAX_BODY:
            raise ValueError(f"Body must be a string of up to {MAX_BODY} characters.")
        try:
            json.loads(body)
        except ValueError:
            # fire_button sends the body as application/json; invalid JSON
            # makes the receiver (e.g. Home Assistant's webhook trigger) fail.
            raise ValueError("Body must be valid JSON.") from None
    if kind not in KINDS:
        raise ValueError("kind must be \"webhook\" or \"power\".")
    if when not in WHEN_MODES:
        raise ValueError("when must be \"any\" or \"idle\".")
    if when == "idle" and placement is None:
        raise ValueError("The idle guard needs a printer; a global button cannot use it.")
    # Exactly one placement: None = the sidebar menu (global, no printer
    # context), otherwise the one printer whose card shows the button.
    if placement is not None and (not isinstance(placement, str) or not placement):
        raise ValueError("placement must be one printer id, or empty for the menu.")
    if kind == "power" and placement is None:
        raise ValueError("A power button belongs to one printer; it cannot be global.")
    return {"label": clean, "url": url, "method": method, "body": body,
            "when": when, "kind": kind, "placement": placement}


def _check_capacity(existing: list, placement, kind: str,
                    exclude_id: str | None = None) -> None:
    """At most 10 global buttons and 3 webhook buttons per printer, plus one
    dedicated power button per printer. `exclude_id` keeps an update in place
    from counting against its own placement."""
    same = [b for b in existing
            if b.get("id") != exclude_id and b.get("placement") == placement]
    if kind == "power":
        powers = sum(1 for b in same if b.get("kind") == "power")
        if powers >= MAX_POWER_BUTTONS_PER_PRINTER:
            raise ValueError("This printer already has a power button.")
        return
    webhooks = sum(1 for b in same if b.get("kind", "webhook") == "webhook")
    if placement is None:
        if webhooks >= MAX_GLOBAL_BUTTONS:
            raise ValueError(f"At most {MAX_GLOBAL_BUTTONS} global buttons.")
    elif webhooks >= MAX_BUTTONS_PER_PRINTER:
        raise ValueError(f"At most {MAX_BUTTONS_PER_PRINTER} buttons per printer.")


def list_buttons() -> list:
    with _lock:
        return _load()


def add_button(label, url, *, method="POST", body=None,
               when="any", kind="webhook", confirm=False, placement=None) -> dict:
    with _lock:
        existing = _load()
        clean = _validate(label, url, method, body, when, kind, placement)
        _check_capacity(existing, clean["placement"], clean["kind"])
        button = {"id": uuid.uuid4().hex[:12], "confirm": bool(confirm), **clean}
        existing.append(button)
        _save(existing)
        return button


def update_button(button_id: str, **changes) -> dict | None:
    with _lock:
        existing = _load()
        for i, b in enumerate(existing):
            if b.get("id") == button_id:
                merged = {**b, **changes}
                clean = _validate(merged.get("label"), merged.get("url"),
                                  merged.get("method", "POST"), merged.get("body"),
                                  merged.get("when", "any"),
                                  merged.get("kind", "webhook"),
                                  merged.get("placement"))
                _check_capacity(existing, clean["placement"], clean["kind"],
                                exclude_id=button_id)
                merged.update(clean)
                existing[i] = merged
                _save(existing)
                return merged
    return None


def remove_button(button_id: str) -> bool:
    with _lock:
        existing = _load()
        kept = [b for b in existing if b.get("id") != button_id]
        if len(kept) == len(existing):
            return False
        _save(kept)
        return True


def get_button(button_id: str) -> dict | None:
    with _lock:
        for b in _load():
            if b.get("id") == button_id:
                return b
    return None


def public_view(button: dict) -> dict:
    """What a client without settings.manage may see: label and behaviour,
    but not the URL/body — webhook addresses can carry tokens."""
    return {k: v for k, v in button.items() if k not in ("url", "body")}


def fire_button(button: dict, printer, user: str = "") -> dict:
    """Send the button's webhook. Never raises; returns {ok, status?, error?}.

    Blocking (urllib) — callers on the event loop wrap this in an executor,
    the same way prusa.py and spaghetti.py do their HTTP.
    """
    # idle guard first: a power button must not cut a running print
    if button.get("when") == "idle":
        state = control.display_state(printer)
        if state in control.BUSY_STATES:
            res = {"ok": False, "error": f"The printer is busy ({state}) — "
                    f"\"{button.get('label')}\" only runs while idle."}
            _audit(user, printer, button, res)
            return res

    def done(res: dict) -> dict:
        _audit(user, printer, button, res)
        return res

    method = button.get("method", "POST")
    body = button.get("body")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    try:
        req = urllib.request.Request(
            button["url"], data=body.encode() if body is not None else None,
            headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=FIRE_TIMEOUT) as resp:
            status = resp.status
    except urllib.error.HTTPError as e:
        return done({"ok": False, "status": e.code,
                     "error": f"The target answered HTTP {e.code}"})
    except Exception as e:
        # Never echo the exception text: a malformed-URL error quotes the URL
        # (tokens included) into the log and the pressing client's result.
        reason = getattr(e, "reason", None)
        detail = (f"{type(e).__name__}: {reason}"
                  if isinstance(reason, OSError) and not isinstance(reason, ValueError)
                  else type(e).__name__)
        return done({"ok": False, "error": f"Could not reach the target ({detail})"})

    res = {"ok": 200 <= status < 300, "status": status}
    if not res["ok"]:
        res["error"] = f"The target answered HTTP {status}"
    return done(res)


def _audit(user: str, printer, button: dict, res: dict) -> None:
    """One control-log line per press. The URL is deliberately not logged —
    webhook addresses can carry tokens."""
    # printer is None for a global button fired from the menu; log_command
    # records that as an empty printer, not a fake one.
    result = f"HTTP {res['status']}" if res.get("ok") else res.get("error", "failed")
    control.log_command(user, printer, "webhook_button",
                        {"button": button.get("label"), "method": button.get("method", "POST")},
                        result)
