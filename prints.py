"""The print registry seam.

One record per print: the running one assembled from the live printer and its
accounting, the finished ones from the history. The interface is deliberately
small so the storage behind it can change (JSON today, SQLite in 3.x) without
touching callers.

Every record carries the same keys. `print_id` identifies the run (it is the
history id) and `job_id` is the queue job that started it, when there is one;
a direct or slicer print has none.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import persistence
import state

ACTIVE_STATES = frozenset({"preparing", "printing", "pausing", "paused", "stopping"})

_log = logging.getLogger(__name__)
_subscribers: list[Callable[[dict], None]] = []


def subscribe(handler: Callable[[dict], None]) -> Callable[[], None]:
    """Register a change notification (sync), returning an unsubscribe function.

    The payload carries ids only: the subscriber re-reads `current`/`get`. The
    plugin host wraps async handlers; the record is always the truth.
    """
    _subscribers.append(handler)

    def unsubscribe() -> None:
        try:
            _subscribers.remove(handler)
        except ValueError:
            pass

    return unsubscribe


def notify(printer_id: str, print_id: str | None = None) -> None:
    """Tell subscribers that the record for this printer changed."""
    payload = {"printer_id": printer_id, "print_id": print_id}
    for handler in list(_subscribers):
        try:
            handler(payload)
        except Exception as e:
            _log.warning("print record subscriber failed: %s: %s", type(e).__name__, e)


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) if ts else None


def _running(printer) -> dict | None:
    acct = getattr(printer, "_acct", None)
    if acct is None:
        return None
    d = printer.to_dict()
    if d.get("state") not in ACTIVE_STATES and getattr(printer, "_print_start_time", None) is None:
        return None
    reason = d.get("state_reason")
    return {
        "print_id": acct.print_id,
        "job_id": acct.job_id,
        "printer_id": printer.id,
        "printer_name": printer.name,
        "filename": d.get("filename") or acct.filename or "",
        "owner": getattr(printer, "_current_print_owner", None),
        "state": d.get("state"),
        "end_state": None,
        "started_at": _iso(acct.started_at or getattr(printer, "_print_start_time", None)),
        "ended_at": None,
        "current_layer": d.get("layer") or 0,
        "total_layers": d.get("total_layer") or 0,
        "filament_mm": d.get("filament_mm") or 0,
        "filament_g": d.get("filament_g") or 0,
        "pauses": [dict(p) for p in (getattr(printer, "_current_print_pauses", None) or [])],
        "reason": dict(reason) if reason else None,
        "spools": [],
    }


def _finished(entry: dict) -> dict:
    reason = None
    if any(entry.get(k) for k in ("stop_reason", "error_code", "error_message", "initiated_by")):
        reason = {
            "category": entry.get("stop_reason"),
            "code": entry.get("error_code"),
            "message": entry.get("error_message"),
            "initiated_by": entry.get("initiated_by"),
        }
    return {
        "print_id": entry.get("id"),
        "job_id": entry.get("queue_job_id"),
        "printer_id": entry.get("printer_id"),
        "printer_name": entry.get("printer_name"),
        "filename": entry.get("filename") or "",
        "owner": entry.get("owner"),
        "state": "finished",
        "end_state": entry.get("end_state"),
        "started_at": entry.get("started_at"),
        "ended_at": entry.get("timestamp"),
        "current_layer": entry.get("current_layer") or 0,
        "total_layers": entry.get("total_layers") or 0,
        "filament_mm": entry.get("filament_mm") or 0,
        "filament_g": entry.get("filament_g") or 0,
        "pauses": [dict(p) for p in (entry.get("pauses") or [])],
        "reason": reason,
        "spools": list(entry.get("spools") or []),
    }


def current(printer_id: str) -> dict | None:
    """The print running on this printer, or None."""
    printer = state.printers.get(printer_id)
    return _running(printer) if printer is not None else None


def get(print_id: str) -> dict | None:
    """One record by id: the running print or a history entry."""
    for printer in state.printers.values():
        record = _running(printer)
        if record is not None and record["print_id"] == print_id:
            return record
    for entry in reversed(persistence.load_history()):
        if entry.get("id") == print_id:
            return _finished(entry)
    return None


def recent(limit: int = 20) -> list[dict]:
    """The last `limit` finished prints, newest first."""
    if limit <= 0:
        return []
    return [_finished(entry) for entry in reversed(persistence.load_history()[-limit:])]
