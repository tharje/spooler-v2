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
import power_vendors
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
# The parsers live in power_vendors: one implementation for the vendor calls
# and for a generic webhook's answer.

MAX_GLOBAL_BUTTONS = 10
MAX_BUTTONS_PER_PRINTER = 3
MAX_POWER_BUTTONS_PER_PRINTER = 1
KINDS = ("webhook", "power")
VENDOR_CHOICES = ("custom", *power_vendors.VENDORS)
MAX_LABEL = 40
MAX_URL = 500
MAX_BODY = 4096
MAX_TOKEN = 500
AUTO_OFF_DEFAULT_MIN = 5
AUTO_OFF_MIN = 1
AUTO_OFF_MAX = 240
MAX_TARGET = 200
MAX_USERNAME = 200
MAX_PASSWORD = 500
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


def _validate(label, url, method, body, when, kind, placement, token=None,
              vendor="custom", base_url=None, target=None,
              username=None, password=None, auto_off=False,
              auto_off_delay_min=None) -> dict:
    """Validate one button definition; returns the cleaned fields.
    Raises ValueError with a user-facing message."""
    if not isinstance(label, str) or not (clean := label.strip()) or len(clean) > MAX_LABEL:
        raise ValueError(f"Label must be 1–{MAX_LABEL} characters.")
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

    vendor = vendor if isinstance(vendor, str) and vendor else "custom"
    vendor = vendor.strip().lower()
    if vendor not in VENDOR_CHOICES:
        raise ValueError(f"Unknown vendor: {vendor!r}.")

    token = _clean_secret(token, MAX_TOKEN, "Token")
    username = _clean_secret(username, MAX_USERNAME, "Username")
    password = _clean_secret(password, MAX_PASSWORD, "Password")
    if password is not None and username is None:
        raise ValueError("A password needs a username.")

    if vendor != "custom":
        # A built-in vendor derives URL, method and body from its own protocol;
        # the generic fields are cleared so a stale one cannot be fired.
        if kind != "power":
            raise ValueError("A vendor switch belongs to a power button.")
        try:
            base = power_vendors.clean_base_url(base_url)
        except power_vendors.VendorError as e:
            raise ValueError(str(e)) from None
        if not isinstance(target, str) or not (target := target.strip()) or len(target) > MAX_TARGET:
            raise ValueError("Pick a switch on this device (the target).")
        # Keep exactly the credentials this vendor uses. A stale secret from
        # another vendor is dead weight in the file and in every admin payload,
        # and the HTTP layer could still offer it to the wrong host.
        if vendor.startswith("shelly"):
            token = None                      # Shelly: username/password
        else:
            username = password = None        # Home Assistant: bearer token
        auto_off = bool(auto_off)
        delay = _auto_off_delay(auto_off_delay_min) if auto_off else None
        return {"label": clean, "url": None, "method": None, "body": None,
                "when": when, "kind": kind, "placement": placement,
                "vendor": vendor, "base_url": base, "target": target,
                "token": token, "username": username, "password": password,
                "auto_off": auto_off, "auto_off_delay_min": delay}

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
    if auto_off:
        raise ValueError("Auto power-off needs a power button on a built-in vendor "
                         "(Home Assistant or Shelly).")
    return {"label": clean, "url": url, "method": method, "body": body,
            "when": when, "kind": kind, "placement": placement, "token": token,
            "vendor": "custom", "base_url": None, "target": None,
            "username": None, "password": None,
            "auto_off": False, "auto_off_delay_min": None}


def _auto_off_delay(value) -> int:
    """Minutes to wait after the nozzle is cool; bounded so a typo cannot park
    the switch-off for a week."""
    if value in (None, ""):
        return AUTO_OFF_DEFAULT_MIN
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Auto-off delay must be a whole number of minutes "
                         f"({AUTO_OFF_MIN}–{AUTO_OFF_MAX}).") from None
    if not AUTO_OFF_MIN <= minutes <= AUTO_OFF_MAX:
        raise ValueError(f"Auto-off delay must be {AUTO_OFF_MIN}–{AUTO_OFF_MAX} minutes.")
    return minutes


def _clean_secret(value, limit: int, name: str) -> str | None:
    """Trim a credential; reject control characters (a newline would split a
    header) and absurd lengths. Empty means "not set"."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{name} must be a string of up to {limit} characters.")
    value = value.strip() or None
    if value and any(ch.isspace() or ord(ch) < 0x20 for ch in value):
        raise ValueError(f"{name} must not contain spaces or control characters.")
    return value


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
               token=None, vendor="custom", base_url=None, target=None,
               username=None, password=None, auto_off=False,
               auto_off_delay_min=None) -> dict:
    with _lock:
        existing = _load()
        clean = _validate(label, url, method, body, when, kind, placement, token,
                          vendor, base_url, target, username, password,
                          auto_off, auto_off_delay_min)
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
                                  merged.get("token"),
                                  merged.get("vendor", "custom"),
                                  merged.get("base_url"), merged.get("target"),
                                  merged.get("username"), merged.get("password"),
                                  merged.get("auto_off", False),
                                  merged.get("auto_off_delay_min"))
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


def set_state(button_id: str, state: str | None) -> None:
    """Record a switch state learned outside a press — a read at save time."""
    if state:
        _set_state(button_id, state)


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
            return power_vendors.state_from_changed(data, entity_id)
        if isinstance(data, dict):
            # The `?return_response` shape wraps the same list.
            changed = data.get("changed_states")
            if isinstance(changed, list):
                return power_vendors.state_from_changed(changed, entity_id)
            return power_vendors.state_from_dict(data)
        return power_vendors.normalize_state(data)
    if "=" in text:                     # form-encoded, e.g. "state=on"
        form = urllib.parse.parse_qs(text, keep_blank_values=True)
        for key in power_vendors.STATE_KEYS:
            if key in form:
                state = power_vendors.normalize_state(form[key][0])
                if state:
                    return state
        return None
    return power_vendors.normalize_state(text)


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


def credentials_for(button: dict) -> power_vendors.Credentials:
    """The credentials a vendor button was saved with."""
    return power_vendors.Credentials(token=button.get("token"),
                                     username=button.get("username"),
                                     password=button.get("password"))


def _fire_vendor(button: dict, printer) -> dict:
    """Press a vendor power button. The adapter does the toggle; a state it
    does not report is read back before falling back to the optimistic guess."""
    vendor = str(button.get("vendor") or "")
    base_url = button.get("base_url")
    target = str(button.get("target") or "")
    creds = credentials_for(button)
    try:
        res = power_vendors.toggle(vendor, base_url, target, creds)
    except power_vendors.VendorError as e:
        return {"ok": False, "error": str(e)}
    state = res.get("state")
    if state is None:
        try:
            state = power_vendors.read_state(vendor, base_url, target, creds)
        except power_vendors.VendorError:
            state = None
    if state is None:
        state = _optimistic_state(button["id"], printer)
    _set_state(button["id"], state)
    return {"ok": True, "status": res.get("status"), "state": state}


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
    but not the URL/body/token — webhook addresses and API tokens are secrets.
    A vendor button's base URL, target and credentials are hidden the same way:
    the address is infrastructure and the credentials are secrets."""
    hidden = ("url", "body", "token", "base_url", "target", "username", "password")
    return {k: v for k, v in button.items() if k not in hidden}


def fire_button(button: dict, printer, user: str = "") -> dict:
    """Send the button's webhook. Never raises; returns {ok, status?, error?}.

    Blocking (urllib) — callers on the event loop wrap this in an executor,
    the same way prusa.py and spaghetti.py do their HTTP.
    """
    # A power button must not cut a running print (busy covers preparing,
    # printing, pausing, paused and stopping). Switching the plug on while the
    # printer is offline stays allowed.
    is_power = button.get("kind") == "power"
    if printer is not None and (is_power or button.get("when") == "idle"):
        state = control.display_state(printer)
        if state in control.BUSY_STATES:
            if is_power:
                res = {"ok": False,
                       "error": f"The printer is busy ({state}) — stop the print "
                                f"before switching the power off."}
            else:
                res = {"ok": False, "error": f"The printer is busy ({state}) — "
                        f"\"{button.get('label')}\" only runs while idle."}
            _audit(user, printer, button, res)
            return res

    def done(res: dict) -> dict:
        _audit(user, printer, button, res)
        return res

    if button.get("vendor", "custom") != "custom":
        # A built-in vendor owns the request shape; the adapter does the work.
        return done(_fire_vendor(button, printer))

    method = button.get("method", "POST")
    body = button.get("body")
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if button.get("token"):
        headers["Authorization"] = f"Bearer {button['token']}"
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
    detail = {"button": button.get("label")}
    if button.get("vendor", "custom") == "custom":
        detail["method"] = button.get("method", "POST")
    else:
        detail["vendor"] = button.get("vendor")
    control.log_command(user, printer, "webhook_button", detail, result)


def convert_to_home_assistant(button: dict) -> dict:
    """Turn a Home-Assistant-shaped custom button into a vendor button.

    Only the unambiguous case: a `.../api/services/switch/<action>` URL and a
    JSON body naming a switch entity. Anything else is refused, so a webhook
    that merely mentions a switch is not rewritten behind the user's back."""
    parsed = urllib.parse.urlparse(button.get("url") or "")
    if "/api/services/switch/" not in parsed.path:
        raise ValueError("This button does not call a Home Assistant switch service.")
    try:
        body = json.loads(button.get("body") or "")
    except ValueError:
        body = None
    target = body.get("entity_id") if isinstance(body, dict) else None
    if not isinstance(target, str) or not target.strip().startswith("switch."):
        raise ValueError("This button does not name a Home Assistant switch entity.")
    converted = update_button(button["id"], vendor="home_assistant",
                              base_url=f"{parsed.scheme}://{parsed.netloc}",
                              target=target.strip())
    if converted is None:
        raise ValueError("Unknown button.")
    return converted
