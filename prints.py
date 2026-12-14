"""The print registry seam.

One record per print: the running one assembled from the live printer and its
accounting (or, before the printer reports after a restart, the stored running
row), and the finished ones from the history. The interface is deliberately
small so the storage behind it can change without touching callers.

Every record carries the same keys. `print_id` identifies the run (it is the
history id) and `job_id` is the queue job that started it, when there is one;
a direct or slicer print has none.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import job_queue
import persistence
import printaccount
import state
import stats

ACTIVE_STATES = frozenset({"preparing", "printing", "pausing", "paused", "stopping"})

#: The fields a person may edit on a print. They are the queue's labels plus
#: the verdict, owned by the print from its start (#240).
EDITABLE_FIELDS = ("reference", "project", "note", "verdict")


class PrintEditError(ValueError):
    """An edit `prints.edit` refuses, with a message a person can act on."""

    def __init__(self, message: str, *, not_found: bool = False):
        super().__init__(message)
        self.not_found = not_found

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


def _record(**fields) -> dict:
    """A print record with every key present; callers fill the ones they know."""
    record: dict = {
        "print_id": None, "job_id": None, "printer_id": None, "printer_name": None,
        "filename": "", "owner": None, "state": None, "end_state": None,
        "started_at": None, "ended_at": None, "current_layer": None, "total_layers": None,
        "filament_mm": 0, "filament_g": 0, "pauses": [], "reason": None, "spools": [],
        "reference": "", "project": None, "note": None, "verdict": None,
        "revision": 0,
    }
    record.update(fields)
    return record


def _running(printer) -> dict | None:
    ctx = printer.print_context()
    if ctx["print_id"] is None:
        return None
    d = printer.to_dict()
    if d.get("state") not in ACTIVE_STATES and ctx["started_at"] is None:
        return None
    reason = d.get("state_reason")
    labels = ctx.get("labels") or {}
    return _record(
        print_id=ctx["print_id"],
        job_id=ctx["job_id"],
        printer_id=printer.id,
        printer_name=printer.name,
        filename=d.get("filename") or "",
        owner=ctx["owner"],
        state=d.get("state"),
        started_at=_iso(ctx["started_at"]),
        current_layer=ctx["current_layer"],
        total_layers=ctx["total_layers"],
        filament_mm=d.get("filament_mm") or 0,
        filament_g=d.get("filament_g") or 0,
        pauses=ctx["pauses"],
        reference=labels.get("reference") or "",
        project=labels.get("project"),
        note=labels.get("note"),
        verdict=labels.get("verdict"),
        reason=dict(reason) if reason else None,
    )


def _stored_running(printer_id: str, acct) -> dict:
    """The running print from the store: what it was when Spooler last saved it.

    Used before the printer reports again (restart, still offline). Live values
    win whenever the printer is there, so this only fills the gap; the layer
    counts and state are unknown here, not zero.
    """
    printer = state.printers.get(printer_id)
    mm = acct.total_mm()
    density = printer.filament_density if printer is not None else persistence.FILAMENT_DENSITY
    return _record(
        print_id=acct.print_id,
        job_id=acct.job_id,
        printer_id=printer_id,
        printer_name=printer.name if printer is not None else None,
        filename=acct.filename or "",
        owner=acct.owner,
        started_at=_iso(acct.started_at),
        filament_mm=mm,
        filament_g=persistence.filament_mm_to_grams(mm, density),
        reference=acct.labels.get("reference") or "",
        project=acct.labels.get("project"),
        note=acct.labels.get("note"),
    )


def _finished(entry: dict) -> dict:
    reason = None
    if any(entry.get(k) for k in ("stop_reason", "error_code", "error_message", "initiated_by")):
        reason = {
            "category": entry.get("stop_reason"),
            "code": entry.get("error_code"),
            "message": entry.get("error_message"),
            "initiated_by": entry.get("initiated_by"),
        }
    return _record(
        print_id=entry.get("id"),
        job_id=entry.get("queue_job_id"),
        printer_id=entry.get("printer_id"),
        printer_name=entry.get("printer_name"),
        filename=entry.get("filename") or "",
        owner=entry.get("owner"),
        state="finished",
        end_state=entry.get("end_state"),
        started_at=entry.get("started_at"),
        ended_at=entry.get("timestamp"),
        current_layer=entry.get("current_layer"),
        total_layers=entry.get("total_layers"),
        filament_mm=entry.get("filament_mm") or 0,
        filament_g=entry.get("filament_g") or 0,
        pauses=[dict(p) for p in (entry.get("pauses") or [])],
        reason=reason,
        spools=list(entry.get("spools") or []),
        reference=entry.get("reference") or "",
        project=entry.get("project"),
        note=entry.get("note"),
        verdict=entry.get("verdict"),
        revision=int(entry.get("revision") or 0),
    )


def current(printer_id: str) -> dict | None:
    """The print running on this printer, or None.

    Live state wins. Before the printer has reported since a restart, the
    stored running row is the last known state of that print.
    """
    printer = state.printers.get(printer_id)
    if printer is not None:
        record = _running(printer)
        if record is not None:
            return record
    acct = printaccount.load_active(printer_id)
    return _stored_running(printer_id, acct) if acct is not None else None


def get(print_id: str) -> dict | None:
    """One record by id: the running print or a history entry."""
    for printer in state.printers.values():
        record = _running(printer)
        if record is not None and record["print_id"] == print_id:
            return record
    stored = printaccount.load_active_by_id(print_id)
    if stored is not None:
        return _stored_running(*stored)
    entry = persistence.get_history_entry(print_id)
    return _finished(entry) if entry is not None else None


def query(*, printer_id: str | None = None, from_ts=None, to_ts=None,
          result: str | None = None, material: str | None = None,
          text: str | None = None, reference: str | None = None,
          ended_after=None, newest_first: bool = False,
          limit: int | None = None) -> list[dict]:
    """Finished records matching the store's query filters (see `Store.query`)."""
    return [_finished(entry) for entry in persistence.query_history(
        printer_id=printer_id, from_ts=from_ts, to_ts=to_ts, result=result,
        material=material, text=text, reference=reference,
        ended_after=ended_after, newest_first=newest_first, limit=limit)]


def recent(limit: int = 20) -> list[dict]:
    """The last `limit` finished prints, newest first."""
    return [_finished(entry) for entry in persistence.recent_history(limit)]


def _clean(fields: dict) -> dict:
    """Normalise an edit with the same rules the queue and the print page use,
    so the card, the print page and the history cannot disagree. A reference
    clears to "" (the history's own form); the others clear to None."""
    if not isinstance(fields, dict) or set(fields) - set(EDITABLE_FIELDS):
        raise PrintEditError(
            "Only the reference, project, note and verdict can be changed")
    try:
        out: dict = {}
        if "reference" in fields:
            out["reference"] = stats.clean_reference(fields["reference"])
        if "project" in fields:
            out["project"] = job_queue.clean_project(fields["project"])
        if "note" in fields:
            out["note"] = job_queue.clean_note(fields["note"])
        if "verdict" in fields:
            out["verdict"] = job_queue.clean_result(fields["verdict"])
    except (job_queue.QueueError, ValueError) as e:
        raise PrintEditError(str(e)) from e
    return out


def edit(print_id: str, fields: dict) -> dict:
    """Change a person's fields on one print: the one write path (#240 step 2).

    `reference`, `project` and `note` can be changed while the print runs and
    after it finished; `verdict` only once it finished. A running print's
    labels reach its own record through the printer that writes it, and the
    queue job that started the print keeps a mirror for its card. A finished
    print is updated in place, with the searchable `reference` column in step.
    """
    record = get(print_id)
    if record is None:
        raise PrintEditError("No such print", not_found=True)
    cleaned = _clean(fields)
    if record["state"] != "finished":
        if "verdict" in cleaned:
            raise PrintEditError("Only a finished print can be marked OK or failed.")
        job_id = record.get("job_id")
        if not job_id:
            raise PrintEditError("This print has no queue job to label.")
        labels = {key: record.get(key) for key in ("reference", "project", "note")}
        labels.update({key: value for key, value in cleaned.items() if key in labels})
        job = job_queue.mirror_labels(job_id, cleaned)
        if job is not None:
            labels = job_queue.planned_labels(job)
        # The printer applies the labels to its own record (the one writer). A
        # removed job does not block the edit: the record still carries them.
        state.publish("print_labels_changed", printer_id=record["printer_id"],
                      data={"job_id": job_id,
                            "labels": {key: value for key, value in labels.items() if value}})
        return record
    if not persistence.update_history_entry(print_id, cleaned):
        raise PrintEditError("No such print", not_found=True)
    job_id = record.get("job_id")
    if job_id:
        job_queue.mirror_labels(job_id, cleaned)
    return get(print_id) or record
