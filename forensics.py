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

import asyncio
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
import unicodedata
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any

import diagnostics
import project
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

# Opt-in diagnostic captures (#371): small, allowlisted records tied to an open issue.
CAPTURE_MAX_BYTES = 64 * 1024
CAPTURE_TOTAL_BYTES = 2 * 1024 * 1024
CAPTURE_KEEP_DAYS = 30
CAPTURE_MAX_ACTIVE_PROBES = 5
CAPTURE_RATE_WINDOW_S = 10 * 60        # fallback when no print_id is known
_CAPTURE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_STATUS_RING_LIMIT = 6
_PROBES_CAPTURE_FIELDS = {
    "eta_jump": (
        "layer", "elapsed_s", "remaining_s", "previous_remaining_s", "delta_s",
        "eta_remaining_s", "eta_pace", "time_map",
    ),
    "pause_unknown": (
        "print_status_state", "machine_status_status", "machine_status_sub_status",
        "exception_status", "error_code", "recent_status",
    ),
}
PROBES: dict[str, dict[str, Any]] = {
    "eta_jump": {
        "id": "eta_jump",
        "issue": 372,
        "issue_url": f"{project.REPO_URL}/issues/372",
        "description": "The card's estimated time left jumped sharply during a print.",
        "trigger": "remaining-time figure changes by 300 s or more during a print",
        "fields": list(_PROBES_CAPTURE_FIELDS["eta_jump"]),
        "max_bytes": CAPTURE_MAX_BYTES,
    },
    "pause_unknown": {
        "id": "pause_unknown",
        "issue": 373,
        "issue_url": f"{project.REPO_URL}/issues/373",
        "description": "A print paused without a known reason from the printer or the file.",
        "trigger": "a print pauses with no reason (unknown pause)",
        "fields": list(_PROBES_CAPTURE_FIELDS["pause_unknown"]),
        "max_bytes": CAPTURE_MAX_BYTES,
    },
}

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
_status_ring: dict[str, collections.deque] = {}
_captures_on: bool | None = None
_capture_seen: dict[tuple[str, str, str], float] = {}
_capture_tasks: set[asyncio.Task] = set()


class ForensicsError(ValueError):
    """An invalid forensics request (unknown session, etc.)."""


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, UTC).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


_FILENAME_LABEL_MAX = 48


def _filename_label(text: object) -> str:
    """A filename-safe piece of a capture's label, or '' when there is none."""
    raw = str(text or "")
    ascii_text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    label = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    if len(label) > _FILENAME_LABEL_MAX:
        label = label[:_FILENAME_LABEL_MAX].rstrip("-")
    return label


def _download_stamp(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, UTC).strftime("%Y%m%d-%H%M%S")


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
    global _seq, _captures_on
    with _lock:
        _recent.clear()
        _sessions.clear()
        _status_ring.clear()
        _capture_seen.clear()
        _seq = 0
    _captures_on = None
    try:
        _captures_enabled_file().unlink()
    except FileNotFoundError:
        pass
    if FORENSICS_DIR.exists():
        for path in _capture_dir().glob("*.json"):
            try:
                path.unlink()
            except OSError:
                pass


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
    return export_bundle_with_name(session_id, include_raw=include_raw,
                                   printer_ids=printer_ids)[1]


def export_bundle_with_name(session_id: str | None = None, *, include_raw: bool = False,
                            printer_ids: set[str] | None = None,
                            now: float | None = None) -> tuple[str, bytes]:
    """Build the zip evidence bundle and its download filename."""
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
    stamp = _download_stamp(now)
    if session_id is None:
        name = f"spooler-forensics-timeline-{stamp}.zip"
    else:
        mode = "full" if include_raw else "share"
        note_for_name = str(meta.get("note") or "")
        if name_secrets:
            note_for_name = diagnostics.redact(note_for_name, name_secrets)
        parts = ["spooler-forensics", mode, stamp, _filename_label(note_for_name), session_id]
        name = "-".join(p for p in parts if p) + ".zip"
    return name, buf.getvalue()


# ── Diagnostic captures (#371) ───────────────────────────────────────────────

def _capture_dir():
    return FORENSICS_DIR / "captures"


def _captures_enabled_file():
    return FORENSICS_DIR / "captures_enabled"


def capture_probes() -> list[dict]:
    """Public metadata for every code-defined probe (copies, safe to return)."""
    out = []
    for probe in PROBES.values():
        out.append({
            "id": probe["id"],
            "issue": probe["issue"],
            "issue_url": probe["issue_url"],
            "description": probe["description"],
            "trigger": probe["trigger"],
            "fields": list(probe["fields"]),
            "max_bytes": probe["max_bytes"],
        })
    return out


def captures_enabled() -> bool:
    global _captures_on
    if _captures_on is None:
        try:
            _captures_on = _captures_enabled_file().read_text().strip() == "1"
        except OSError:
            _captures_on = False
    return _captures_on


def set_captures_enabled(enabled: bool) -> bool:
    global _captures_on
    _session_dir()
    path = _captures_enabled_file()
    try:
        if enabled:
            _atomic_write(path, "1\n", mode=0o600)
        else:
            path.unlink(missing_ok=True)
    except OSError as e:
        raise ForensicsError(f"could not save diagnostic capture setting: {e}") from e
    _captures_on = bool(enabled)
    with _lock:
        if not enabled:
            _status_ring.clear()
            _capture_seen.clear()
    record("forensics", "decision", "diagnostic_captures",
           {"enabled": bool(enabled)})
    return bool(enabled)


def _valid_capture_id(cid: str) -> bool:
    return isinstance(cid, str) and bool(_CAPTURE_ID_RE.fullmatch(cid))


def _capture_path(cid: str):
    if not _valid_capture_id(cid):
        raise ForensicsError(f"invalid capture id {cid!r}")
    return _capture_dir() / f"{cid}.json"


def _capture_summary(rec: dict, size: int | None = None) -> dict:
    return {
        "id": rec.get("id"),
        "probe": rec.get("probe"),
        "issue": rec.get("issue"),
        "issue_url": rec.get("issue_url"),
        "captured_at": rec.get("captured_at"),
        "captured_at_ts": rec.get("captured_at_ts"),
        "printer_id": rec.get("printer_id"),
        "printer_type": rec.get("printer_type"),
        "firmware_version": rec.get("firmware_version"),
        "spooler_version": rec.get("spooler_version"),
        "size": size if size is not None else len(json.dumps(rec, sort_keys=True)),
    }


def _prune_captures(now: float | None = None) -> None:
    """Delete expired captures, then oldest ones until the total fits."""
    now = time.time() if now is None else now
    directory = _capture_dir()
    if not directory.exists():
        return
    entries = []
    cutoff = now - CAPTURE_KEEP_DAYS * 86400
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text())
            stamp = float(data.get("captured_at_ts") or path.stat().st_mtime)
            size = path.stat().st_size
        except Exception:
            stamp, size, data = 0.0, 0, {}
        entries.append((stamp, size, path, data))
    kept = []
    for stamp, size, path, data in entries:
        if stamp < cutoff:
            path.unlink(missing_ok=True)
        else:
            kept.append((stamp, size, path, data))
    total = sum(size for _, size, _, _ in kept)
    for _stamp, size, path, _ in sorted(kept, key=lambda x: (x[0], x[2].name)):
        if total <= CAPTURE_TOTAL_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size


def note_status(printer_id: str, snapshot: dict) -> None:
    """Keep a tiny allowlisted recent-status ring for a probe payload."""
    if not captures_enabled() or not isinstance(snapshot, dict):
        return
    allowed = ("state", "phase", "progress", "layer", "total_layer",
               "time_remaining", "time_elapsed", "error_code")
    small = {k: snapshot.get(k) for k in allowed if snapshot.get(k) is not None}
    if not small:
        return
    with _lock:
        ring = _status_ring.setdefault(str(printer_id), collections.deque(maxlen=_STATUS_RING_LIMIT))
        ring.append(small)


def recent_status(printer_id: str) -> list[dict]:
    with _lock:
        ring = _status_ring.get(str(printer_id))
        return copy.deepcopy(list(ring)) if ring else []


def _prepare_capture(probe_id: str, fields: dict | None, *,
                     printer_id: str | None = None, printer_type: str | None = None,
                     firmware_version: str | None = None,
                     print_id: str | None = None) -> tuple[dict, int, float] | None:
    """Build the allowlisted record on the caller's thread; no disk writes."""
    if not captures_enabled():
        return None
    probe = PROBES.get(str(probe_id))
    if probe is None:
        return None
    now = time.time()
    pid = str(printer_id) if printer_id else ""
    rate_key = (probe["id"], pid,
                str(print_id) if print_id else f"window:{int(now // CAPTURE_RATE_WINDOW_S)}")
    with _lock:
        if rate_key in _capture_seen:
            return None
        cutoff = now - max(CAPTURE_RATE_WINDOW_S, 86400)
        for key, stamp in list(_capture_seen.items()):
            if stamp < cutoff:
                _capture_seen.pop(key, None)
        _capture_seen[rate_key] = now
    clean = {}
    source = fields if isinstance(fields, dict) else {}
    try:
        secrets = _known_secrets()
    except Exception:
        secrets = []
    for key in probe["fields"]:
        if key in source:
            clean[key] = _redact_value(source[key], secrets)
    cid = uuid.uuid4().hex[:12]
    rec = {
        "id": cid,
        "probe": probe["id"],
        "issue": probe["issue"],
        "issue_url": probe["issue_url"],
        "captured_at": _iso(now),
        "captured_at_ts": round(now, 6),
        "spooler_version": current_version(),
        "printer_id": str(printer_id) if printer_id else None,
        "printer_type": printer_type,
        "firmware_version": firmware_version,
        "fields": clean,
    }
    raw = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    cap = min(int(probe.get("max_bytes") or CAPTURE_MAX_BYTES), CAPTURE_MAX_BYTES)
    if len(raw.encode()) > cap:
        with _lock:
            _capture_seen.pop(rate_key, None)
        return None
    return rec, len(raw.encode()), now


def _write_capture(rec: dict, now: float) -> None:
    """Blocking write + prune, run off the event loop when one is running."""
    _session_dir()
    with _lock:
        _capture_dir().mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(_capture_dir(), 0o700)
        except OSError:
            pass
        _atomic_write(_capture_path(rec["id"]), json.dumps(rec, indent=2, sort_keys=True), mode=0o600)
        _prune_captures(now)


async def _run_capture_write(rec: dict, now: float) -> None:
    try:
        await asyncio.to_thread(_write_capture, rec, now)
    except Exception as e:                 # a probe must never break a printer path
        log.debug("[Forensics] capture failed: %s", e)


async def flush_captures() -> None:
    """Wait for capture writes scheduled from the event loop (tests/shutdown)."""
    while _capture_tasks:
        tasks = list(_capture_tasks)
        await asyncio.gather(*tasks, return_exceptions=True)
        _capture_tasks.difference_update(tasks)


def capture(probe_id: str, fields: dict | None, *,
            printer_id: str | None = None, printer_type: str | None = None,
            firmware_version: str | None = None,
            print_id: str | None = None) -> dict | None:
    """Record one allowlisted diagnostic capture, or None when captures are off.

    On a running event loop the record is built here and the write + prune are
    handed to a worker thread. Off-loop callers (tests, scripts) write directly.
    """
    try:
        prepared = _prepare_capture(
            probe_id, fields, printer_id=printer_id, printer_type=printer_type,
            firmware_version=firmware_version, print_id=print_id)
        if prepared is None:
            return None
        rec, raw_len, now = prepared
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            task = loop.create_task(_run_capture_write(rec, now))
            _capture_tasks.add(task)
            task.add_done_callback(_capture_tasks.discard)
        else:
            _write_capture(rec, now)
        return _capture_summary(rec, raw_len)
    except Exception as e:                 # a probe must never break a printer path
        log.debug("[Forensics] capture failed: %s", e)
        return None


def _read_capture(cid: str, printer_ids: set[str] | None = None) -> dict:
    if not _valid_capture_id(cid):
        raise ForensicsError(f"no capture {cid!r}")
    path = _capture_path(cid)
    try:
        rec = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise ForensicsError(f"no capture {cid!r}") from e
    if not isinstance(rec, dict):
        raise ForensicsError(f"no capture {cid!r}")
    if printer_ids is not None and rec.get("printer_id") not in (None, *printer_ids):
        raise ForensicsError(f"no capture {cid!r}")
    return rec


def list_captures(printer_ids: set[str] | None = None) -> list[dict]:
    _prune_captures()
    out: list[dict] = []
    directory = _capture_dir()
    if not directory.exists():
        return out
    for path in directory.glob("*.json"):
        try:
            rec = json.loads(path.read_text())
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        if printer_ids is not None and rec.get("printer_id") not in (None, *printer_ids):
            continue
        out.append(_capture_summary(rec, path.stat().st_size))
    return sorted(out, key=lambda c: c.get("captured_at_ts") or 0, reverse=True)


def read_capture(cid: str, printer_ids: set[str] | None = None) -> dict:
    _prune_captures()
    return _read_capture(cid, printer_ids)


def delete_capture(cid: str, printer_ids: set[str] | None = None) -> bool:
    if not _valid_capture_id(cid):
        return False
    try:
        _read_capture(cid, printer_ids)
    except ForensicsError:
        return False
    try:
        _capture_path(cid).unlink()
        return True
    except OSError:
        return False


def export_capture_bundle(cid: str, printer_ids: set[str] | None = None) -> bytes:
    """Build the redacted contribution zip for one diagnostic capture."""
    return export_capture_bundle_with_name(cid, printer_ids=printer_ids)[1]


def export_capture_bundle_with_name(cid: str, printer_ids: set[str] | None = None, *,
                                    now: float | None = None) -> tuple[str, bytes]:
    """Build the redacted contribution zip and its download filename."""
    rec = _read_capture(cid, printer_ids)
    probe = PROBES.get(str(rec.get("probe"))) or {}
    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "kind": "diagnostic_capture",
        "exported_at": _iso(),
        "spooler_version": current_version(),
        "probe": {
            "id": probe.get("id"),
            "issue": probe.get("issue"),
            "issue_url": probe.get("issue_url"),
            "description": probe.get("description"),
            "fields": list(probe.get("fields") or []),
        },
        "capture": {
            "id": rec.get("id"),
            "captured_at": rec.get("captured_at"),
            "printer_type": rec.get("printer_type"),
            "firmware_version": rec.get("firmware_version"),
            "fields": rec.get("fields") or {},
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        z.writestr("capture.json", json.dumps({
            "probe": rec.get("probe"), "captured_at": rec.get("captured_at"),
            "fields": rec.get("fields") or {},
        }, indent=2, sort_keys=True))
    probe_name = _filename_label(rec.get("probe")) or "capture"
    name = f"spooler-diagnostic-capture-{probe_name}-{_download_stamp(now)}-{cid}.zip"
    return name, buf.getvalue()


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
