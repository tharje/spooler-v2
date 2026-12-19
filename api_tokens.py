"""
API keys for other programs that talk to Spooler's external API
(/api/external/v1/...). They are separate from the browser login: a key can
only reach that API, never the rest of Spooler, and is stored only as a hash,
so a copy of the data folder doesn't reveal working keys. The key itself is
shown exactly once, when it is created (or rotated, with the old key expiring
after a 24-hour overlap).

A key grants scopes, and a scope is a permission key (`users.PERMISSIONS`), the
same vocabulary a role uses (#185). The four names a key can still be made with
are aliases for sets of them; a key made before 3.0 stores the name and is read
expanded, one made since stores the keys.
"""

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from datetime import datetime

import persistence
from persistence import _atomic_write
import visibility

#: The names a key can be created with, and the permission keys each one grants.
#: `write` keeps `print.request` because the 2.x API promised a write key could
#: ask for prints ("scope `requests` or `write`") and #186 keeps that surface.
ALIASES: dict[str, tuple[str, ...]] = {
    "read": ("view",),
    "write": ("view", "history.edit", "print.request"),
    "upload": ("print.queue",),
    "requests": ("print.request",),
    # The Moonraker/OrcaSlicer key (#287) stores this name with the 2.5 line;
    # expanding it here keeps a key made on dev working after dev merges into v3.
    "print.start": ("print.queue", "print.start"),
}
SCOPES = tuple(ALIASES)
MAX_TOKENS = 20
MAX_NAME_LEN = 60
KEY_PREFIX = "spl_"
ROTATION_GRACE_S = 24 * 3600

_log = logging.getLogger(__name__)

_lock = threading.Lock()
_last_used_flush: dict = {}       # token id -> monotonic time of the last write to disk
FLUSH_EVERY_S = 60

# Failed attempts per client address: 10 in 5 minutes locks that address out.
_failures: dict = {}
MAX_FAILURES = 10
FAILURE_WINDOW_S = 300


def _file():
    return persistence.DATA_DIR / "api_tokens.json"


def _load() -> list:
    try:
        data = json.loads(_file().read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(tokens: list) -> None:
    _atomic_write(_file(), json.dumps(tokens, indent=2), mode=0o600)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _printer_scope(value):
    """Normalise the printer set frozen onto a key: "*" or a list of ids."""
    if value is None:
        raise ValueError('printers must be "*" or a list of printer ids.')
    return visibility.clean_printers(value)


def _now() -> float:
    return time.time()


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(epoch))


def _utc(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _expired(record: dict) -> bool:
    """Whether a key has passed its expiry time. A malformed stored expiry
    fails closed (treated as expired); no expiry means it stays valid. Old
    records stored a naive local time; that is read in the local zone."""
    value = record.get("expires_at")
    if value is None:
        return False
    try:
        ends = datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return True
    return ends <= _now()


def _active(tokens: list) -> list:
    return [t for t in tokens if not _expired(t)]


def _load_active() -> list:
    """Load the keys and delete any whose expiry has passed (holds `_lock`)."""
    tokens = _load()
    active = _active(tokens)
    if len(active) != len(tokens):
        _save(active)
    return active


def _clean_name(name) -> str:
    return " ".join((name or "").split())[:MAX_NAME_LEN]


def _check_limit(tokens: list) -> None:
    if len(tokens) >= MAX_TOKENS:
        raise ValueError(f"At most {MAX_TOKENS} keys; revoke one you no longer use.")


def _new_record(name: str, scopes, printers=None, owner=None) -> tuple[str, dict]:
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    record = {
        "id": secrets.token_hex(4),
        "name": name,
        "owner": (str(owner).strip() or None) if owner is not None else None,
        "scopes": list(scopes),
        "hash": _hash(key),
        "hint": key[:len(KEY_PREFIX) + 4] + "…",
        "created": _iso(_now()),
        "last_used": None,
        "expires_at": None,
    }
    if printers is not None:
        record["printers"] = _printer_scope(printers)
    return key, record


def create(name: str, scope: str, printers=None, owner=None) -> tuple[str, dict]:
    """Make a key. Returns (the key, shown once, and its public record).

    `owner` is the user who created the key; prints queued through it are
    attributed to that user and labelled via the key's name. `printers` is the
    set of printers the key may see: "*" for all of them, a list of ids for a
    restricted creator, or None to leave the key unrestricted (the behaviour
    of keys made before the field existed)."""
    name = _clean_name(name)
    if not name:
        raise ValueError("Give the key a name, e.g. the program that will use it.")
    if scope not in ALIASES:
        raise ValueError(f"Scope must be one of: {', '.join(ALIASES)}.")
    with _lock:
        tokens = _load_active()
        _check_limit(tokens)
        key, record = _new_record(name, ALIASES[scope], printers=printers, owner=owner)
        tokens.append(record)
        _save(tokens)
    return key, _public(record)


def rotate(token_id: str, grace_s: int = ROTATION_GRACE_S, *,
           owner: str | None = None) -> tuple[str, dict, dict] | None:
    """Replace one key. Returns (new key, new public record, old public record)
    or None when the key is not there. The old key keeps working until its
    `expires_at` (now + `grace_s`, 24 h by default), so a client can swap.
    A key that is already expiring is refused rather than given a fresh day.
    The replacement keeps the key's creator; `owner` fills it in only for an
    old key that has none recorded."""
    with _lock:
        tokens = _load_active()
        old = next((t for t in tokens if t.get("id") == token_id), None)
        if old is None:
            return None
        if old.get("expires_at") is not None:
            raise ValueError("This key is already being replaced.")
        _check_limit(tokens)
        old["expires_at"] = _utc(_now() + grace_s)
        name = _clean_name(old.get("name")) or "key"
        key, record = _new_record(name, scopes_of(old), printers=old.get("printers"),
                                  owner=old.get("owner") or owner)
        tokens.append(record)
        _save(tokens)
    return key, _public(record), _public(old)


def scopes_of(record: dict) -> tuple[str, ...]:
    """The permission keys a key grants: the set it stores, or the name it was
    made with expanded. A key from before 3.0 is read, never rewritten."""
    stored = record.get("scopes")
    if isinstance(stored, (list, tuple)):
        return tuple(str(s) for s in stored)
    name = record.get("scope")
    if name in ALIASES:
        return ALIASES[name]
    _log.warning("API key %s has an unknown scope %r; it opens nothing",
                 record.get("id", "?"), name)
    return ()


def has_scope(record: dict, scope: str) -> bool:
    """Whether a key (its public record) grants one permission key."""
    return scope in scopes_of(record)


def covers(record: dict, printer_id: str) -> bool:
    """Whether a key may see this printer: its printer set holds it, or the key
    is unrestricted ("*", or made before keys recorded a set). A malformed set
    covers nothing."""
    return visibility.PrinterScope.from_stored(record.get("printers")).allows_printer(printer_id)


def _scope_name(scopes: tuple[str, ...]) -> str:
    """The name to show for a key's scopes: the alias when they are exactly one
    of the four, otherwise the keys themselves."""
    for name, expanded in ALIASES.items():
        if set(scopes) == set(expanded):
            return name
    return ", ".join(scopes)


def attribution(record: dict) -> tuple[str | None, str | None]:
    """(owner, via) for a print or job sent through this key. Keys made before
    keys recorded their creator keep the old '<name> (slicer)' owner and no via."""
    owner = record.get("owner")
    name = str(record.get("name") or "").strip()
    if owner:
        return str(owner), (name or None)
    return (f"{name} (slicer)" if name else None), None


def _public(record: dict) -> dict:
    scopes = scopes_of(record)
    expiry = record.get("expires_at")
    out = {k: record.get(k) for k in
           ("id", "name", "owner", "printers", "hint", "created", "last_used")}
    out["owner"] = out.get("owner") or None
    out["scope"] = _scope_name(scopes)
    out["scopes"] = list(scopes)
    out["expires_at"] = expiry or None
    return out


def list_tokens() -> list:
    with _lock:
        return [_public(t) for t in _load_active()]


def get_token(token_id: str) -> dict | None:
    """The public record of one active key, or None."""
    with _lock:
        for token in _load_active():
            if token.get("id") == token_id:
                return _public(token)
    return None


def revoke(token_id: str) -> bool:
    with _lock:
        tokens = _load_active()
        kept = [t for t in tokens if t.get("id") != token_id]
        if len(kept) == len(tokens):
            return False
        _save(kept)
        return True


def verify(key: str) -> dict | None:
    """The public record of the key's owner, or None. Compares against every
    stored hash in constant time per hash, so timing says nothing about which
    keys exist."""
    if not isinstance(key, str) or not key.startswith(KEY_PREFIX) or len(key) > 200:
        return None
    digest = _hash(key)
    with _lock:
        found = None
        for t in _load_active():
            if hmac.compare_digest(t.get("hash", ""), digest):
                found = t
    if found is None:
        return None
    _touch(found["id"])
    return _public(found)


def _touch(token_id: str) -> None:
    now = time.monotonic()
    if now - _last_used_flush.get(token_id, -1e9) < FLUSH_EVERY_S:
        return
    _last_used_flush[token_id] = now
    with _lock:
        tokens = _load()
        for t in tokens:
            if t.get("id") == token_id:
                t["last_used"] = _iso(time.time())
        _save(tokens)


# ── brute-force guard ───────────────────────────────────────────────────────

def is_blocked(client: str) -> bool:
    count, since = _failures.get(client, (0, 0.0))
    if time.monotonic() - since > FAILURE_WINDOW_S:
        _failures.pop(client, None)
        return False
    return count >= MAX_FAILURES


def record_failure(client: str) -> None:
    now = time.monotonic()
    count, since = _failures.get(client, (0, now))
    if now - since > FAILURE_WINDOW_S:
        count, since = 0, now
    _failures[client] = (count + 1, since)


def reset_failures() -> None:
    _failures.clear()
    _last_used_flush.clear()
