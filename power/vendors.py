"""Power-button vendor adapters: detect, list targets, read, toggle, turn off.

One seam for the plug machinery behind a power button. Home Assistant (REST),
Shelly Gen1 and Gen2 in the first cut; a custom URL/method/body button keeps
the generic path in buttons.py.

Blocking (urllib) — callers on the event loop wrap these in an executor, the
same way buttons.fire_button does. No new dependencies.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger(__name__)

TIMEOUT = 5.0                 # one request; a Detect press is at most three
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

# Detection order matters: Home Assistant answers /api/config, Shelly Gen2
# answers the RPC probe, Gen1 only the legacy /shelly.
PROBES = (
    ("home_assistant", "/api/config"),
    ("shelly_gen2", "/rpc/Shelly.GetDeviceInfo"),
    ("shelly_gen1", "/shelly"),
)

VENDORS = tuple(name for name, _ in PROBES)


class VendorError(Exception):
    """A user-facing failure: the message is shown to the admin as-is."""


@dataclass(frozen=True)
class Credentials:
    token: str | None = None       # Home Assistant long-lived access token
    username: str | None = None    # Shelly HTTP auth (basic or digest)
    password: str | None = None


def clean_base_url(value) -> str:
    """Normalise and check a base URL; raise a user-facing error otherwise."""
    if not isinstance(value, str) or not value.strip():
        raise VendorError("A base URL is required.")
    base = value.strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise VendorError("The base URL must start with http:// or https:// and name a host.")
    return base


def _opener(creds: Credentials):
    """urllib opener that answers a Shelly's basic or digest challenge.

    Only built for the vendor that uses these credentials: urllib would
    otherwise offer them to whatever answered, including Home Assistant."""
    if not creds.username or creds.password is None:
        return urllib.request.build_opener()
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, "", creds.username, creds.password)
    return urllib.request.build_opener(
        urllib.request.HTTPBasicAuthHandler(manager),
        urllib.request.HTTPDigestAuthHandler(manager),
    )


def _request(base: str, path: str, creds: Credentials, *,
             token: str | None = None, method: str = "GET",
             body: dict | None = None, auth: bool = False) -> tuple[int | None, object]:
    """One request; returns (status, decoded JSON or None). Never raises for
    an HTTP error or an unreachable host — callers decide what it means."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        opener = _opener(creds) if auth else urllib.request.build_opener()
        with opener.open(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES)
            status = resp.status
    except urllib.error.HTTPError as e:
        log.debug("[Power] %s %s -> HTTP %s", method, path, e.code)
        return e.code, None
    except Exception as e:
        # A TLS failure or a refused connection is the usual cause; the type
        # alone is enough and never echoes credentials.
        log.info("[Power] %s %s failed: %s", method, path, type(e).__name__)
        return None, None
    try:
        return status, json.loads(raw.decode("utf-8", "replace") or "null")
    except ValueError:
        return status, None


def _ok(status: int | None) -> bool:
    return status is not None and 200 <= status < 300


_STATE_WORDS = {"on": "on", "true": "on", "1": "on",
                "off": "off", "false": "off", "0": "off"}
# Keys a switch's state hides under, across the vendors and generic webhooks.
STATE_KEYS = ("state", "power", "on", "ison", "value")


def normalize_state(value) -> str | None:
    """Map a switch's on/off encoding to "on"/"off"; anything else is unknown."""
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


def detect(base_url, creds: Credentials | None = None) -> str | None:
    """Probe a base URL read-only and name the vendor, or None.

    GET-only: nothing is switched, and an unknown endpoint is a plain miss.
    """
    creds = creds or Credentials()
    base = clean_base_url(base_url)
    protected = []
    for vendor, path in PROBES:
        is_shelly = vendor.startswith("shelly")
        status, data = _request(base, path, creds,
                                token=None if is_shelly else creds.token,
                                auth=is_shelly)
        log.info("[Power] detect %s: probe %s -> %s", base, path, status)
        if _ok(status) and isinstance(data, dict):
            return vendor
        if status in (401, 403):
            # The endpoint exists but wants credentials. One such probe names
            # the vendor (Home Assistant's /api/config without a token); if
            # several do, the vendor is genuinely ambiguous and the admin picks.
            protected.append(vendor)
    if len(protected) == 1:
        return protected[0]
    return None


def _raise_for(status: int | None, vendor: str) -> None:
    """Turn a failed request into a user-facing error."""
    if status is None:
        raise VendorError("Could not reach the switch — check the base URL and that "
                          "the device is on.")
    if status in (401, 403):
        raise VendorError("The switch needs credentials — add a token (Home Assistant) "
                          "or a username and password (Shelly).")
    raise VendorError(f"The switch answered HTTP {status}.")


def list_targets(vendor: str, base_url, creds: Credentials | None = None) -> list[dict]:
    """The switches this vendor exposes, as [{"id", "name"}] for the UI."""
    creds = creds or Credentials()
    base = clean_base_url(base_url)
    if vendor == "home_assistant":
        status, data = _request(base, "/api/states", creds, token=creds.token)
        if not _ok(status):
            _raise_for(status, vendor)
        if not isinstance(data, list):
            raise VendorError("Home Assistant did not return a state list.")
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            entity_id = item.get("entity_id")
            if not isinstance(entity_id, str) or not entity_id.startswith("switch."):
                continue
            attrs = item.get("attributes")
            name = attrs.get("friendly_name") if isinstance(attrs, dict) else None
            out.append({"id": entity_id, "name": name if isinstance(name, str) and name else entity_id})
        return out

    if vendor == "shelly_gen2":
        status, data = _request(base, '/rpc/Shelly.GetComponents?include=["config"]',
                                creds, auth=True)
        if not _ok(status):
            _raise_for(status, vendor)
        components = data.get("components") if isinstance(data, dict) else None
        out = []
        for component in components if isinstance(components, list) else []:
            if not isinstance(component, dict):
                continue
            key = component.get("key")
            if not isinstance(key, str) or not key.startswith("switch:"):
                continue
            index = key.split(":", 1)[1]
            config = component.get("config")
            name = config.get("name") if isinstance(config, dict) else None
            out.append({"id": index,
                        "name": name if isinstance(name, str) and name else f"Switch {int(index) + 1}"})
        return out

    if vendor == "shelly_gen1":
        status, data = _request(base, "/status", creds, auth=True)
        if not _ok(status):
            _raise_for(status, vendor)
        relays = data.get("relays") if isinstance(data, dict) else None
        return [{"id": str(index), "name": f"Relay {index + 1}"}
                for index, _ in enumerate(relays if isinstance(relays, list) else [])]

    raise VendorError(f"Unknown power vendor: {vendor!r}.")


def state_from_dict(data: dict) -> str | None:
    """The first state key found in a dict of switch facts."""
    lowered = {str(k).lower(): v for k, v in data.items()}
    for key in STATE_KEYS:
        if key in lowered:
            state = normalize_state(lowered[key])
            if state:
                return state
    return None


def state_from_changed(data, entity_id: str | None = None) -> str | None:
    """Home Assistant's action response: one state object per changed entity,
    as a bare list or wrapped under changed_states. Prefer the targeted entity,
    otherwise the first state found. This is the one parser for that shape —
    a generic webhook button reads its response through it too."""
    items = data
    if isinstance(data, dict):
        changed = data.get("changed_states")
        items = changed if isinstance(changed, list) else [data]
    dicts = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    if entity_id:
        for item in dicts:
            if item.get("entity_id") == entity_id:
                state = state_from_dict(item)
                if state:
                    return state
    for item in dicts:
        state = state_from_dict(item)
        if state:
            return state
    return None


def _act(vendor: str, base_url, target: str, creds: Credentials, *, toggle: bool) -> dict:
    """Run the vendor's action; return {"state": "on"/"off"/None, "status"}."""
    base = clean_base_url(base_url)
    if vendor == "home_assistant":
        service = "toggle" if toggle else "turn_off"
        status, data = _request(base, f"/api/services/switch/{service}", creds,
                                token=creds.token, method="POST",
                                body={"entity_id": str(target)})
        if not _ok(status):
            _raise_for(status, vendor)
        return {"state": state_from_changed(data, str(target)), "status": status}

    if vendor in ("shelly_gen1", "shelly_gen2"):
        index = _channel_index(target)
        if index is None:
            raise VendorError("That Shelly channel is not a number.")
        if vendor == "shelly_gen2":
            path = (f"/rpc/Switch.Toggle?id={index}" if toggle
                    else f"/rpc/Switch.Set?id={index}&on=false")
        else:
            path = f"/relay/{index}?turn={'toggle' if toggle else 'off'}"
        status, data = _request(base, path, creds, auth=True)
        if not _ok(status):
            _raise_for(status, vendor)
        if not toggle:
            return {"state": "off", "status": status}
        if vendor == "shelly_gen2":
            # Switch.Toggle answers {"was_on": bool} — the new state is its inverse.
            was_on = data.get("was_on") if isinstance(data, dict) else None
            return {"state": None if not isinstance(was_on, bool)
                    else ("off" if was_on else "on"), "status": status}
        return {"state": normalize_state(data.get("ison")) if isinstance(data, dict) else None,
                "status": status}

    raise VendorError(f"Unknown power vendor: {vendor!r}.")


def toggle(vendor: str, base_url, target: str,
           creds: Credentials | None = None) -> dict:
    """Flip the switch (a manual press); returns {"state", "status"}."""
    return _act(vendor, base_url, target, creds or Credentials(), toggle=True)


def turn_off(vendor: str, base_url, target: str,
             creds: Credentials | None = None) -> dict:
    """Switch it off deterministically (idempotent) — what auto-off uses."""
    return _act(vendor, base_url, target, creds or Credentials(), toggle=False)


def _channel_index(target) -> int | None:
    try:
        return int(str(target))
    except (TypeError, ValueError):
        return None


def read_state(vendor: str, base_url, target: str,
               creds: Credentials | None = None) -> str | None:
    """The switch's current state ("on"/"off"), or None when it cannot be read.

    This is a poll, not a user action: an unreachable plug or an unhelpful
    body is "unknown", never an error the caller has to handle.
    """
    creds = creds or Credentials()
    base = clean_base_url(base_url)
    if vendor == "home_assistant":
        status, data = _request(base, f"/api/states/{urllib.parse.quote(str(target), safe='')}",
                                creds, token=creds.token)
        if not _ok(status) or not isinstance(data, dict):
            return None
        return normalize_state(data.get("state"))
    if vendor == "shelly_gen2":
        index = _channel_index(target)
        if index is None:
            return None
        status, data = _request(base, f"/rpc/Switch.GetStatus?id={index}", creds, auth=True)
        if not _ok(status) or not isinstance(data, dict):
            return None
        return normalize_state(data.get("output"))
    if vendor == "shelly_gen1":
        index = _channel_index(target)
        if index is None:
            return None
        status, data = _request(base, "/status", creds, auth=True)
        relays = data.get("relays") if _ok(status) and isinstance(data, dict) else None
        if not isinstance(relays, list) or index >= len(relays) or not isinstance(relays[index], dict):
            return None
        return normalize_state(relays[index].get("ison"))
    raise VendorError(f"Unknown power vendor: {vendor!r}.")

