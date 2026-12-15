"""
Diagnostics for the "Report problem" button: a ring buffer of recent log
lines plus a redacted, human-readable report the user can read, copy and
attach to a GitHub issue themselves. Nothing here is ever sent anywhere
automatically.

Redaction is deliberately aggressive: every value we know to be sensitive
(printer IPs, access codes, serial/board IDs, hostnames, printer names) is
replaced literally, then pattern rules catch IPv4 addresses, MAC addresses
and long hex/token-looking strings that slipped through.
"""

import collections
import json
import platform
import re
import sys
import threading
import time
from pathlib import Path

import state
from features import _auth_on, describe_all
import persistence
import store
from persistence import current_version

LOG_LINES = 400
_buffer: collections.deque = collections.deque(maxlen=LOG_LINES)
_buffer_lock = threading.Lock()

# Structured records: a small, bounded list of what the server did, kept for
# the report. Deliberately not the raw log: each record has a stable subsystem
# and code the report can group or filter on, and its message is redacted
# before it is stored. Newest last.
RECORD_LIMIT = 200
RECORD_MESSAGE_LIMIT = 300
_records: collections.deque = collections.deque(maxlen=RECORD_LIMIT)
_records_lock = threading.Lock()

_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_LONG_TOKEN = re.compile(r"\b[0-9A-Za-z_\-]{24,}\b")
_COOKIE = re.compile(r"(?i)(token|cookie|authorization|api[_-]?key|password|access[_-]?code)(\"?\s*[:=]\s*\"?)[^\s\"',;}]+")
_SENSITIVE_ATTR_KEYS = ("serial", "mainboard", "hostname", "mac", "uuid", "sn")

# Literal plugin secret values (at most 4096 each) registered by the plugin
# host when they are decrypted or typed into a settings form. Short values are
# refused by the settings contract (minimum 6 characters) and never registered:
# replacing every "123" in a report would redact ordinary numbers and words.
# Kept here as a set the host adds to, so diagnostics does not import plugins.
_plugin_secrets: set[str] = set()
_plugin_secrets_lock = threading.Lock()
MIN_SECRET_LENGTH = 6


def register_plugin_secret(value: str | None) -> None:
    """Make a plugin secret literal part of the report/record redaction."""
    if not isinstance(value, str) or len(value) < MIN_SECRET_LENGTH:
        return
    with _plugin_secrets_lock:
        _plugin_secrets.add(value)


def clear_plugin_secrets() -> None:
    """Forget registered plugin secrets (tests call this between cases)."""
    with _plugin_secrets_lock:
        _plugin_secrets.clear()


class _Tee:
    """Wraps a text stream, keeping a copy of every complete line."""

    def __init__(self, stream):
        self._stream = stream
        self._partial = ""

    def write(self, data):
        n = self._stream.write(data)
        text = self._partial + data
        *lines, self._partial = text.split("\n")
        if lines:
            ts = time.strftime("%H:%M:%S")
            with _buffer_lock:
                for line in lines:
                    if line.strip():
                        _buffer.append(f"{ts} {line}")
        return n

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_log_capture() -> None:
    if not isinstance(sys.stdout, _Tee):
        sys.stdout = _Tee(sys.stdout)
    if not isinstance(sys.stderr, _Tee):
        sys.stderr = _Tee(sys.stderr)


def recent_log_lines() -> list:
    with _buffer_lock:
        return list(_buffer)


def _known_secrets() -> list:
    """Literal values that must never appear in a report, longest first so
    a value that contains another one is replaced whole."""
    with _plugin_secrets_lock:
        secrets = set(_plugin_secrets)
    for p in list(state.printers.values()):
        for v in (p.ip, p.access_code, p.mainboard_id, p.name):
            if v and len(str(v)) >= 3:
                secrets.add(str(v))
        for k, v in (p.attrs or {}).items():
            if isinstance(v, str) and v and len(v) >= 3 and any(s in k.lower() for s in _SENSITIVE_ATTR_KEYS):
                secrets.add(v)
    return sorted(secrets, key=len, reverse=True)


def redact(text: str, secrets: list | None = None) -> str:
    for s in (secrets if secrets is not None else _known_secrets()):
        text = text.replace(s, "<redacted>")
    # An absolute path in free text (a plugin error, a log line) can carry a user
    # name; the data directory is the instance's own location.
    data_dir = str(persistence.DATA_DIR)
    if len(data_dir) > 2:
        text = text.replace(data_dir, "<data>")
    home = str(Path.home())
    if len(home) > 2:
        text = text.replace(home, "<home>")
    text = _COOKIE.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", text)
    text = _MAC.sub("<mac>", text)
    text = _IPV4.sub("<ip>", text)
    text = _LONG_TOKEN.sub("<token>", text)
    return text


def record(subsystem: str, code: str, message: str = "",
           printer_id: str | None = None) -> None:
    """Keep one operational record for the diagnostics report.

    Free text is collapsed to one line, bounded and redacted here, before it is
    stored, so a record list can never carry a printer address or a token. The
    stable subsystem/code pair is what the report groups by; the message is for
    the operator.
    """
    text = " ".join((message or "").split())[:RECORD_MESSAGE_LIMIT]
    message = redact(text)
    printer_id = printer_id or None
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with _records_lock:
        if _records:
            last = _records[-1]
            if (last["subsystem"], last["code"], last["printer_id"], last["message"]) == \
                    (subsystem, code, printer_id, message):
                # A failing route that is polled must not push the print and
                # driver records out of the ring: one entry, a count, last seen.
                last["time"] = now
                last["count"] = last.get("count", 1) + 1
                return
        _records.append({
            "time": now,
            "subsystem": subsystem,
            "code": code,
            "printer_id": printer_id,
            "message": message,
            "count": 1,
        })


def recent_records(limit: int | None = None) -> list:
    """The kept records, newest last (at most `limit`)."""
    with _records_lock:
        items = list(_records)
    return items[-limit:] if limit else items


def clear_records() -> None:
    """Forget every record (tests and an explicit reset; never on a live run)."""
    with _records_lock:
        _records.clear()


def _record_lines(printer_ids: set[str] | None = None,
                  labels: dict[str, str] | None = None,
                  include_plugins: bool = True) -> list[str]:
    """One line per record; `printer_ids` follows the report's printer filter
    (global records with no printer stay). With `labels`, a printer id is
    shown as its report-local name (`printer_1`), never raw, and records for
    printers outside the labels are left out. None = every printer, raw id.
    `include_plugins=False` leaves out plugin records: their messages can name
    files or printers the caller may not see."""
    lines = []
    for r in recent_records():
        if not include_plugins and r["subsystem"] == "plugin":
            continue
        pid = r["printer_id"]
        if printer_ids is not None and pid is not None and pid not in printer_ids:
            continue
        if labels is not None and pid is not None and pid not in labels:
            continue
        shown = (pid or "-") if labels is None else ("-" if pid is None else labels.get(pid, "-"))
        count = r.get("count", 1)
        repeated = f" (x{count})" if count > 1 else ""
        lines.append(f"{r['time']} {r['subsystem']}/{r['code']} {shown} {r['message']}{repeated}")
    return lines


def printer_summary(p) -> dict:
    """Identifying fields (name, IP, serial, board ID, hostname) are
    deliberately left out; only what helps reproduce a protocol problem."""
    d = p.to_dict()
    attrs = d.get("attrs") or {}
    return {
        "type": d["printer_type"],
        "model": attrs.get("Model") or attrs.get("MachineName") or "",
        "firmware": attrs.get("FirmwareVersion") or "",
        "connected": d["connected"],
        "state": d["state"],
        "state_reason": d.get("state_reason"),
        "supports_upload": d.get("supports_upload"),
        "camera_connected": d.get("camera_connected"),
    }


def build_report(printer_id: str | None = None,
                 visible_printer_ids: set[str] | None = None,
                 include_logs: bool = True,
                 plugins: dict | None = None,
                 include_plugin_records: bool = True) -> str:
    """printer_id None/"" = all printers, "none" = no printer, otherwise
    only the printer with that id.

    `visible_printer_ids` is the authenticated caller's set: when given, the
    report only covers those printers and records use report-local printer
    names (`printer_1`), never raw ids. None means no filter (direct callers
    and tests).

    `include_logs` controls the free-text log tee. The HTTP handler only sets
    it for callers with the `maintenance` permission: a log line cannot be
    attributed to a printer reliably, so a restricted caller gets a note
    instead of lines that may mention printers it may not see.

    `plugins` is the plugin host's status (see `plugins.host.PluginHost.status`).
    The diagnostics module does not import the host; the caller passes it, so
    this stays a formatter. None leaves the section out. The section is current
    state (what is loaded and why not), not printer-scoped; the records below
    are the history of what happened. `include_plugin_records=False` hides
    plugin records too: both can carry a handler's free text (a file name, a
    printer it saw), so the HTTP handler passes both only for `maintenance`."""
    secrets = _known_secrets()
    features = {f["key"]: f["enabled"] for f in describe_all()}
    allowed = None if visible_printer_ids is None else set(visible_printer_ids)
    if printer_id == "none":
        selected = []
    elif printer_id:
        selected = [p for k, p in state.printers.items()
                    if k == printer_id and (allowed is None or k in allowed)]
    else:
        selected = [p for k, p in state.printers.items()
                    if allowed is None or k in allowed]
    # "none" keeps only the global records; a named printer also keeps them.
    record_ids: set[str] | None
    if printer_id == "none":
        record_ids = set()
    elif printer_id:
        record_ids = {printer_id} if allowed is None or printer_id in allowed else set()
    else:
        record_ids = None if allowed is None else allowed
    labels = None
    if allowed is None:
        printers = [printer_summary(p) for p in selected]
    else:
        labels = {p.id: f"printer_{i}" for i, p in enumerate(selected, 1)}
        printers = [{"label": labels[p.id], **printer_summary(p)} for p in selected]
    raw_status = {}
    for i, p in enumerate(selected, 1):
        raw_status[f"printer_{i}"] = redact(json.dumps(p.status, default=str)[:3000], secrets)
    fs = store.filesystem_type(persistence.DATA_DIR)
    if fs:
        fs_line = f"Data store filesystem: {fs}"
        if fs in store.NETWORK_FILESYSTEMS:
            fs_line += " (NETWORK -- SQLite needs local disk)"
    else:
        fs_line = ("Data store filesystem: unknown "
                   "(filesystem detection is not available on this platform)")
    if include_logs:
        log_section = [
            f"== Last {LOG_LINES} log lines (redacted) ==",
            redact("\n".join(recent_log_lines()), secrets),
        ]
    else:
        log_section = [
            "== Log lines ==",
            "(log lines omitted: the free-text log can mention printers outside your visibility; "
            "a user with the maintenance permission gets the full tee)",
        ]
    parts = [
        "Spooler diagnostics",
        f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"Spooler version: {current_version()}",
        f"Python: {platform.python_version()}  OS: {platform.system()} {platform.release()}",
        f"Login: {'on' if _auth_on() else 'OFF (AUTH_ENABLED=false)'}",
        fs_line,
        "",
        "== Features ==",
        json.dumps(features, indent=2),
        "",
    ]
    if plugins is not None:
        parts += [
            "== Plugins ==",
            redact(json.dumps(plugins, indent=2, default=str), secrets),
            "",
        ]
    parts += [
        "== Printers (names, IPs and serial numbers omitted) ==",
        json.dumps(printers, indent=2, default=str),
        "",
        "== Last raw status per printer (redacted, truncated) ==",
        json.dumps(raw_status, indent=2),
        "",
        "== Recent records (newest last) ==",
        "\n".join(_record_lines(record_ids, labels, include_plugins=include_plugin_records)) or "(none)",
        "",
        *log_section,
        "",
    ]
    return "\n".join(parts)
