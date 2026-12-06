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
import urllib.parse
import urllib.request
import uuid

import control
from persistence import DATA_DIR, _atomic_write

FIRE_TIMEOUT = 10.0   # seconds; a webhook target that hangs must not hang the UI
MAX_RESPONSE_BYTES = 8192   # only a power button's response body is read, and only this much

BUTTONS_FILE = DATA_DIR / "buttons.json"
_lock = threading.RLock()

# Power-button switch state, in memory only: "on"/"off" once known, absent
# until then. Shared by every browser; a restart starts unknown again (the
# real switch is the source of truth, and a stale file must not claim it).
_states: dict[str, str] = {}

# Response shapes real switches use: a state key (generic, Tasmota, Shelly),
# a boolean, or a bare on/off word. Home Assistant's webhook answers 200 with
# no usable body, which is why "unknown" is the normal path, not an error.
_STATE_WORDS = {"on": "on", "true": "on", "1": "on",
                "off": "off", "false": "off", "0": "off"}
_STATE_KEYS = ("state", "power", "on", "ison", "value")

MAX_GLOBAL_BUTTONS = 10
MAX_BUTTONS_PER_PRINTER = 3
MAX_POWER_BUTTONS_PER_PRINTER = 1
KINDS = ("webhook", "power")
MAX_LABEL = 40
MAX_URL = 500
MAX_BODY = 4096
MAX_TOKEN = 500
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


def _validate(label, url, method, body, when, kind, placement, token=None) -> dict:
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
    if token is not None:
        if not isinstance(token, str) or len(token) > MAX_TOKEN:
            raise ValueError(f"Token must be a string of up to {MAX_TOKEN} characters.")
        token = token.strip() or None
        if token and any(ch.isspace() or ord(ch) < 0x20 for ch in token):
            # A newline would split the Authorization header.
            raise ValueError("Token must not contain spaces or control characters.")
    # Exactly one placement: None = the sidebar menu (global, no printer
    # context), otherwise the one printer whose card shows the button.
    if placement is not None and (not isinstance(placement, str) or not placement):
        raise ValueError("placement must be one printer id, or empty for the menu.")
    if kind == "power" and placement is None:
        raise ValueError("A power button belongs to one printer; it cannot be global.")
    return {"label": clean, "url": url, "method": method, "body": body,
            "when": when, "kind": kind, "placement": placement, "token": token}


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
               when="any", kind="webhook", confirm=False, placement=None,
               token=None) -> dict:
    with _lock:
        existing = _load()
        clean = _validate(label, url, method, body, when, kind, placement, token)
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
                                  merged.get("placement"),
                                  merged.get("token"))
                _check_capacity(existing, clean["placement"], clean["kind"],
                                exclude_id=button_id)
                merged.update(clean)
                existing[i] = merged
                _save(existing)
                # A changed definition may point at a different switch.
                _states.pop(button_id, None)
                return merged
    return None


def remove_button(button_id: str) -> bool:
    with _lock:
        existing = _load()
        kept = [b for b in existing if b.get("id") != button_id]
        if len(kept) == len(existing):
            return False
        _save(kept)
        _states.pop(button_id, None)
        return True


def get_button(button_id: str) -> dict | None:
    with _lock:
        for b in _load():
            if b.get("id") == button_id:
                return b
    return None


def get_state(button_id: str) -> str | None:
    """The last known switch state of a power button ("on"/"off"), or None."""
    with _lock:
        return _states.get(button_id)


def _set_state(button_id: str, state: str) -> None:
    with _lock:
        _states[button_id] = state


def _normalize_state(value) -> str | None:
    """Map a response value to "on"/"off"; anything else is not a state."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (int, float)):
        if value == 1:
            return "on"
        if value == 0:
            return "off"
        return None
    if isinstance(value, str):
        return _STATE_WORDS.get(value.strip().lower())
    return None


def _state_from_dict(data: dict) -> str | None:
    lowered = {str(k).lower(): v for k, v in data.items()}
    for key in _STATE_KEYS:
        if key in lowered:
            state = _normalize_state(lowered[key])
            if state:
                return state
    return None


def _state_from_list(items, entity_id: str | None) -> str | None:
    """Home Assistant's action response: one state object per changed entity.
    Prefer the entity this button targeted; otherwise the first state found."""
    dicts = [item for item in items if isinstance(item, dict)]
    if entity_id:
        for item in dicts:
            if item.get("entity_id") == entity_id:
                state = _state_from_dict(item)
                if state:
                    return state
    for item in dicts:
        state = _state_from_dict(item)
        if state:
            return state
    return None


def _state_from_body(body: bytes, entity_id: str | None = None) -> str | None:
    """Read a switch state out of a webhook response, tolerating the shapes
    real targets use: JSON (a state key, a boolean, a bare string, or Home
    Assistant's list of changed state objects), form data, or a plain on/off
    word. None when the body says nothing about a state."""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    else:
        if isinstance(data, list):
            return _state_from_list(data, entity_id)
        if isinstance(data, dict):
            # The `?return_response` shape wraps the same list.
            changed = data.get("changed_states")
            if isinstance(changed, list):
                return _state_from_list(changed, entity_id)
            return _state_from_dict(data)
        return _normalize_state(data)
    if "=" in text:                     # form-encoded, e.g. "state=on"
        form = urllib.parse.parse_qs(text, keep_blank_values=True)
        for key in _STATE_KEYS:
            if key in form:
                state = _normalize_state(form[key][0])
                if state:
                    return state
        return None
    return _normalize_state(text)


def _empty_json_list(body: bytes) -> bool:
    """True for Home Assistant's `[]`: the action changed no state, so the
    switch already was where it was asked to go and must not be flipped."""
    text = body.decode("utf-8", "replace").strip()
    if not text.startswith("["):
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return isinstance(data, list) and not data


def _optimistic_state(button_id: str, printer) -> str:
    """No usable state in the response: flip the last known one. With none
    known, the printer's own connection is the best hint — a connected
    printer means its plug is on, so the press turned it off."""
    current = get_state(button_id)
    if current == "on":
        return "off"
    if current == "off":
        return "on"
    return "off" if printer is not None and getattr(printer, "connected", False) else "on"


def public_view(button: dict) -> dict:
    """What a client without settings.manage may see: label and behaviour,
    but not the URL/body/token — webhook addresses and API tokens are secrets."""
    return {k: v for k, v in button.items() if k not in ("url", "body", "token")}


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
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if button.get("token"):
        headers["Authorization"] = f"Bearer {button['token']}"
    is_power = button.get("kind") == "power"
    target = None
    if body:
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("entity_id"), str):
            target = parsed["entity_id"]
    try:
        req = urllib.request.Request(
            button["url"], data=body.encode() if body is not None else None,
            headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=FIRE_TIMEOUT) as resp:
            status = resp.status
            # Only a power button's answer is read: it may carry the switch
            # state. Everything else keeps the old behaviour (status only).
            payload = resp.read(MAX_RESPONSE_BYTES) if is_power else b""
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
    elif is_power:
        # The response is authoritative when it names a state; otherwise be
        # optimistic so the button is not blind. An empty changed-states list
        # means the action changed nothing, so the last known state stands.
        reported = _state_from_body(payload, target)
        if reported is None and _empty_json_list(payload):
            reported = get_state(button["id"])
        state = reported or _optimistic_state(button["id"], printer)
        _set_state(button["id"], state)
        res["state"] = state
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
