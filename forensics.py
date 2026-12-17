"""Forensics: bounded evidence capture for debugging, support and reverse engineering.

Two layers:
- an always-on, redacted in-memory ring of significant events (the recent timeline);
- explicit capture sessions that also record raw wire frames (both directions) when requested.

A session exports as a small, self-describing zip bundle: manifest, timeline NDJSON,
optional raw NDJSON and the user's notes. Raw frames are local-only in normal bundles
(``include_raw=False`` strips them); a full local bundle includes them.

Nothing here is sent anywhere, and recording must never break a printer or request path.
"""

from __future__ import annotations

import collections
import copy
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any

import diagnostics
import state
from persistence import DATA_DIR, _atomic_write, current_version

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BUNDLE_VERSION = 1
RECENT_LIMIT = 2000
SESSION_LIMIT = 20000
SESSION_BYTE_LIMIT = 16 * 1024 * 1024     # per active session, raw + decoded + records
MAX_ACTIVE_SESSIONS = 2
MAX_ACTIVE_RAW_SESSIONS = 1
MAX_PAYLOAD_STR = 4000
MAX_WIRE_STR = 64 * 1024
FORENSICS_DIR = DATA_DIR / "forensics"
_SESSION_ID_RE = re.compile(r"^[0-9a-f]{12}$")

_SENSITIVE_KEY_WORDS = (
    "password", "passwd", "access_code", "token", "secret", "api_key", "apikey",
    "authorization", "cookie", "webhook", "serial", "mainboard", "hostname",
)
_SENSITIVE_KEYS = {"ip", "mac", "url", "address", "ssid"}

_EVENTS = frozenset({
    "print_started", "print_paused", "print_complete", "print_cancelled", "print_error",
    "print_ended", "filament_runout", "printer_online", "printer_offline",
    "spool_low", "spool_short", "nozzle_cooled", "bed_cooled", "startup_complete",
    "tray_map_changed",
})

_lock = threading.RLock()
_recent: collections.deque[dict] = collections.deque(maxlen=RECENT_LIMIT)
_seq = 0
_sessions: dict[str, dict[str, Any]] = {}


class ForensicsError(ValueError):
    """An invalid forensics request (unknown session, etc.)."""


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, UTC).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _is_sensitive_key(key: str) -> bool:
    low = str(key).lower().replace("-", "_")
    if low in _SENSITIVE_KEYS:
        return True
    return any(word in low for word in _SENSITIVE_KEY_WORDS)


def _known_secrets(include_printer_names: bool = False) -> list[str]:
    """Sensitive values to scrub. Printer names stay readable locally (a printer
    called CC2 must not replace every CC2 in a filename); the redacted share
    bundle adds names back in at export time."""
    secrets = set()
    for p in list(state.printers.values()):
        values = [p.ip, p.access_code, p.mainboard_id]
        if include_printer_names:
            values.append(p.name)
        for v in values:
            if v and len(str(v)) >= 3:
                secrets.add(str(v))
        for k, v in (p.attrs or {}).items():
            if isinstance(v, str) and v and len(v) >= 3 and any(
                    s in k.lower() for s in ("serial", "mainboard", "hostname", "mac", "uuid", "sn")):
                secrets.add(v)
    return sorted(secrets, key=len, reverse=True)


def _printer_name_secrets() -> list[str]:
    return sorted({str(p.name) for p in state.printers.values() if p.name and len(str(p.name)) >= 3},
                  key=len, reverse=True)


def _redact_value(value: Any, secrets: list[str], depth: int = 0) -> Any:
    if depth > 6:
        return "<truncated>"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _is_sensitive_key(str(k)):
                out[str(k)] = "<redacted>"
            else:
                out[str(k)] = _redact_value(v, secrets, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact_value(v, secrets, depth + 1) for v in value[:500]]
    if isinstance(value, str):
        text = value[:MAX_PAYLOAD_STR]
        return diagnostics.redact(text, secrets)
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return diagnostics.redact(str(value)[:MAX_PAYLOAD_STR], secrets)


def _clean_payload(payload: Any | None) -> dict:
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        payload = {"value": payload}
    try:
        secrets = _known_secrets()
    except Exception:
        secrets = []
    return _redact_value(payload, secrets)


def _clean_decoded(decoded: Any) -> Any:
    """Keep decoded wire payloads JSON-safe, bounded and redacted."""
    try:
        secrets = _known_secrets()
    except Exception:
        secrets = []

    def walk(v: Any, depth: int = 0) -> Any:
        if depth > 8:
            return "<truncated>"
        if isinstance(v, dict):
            return {str(k): ("<redacted>" if _is_sensitive_key(str(k)) else walk(x, depth + 1))
                    for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [walk(x, depth + 1) for x in v[:500]]
        if isinstance(v, str):
            if len(v) > MAX_PAYLOAD_STR:
                return f"{diagnostics.redact(v[:MAX_PAYLOAD_STR], secrets)}…<truncated {len(v)} chars>"
            return diagnostics.redact(v, secrets)
        if isinstance(v, (bytes, bytearray)):
            return f"<{len(v)} bytes>"
        if v is None or isinstance(v, (bool, int, float)):
            return v
        return diagnostics.redact(str(v)[:MAX_PAYLOAD_STR], secrets)

    return walk(decoded)


def _as_text(raw: Any, limit: int = MAX_WIRE_STR) -> str:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    if len(text) > limit:
        return text[:limit] + f"…<truncated {len(text)} chars>"
    return text


def _session_matches(session: dict, rec: dict) -> bool:
    meta = session["meta"]
    if rec.get("kind") in ("tx", "rx") and not meta.get("raw"):
        return False
    target = meta.get("printer_id")
    if target is None:
        return True
    return rec.get("printer_id") in (None, target)


def _record_bytes(rec: dict) -> int:
    try:
        return len(json.dumps(rec, sort_keys=True, separators=(",", ":"), default=str))
    except Exception:
        return len(str(rec))


def _append_session(session: dict, rec: dict) -> None:
    recs = session["records"]
    size = _record_bytes(rec)
    if len(recs) >= recs.maxlen or session["bytes"] + size > SESSION_BYTE_LIMIT:
        session["dropped"] += 1
        session["meta"]["truncated"] = True
        return
    session["bytes"] += size
    recs.append(copy.deepcopy(rec))


def _append_record(subsystem: str, kind: str, name: str, payload: Any | None, *,
                   printer_id: str | None = None, print_id: str | None = None,
                   correlation_id: str | None = None, wire_raw: str | None = None) -> dict:
    global _seq
    payload_clean = _clean_payload(payload)
    with _lock:
        _seq += 1
        now = time.time()
        rec = {
            "v": SCHEMA_VERSION,
            "seq": _seq,
            "ts": round(now, 6),
            "time": _iso(now),
            "subsystem": str(subsystem),
            "kind": str(kind),
            "name": str(name),
            "printer_id": str(printer_id) if printer_id else None,
            "print_id": str(print_id) if print_id else None,
            "correlation_id": str(correlation_id) if correlation_id is not None else None,
            "payload": payload_clean,
        }
        if wire_raw is not None:
            rec["raw"] = wire_raw
        if kind not in ("tx", "rx"):
            _recent.append(copy.deepcopy(rec))
        for session in list(_sessions.values()):
            if _session_matches(session, rec):
                _append_session(session, rec)
        return rec


def record(subsystem: str, kind: str, name: str, payload: Any | None = None, *,
           printer_id: str | None = None, print_id: str | None = None,
           correlation_id: str | None = None) -> dict:
    """Record one timeline event (redacted, bounded, never raises)."""
    try:
        return _append_record(subsystem, kind, name, payload, printer_id=printer_id,
                              print_id=print_id, correlation_id=correlation_id)
    except Exception as e:                 # recording must never break the caller
        log.debug("[Forensics] record failed: %s", e)
        return {}


def record_wire(printer_id: str, transport: str, direction: str, raw: Any, *,
                decoded: Any = None, method: int | str | None = None,
                correlation_id: str | None = None, print_id: str | None = None) -> dict | None:
    """Record one wire frame when a raw session is active for this printer."""
    try:
        pid = str(printer_id) if printer_id else None
        with _lock:
            raw_sessions = [s for s in _sessions.values()
                            if s["meta"].get("raw")
                            and (s["meta"].get("printer_id") is None
                                 or s["meta"].get("printer_id") == pid)]
            if not raw_sessions:
                return None
            raw_text = _as_text(raw)
            payload = {
                "transport": str(transport),
                "direction": str(direction),
                "method": method,
                "decoded": _clean_decoded(decoded),
            }
            return _append_record(f"wire.{transport}", str(direction), str(method or "frame"),
                                  payload, printer_id=pid, print_id=print_id,
                                  correlation_id=str(correlation_id) if correlation_id is not None else None,
                                  wire_raw=raw_text)
    except Exception as e:
        log.debug("[Forensics] wire record failed: %s", e)
        return None


def recent(limit: int | None = None, printer_id: str | None = None) -> list[dict]:
    """The kept recent timeline, oldest first (optionally one printer + global)."""
    with _lock:
        items = [copy.deepcopy(r) for r in _recent]
    if printer_id is not None:
        items = [r for r in items if r.get("printer_id") in (None, printer_id)]
    return items[-limit:] if limit else items


# ── Capture sessions ──────────────────────────────────────────────────────────

def _public_meta(meta: dict, record_count: int | None = None, dropped: int | None = None) -> dict:
    out = copy.deepcopy(meta)
    if record_count is not None:
        out["record_count"] = record_count
    if dropped is not None:
        out["dropped"] = dropped
    return out


def start_session(*, note: str = "", printer_id: str | None = None, raw: bool = False,
                  pre_roll: bool = True) -> dict:
    sid = uuid.uuid4().hex[:12]
    now = time.time()
    meta: dict[str, Any] = {
        "id": sid,
        "status": "active",
        "started_at": _iso(now),
        "started_at_ts": round(now, 6),
        "ended_at": None,
        "note": str(note or "")[:2000],
        "printer_id": str(printer_id) if printer_id else None,
        "raw": bool(raw),
        "pre_roll": bool(pre_roll),
    }
    session: dict[str, Any] = {"meta": meta, "records": collections.deque(maxlen=SESSION_LIMIT),
                               "dropped": 0, "bytes": 0}
    with _lock:
        if len(_sessions) >= MAX_ACTIVE_SESSIONS:
            raise ForensicsError(f"at most {MAX_ACTIVE_SESSIONS} capture sessions can be active")
        if raw and sum(1 for s in _sessions.values() if s["meta"].get("raw")) >= MAX_ACTIVE_RAW_SESSIONS:
            raise ForensicsError("a raw capture session is already active; stop it first")
        if pre_roll:
            for r in _recent:
                if _session_matches(session, r):
                    _append_session(session, copy.deepcopy(r))
        _sessions[sid] = session
    record("forensics", "event", "session_started",
           {"note": meta["note"], "raw": meta["raw"], "pre_roll": meta["pre_roll"]},
           printer_id=meta["printer_id"])
    with _lock:
        return _public_meta(session["meta"], len(session["records"]), session["dropped"])


def _session_dir() -> None:
    FORENSICS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(FORENSICS_DIR, 0o700)
    except OSError:
        pass


def _valid_session_id(sid: str) -> bool:
    return isinstance(sid, str) and bool(_SESSION_ID_RE.fullmatch(sid))


def _meta_path(sid: str):
    if not _valid_session_id(sid):
        raise ForensicsError(f"invalid session id {sid!r}")
    return FORENSICS_DIR / f"{sid}.meta.json"


def _ndjson_path(sid: str):
    if not _valid_session_id(sid):
        raise ForensicsError(f"invalid session id {sid!r}")
    return FORENSICS_DIR / f"{sid}.ndjson"


def _write_session(meta: dict, records: list[dict]) -> None:
    _session_dir()
    _atomic_write(_meta_path(meta["id"]), json.dumps(meta, indent=2, sort_keys=True), mode=0o600)
    lines = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records)
    _atomic_write(_ndjson_path(meta["id"]), lines, mode=0o600)


def stop_session(session_id: str) -> dict:
    with _lock:
        session = _sessions.pop(session_id, None)
        if session is None:
            raise ForensicsError(f"no active session {session_id!r}")
        meta = copy.deepcopy(session["meta"])
        now = time.time()
        meta["status"] = "stopped"
        meta["ended_at"] = _iso(now)
        meta["ended_at_ts"] = round(now, 6)
        records = list(session["records"])
        dropped = session["dropped"]
        meta["record_count"] = len(records)
        meta["dropped"] = dropped
        _write_session(meta, records)
    record("forensics", "event", "session_stopped", {"session_id": session_id, "records": len(records)},
           printer_id=meta.get("printer_id"))
    return meta


def active_sessions() -> list[dict]:
    with _lock:
        return [_public_meta(s["meta"], len(s["records"]), s["dropped"])
                for s in _sessions.values()]


def _read_session(session_id: str) -> tuple[dict, list[dict]]:
    if not _valid_session_id(session_id):
        raise ForensicsError(f"no session {session_id!r}")
    meta_file = _meta_path(session_id)
    data_file = _ndjson_path(session_id)
    if not meta_file.exists() or not data_file.exists():
        raise ForensicsError(f"no session {session_id!r}")
    meta = json.loads(meta_file.read_text())
    records = [json.loads(line) for line in data_file.read_text().splitlines() if line.strip()]
    return meta, records


def list_sessions() -> list[dict]:
    """Stopped sessions on disk plus active ones, newest first."""
    out: dict[str, dict] = {}
    if FORENSICS_DIR.exists():
        for f in FORENSICS_DIR.glob("*.meta.json"):
            try:
                meta = json.loads(f.read_text())
                out[meta["id"]] = meta
            except Exception:
                continue
    for meta in active_sessions():
        out[meta["id"]] = meta
    return sorted(out.values(), key=lambda m: m.get("started_at_ts") or 0, reverse=True)


def delete_session(session_id: str) -> bool:
    """Delete a stopped session (and any active one). Returns False if unknown."""
    if not _valid_session_id(session_id):
        return False
    removed = False
    with _lock:
        if _sessions.pop(session_id, None) is not None:
            removed = True
    for path in (_meta_path(session_id), _ndjson_path(session_id)):
        try:
            path.unlink()
            removed = True
        except FileNotFoundError:
            pass
    return removed


def reset() -> None:
    """Forget all in-memory forensics state (tests; never on a live run)."""
    global _seq
    with _lock:
        _recent.clear()
        _sessions.clear()
        _seq = 0


# ── Export ────────────────────────────────────────────────────────────────────

def _devices(printer_ids: set[str] | None = None) -> list[dict]:
    out = []
    try:
        for pid, p in list(state.printers.items()):
            if printer_ids is not None and pid not in printer_ids:
                continue
            out.append({"printer_id": pid, **diagnostics.printer_summary(p)})
    except Exception:
        pass
    return out


def _filter_records(records: list[dict], printer_ids: set[str] | None) -> list[dict]:
    if printer_ids is None:
        return records
    return [r for r in records if r.get("printer_id") in (None, *printer_ids)]


def export_bundle(session_id: str | None = None, *, include_raw: bool = False,
                  printer_ids: set[str] | None = None) -> bytes:
    """Build the zip evidence bundle for a session, or the recent timeline if None."""
    meta: dict[str, Any]
    records: list[dict]
    if session_id is None:
        meta = {
            "id": "recent",
            "status": "recent",
            "started_at": _iso(),
            "started_at_ts": round(time.time(), 6),
            "ended_at": _iso(),
            "note": "Recent timeline (always-on ring)",
            "printer_id": None,
            "raw": False,
            "pre_roll": True,
        }
        records = recent()
        records = _filter_records(records, printer_ids)
    else:
        if not _valid_session_id(session_id):
            raise ForensicsError(f"no session {session_id!r}")
        with _lock:
            active = _sessions.get(session_id)
            if active is not None:
                meta = copy.deepcopy(active["meta"])
                records = [copy.deepcopy(r) for r in active["records"]]
                meta["record_count"] = len(records)
                meta["dropped"] = active["dropped"]
            else:
                meta, records = _read_session(session_id)
        if printer_ids is not None and meta.get("printer_id") not in (None, *printer_ids):
            raise ForensicsError(f"no session {session_id!r}")
        records = _filter_records(records, printer_ids)

    raw_records = [r for r in records if r.get("raw") is not None]
    name_secrets = [] if include_raw else _printer_name_secrets()
    if not include_raw:
        records = [_redact_value(r, name_secrets) for r in records] if name_secrets else records
    timeline = []
    for r in records:
        copy_r = copy.deepcopy(r)
        if not include_raw:
            copy_r.pop("raw", None)
        timeline.append(copy_r)
    has_raw = bool(include_raw and raw_records)

    manifest_meta = _redact_value(meta, name_secrets) if name_secrets else meta
    manifest: dict[str, Any] = {
        "bundle_version": BUNDLE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "exported_at": _iso(),
        "spooler_version": current_version(),
        "session": manifest_meta,
        "record_count": len(records),
        "wire_count": len(raw_records),
        "include_raw": has_raw,
        "devices": _devices(None if printer_ids is None else printer_ids),
    }
    timeline_bytes = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n"
                             for r in timeline).encode()
    checksums = {"timeline.ndjson": hashlib.sha256(timeline_bytes).hexdigest()}
    raw_bytes = b""
    if has_raw:
        raw_bytes = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n"
                            for r in raw_records).encode()
        checksums["raw.ndjson"] = hashlib.sha256(raw_bytes).hexdigest()
    manifest["checksums"] = checksums
    note_text = str(meta.get("note") or "(none)").strip()
    if name_secrets:
        note_text = diagnostics.redact(note_text, name_secrets)
    notes = [
        "# Forensics notes",
        "",
        f"Session: {meta.get('id')}",
        f"Started: {meta.get('started_at')}",
        f"Ended: {meta.get('ended_at') or '(still active)'}",
        f"Printer: {meta.get('printer_id') or 'all'}",
        f"Raw frames: {'included' if has_raw else 'not included' }",
        "",
        "## Note",
        "",
        note_text,
        "",
        "Generated locally by Spooler. Review before sharing publicly; raw frames can contain",
        "printer identifiers, and notes may contain private paths or names.",
        "",
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        z.writestr("timeline.ndjson", timeline_bytes)
        z.writestr("notes.md", "\n".join(notes))
        if has_raw:
            z.writestr("raw.ndjson", raw_bytes)
    return buf.getvalue()


# ── Bus wiring ────────────────────────────────────────────────────────────────

async def _on_event(payload: dict[str, Any]) -> None:
    event = str(payload.get("event") or "?")
    raw_data = payload.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    pid = payload.get("printer_id")
    prid = data.get("print_id")
    record("event", "lifecycle", event, payload,
           printer_id=str(pid) if pid else None,
           print_id=str(prid) if prid else None)


def wire() -> None:
    """Subscribe the lifecycle events to the timeline; called from channels.wire()."""
    for event in _EVENTS:
        state.subscribe(event, _on_event)
