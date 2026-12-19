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
from pathlib import Path

import backup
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
        "filename": "", "owner": None, "via": None, "state": None, "end_state": None,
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
        via=ctx.get("via"),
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
        via=acct.via,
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
        via=entry.get("via"),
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
    with state.print_fields_lock:
        record = get(print_id)
        if record is None:
            raise PrintEditError("No such print", not_found=True)
        cleaned = _clean(fields)
        if state.is_print_finishing(print_id):
            raise PrintEditError("This print is finishing; try again in a moment.")
        if record["state"] != "finished":
            if "verdict" in cleaned:
                raise PrintEditError("Only a finished print can be marked OK or failed.")
            job_id = record.get("job_id")
            if not job_id:
                raise PrintEditError("This print has no queue job to label.")
            planned = job_queue.preview_labels(job_id, cleaned)
            if planned is not None:
                labels = planned
            else:
                labels = {key: record.get(key) for key in job_queue.PLANNED_LABEL_FIELDS}
                labels.update({key: value for key, value in cleaned.items() if key in labels})
                labels = {key: value for key, value in labels.items() if value}
            # The print's own record is updated under the actor's lock, the one
            # the end-of-print snapshot takes, so an edit cannot slip between
            # that snapshot and the history row. The job mirror follows only
            # after the print accepted the labels.
            printer = state.printers.get(record["printer_id"])
            try:
                applied = printer.set_print_labels(job_id, labels) if printer is not None else False
            except printaccount.PrintFinishingError as e:
                raise PrintEditError(str(e)) from e
            if not applied and not printaccount.update_running_labels(print_id, job_id, labels):
                raise PrintEditError("The print is no longer running; try again.")
            job_queue.mirror_labels(job_id, cleaned)
            return record
        if not persistence.update_history_entry(print_id, cleaned):
            raise PrintEditError("No such print", not_found=True)
        job_id = record.get("job_id")
        if job_id:
            job_queue.mirror_labels(job_id, cleaned)
        return get(print_id) or record


def _missing_labels(job: dict, entry: dict) -> dict:
    """What the job can add to a finished print: only the fields the print lacks.

    A label the print already carries is never overwritten — the print owns its
    fields from the start (#240)."""
    return {field: value for field, value in job_queue.print_labels(job).items()
            if not entry.get(field)}


def _mirror_in_step(job: dict, entry: dict) -> bool:
    """Whether the job's copy already says what the print says, for all four
    fields (an empty reference and a missing one are the same thing)."""
    copy = job_queue.print_labels(job)
    return all((entry.get(field) or None) == (copy.get(field) or None)
               for field in EDITABLE_FIELDS)


def _pre_repair_copy() -> Path | None:
    """Back the store up before the repair writes, or None if that failed.

    One copy at a time: the newest attempt is the rollback point, so a copy
    from an earlier, interrupted pass is removed once the new one is written
    (a repair never runs again after it completes, so an older copy is stale
    by then). No backup, no repair (the restore rule)."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = backup.BACKUP_DIR / f"pre-repair-{stamp}.db"
    try:
        backup.ensure_backup_dir()
        n = 1
        while dest.exists():                # a retry inside the same second
            dest = backup.BACKUP_DIR / f"pre-repair-{stamp}-{n}.db"
            n += 1
        persistence.backup_store(dest)
    except Exception as e:
        _log.warning("[Prints] Label repair skipped, the store could not be backed "
                     "up first: %s: %s", type(e).__name__, e)
        return None
    for older in backup.BACKUP_DIR.glob("pre-repair-*.db"):
        if older == dest:
            continue
        try:
            older.unlink()
        except OSError as e:
            _log.warning("[Prints] Could not remove the older repair copy %s: %s: %s",
                         older.name, type(e).__name__, e)
    return dest


def repair_labels() -> int:
    """Fill the labels a finished print lacks from the job that started it, once.

    Prints recorded before the labels rode on the record from its start — a 2.5
    row the finish-time copy did not reach, or a 3.x row from before #259 — have
    a queue job id but no labels. This pass writes the fields the job still
    holds and the print lacks through `edit`, the one write path, so the values
    are cleaned like any other edit and the searchable `reference` column stays
    in step. It then puts the job's copy in step with the print, which owns the
    fields from its start; a pass that finds only a stale copy refreshes that.

    A row without a job id (a print queued before 2.5), or whose job is gone,
    is left alone: there is nothing to repair from. The store is backed up
    before the first write; if that fails, nothing is written. The meta flag is
    set only after a completed pass, so an interrupted one simply runs again on
    the next start. Returns how many prints were given their labels.

    Runs at startup, before printers and browsers: no change is published.
    """
    if persistence.labels_repaired():
        return 0
    jobs = job_queue.jobs_by_id()
    candidates: list[tuple[dict, str, dict]] = []
    for entry in persistence.load_history():
        job_id = entry.get("queue_job_id")
        job = jobs.get(job_id) if job_id else None
        if job is None:
            continue
        fields = _missing_labels(job, entry)
        if fields or not _mirror_in_step(job, entry):
            candidates.append((entry, job_id, fields))
    if not candidates:
        persistence.mark_labels_repaired()
        return 0
    copy = _pre_repair_copy()
    if copy is None:
        return 0
    repaired = 0
    for entry, job_id, fields in candidates:
        try:
            if fields:
                entry = edit(entry["id"], fields)
                repaired += 1
            job_queue.mirror_labels(
                job_id, {field: entry.get(field) for field in EDITABLE_FIELDS})
        except PrintEditError as e:
            _log.warning("[Prints] Left print %s as it is, its job's labels do not "
                         "fit: %s", entry["id"][:8], e)
        except Exception as e:
            _log.error("[Prints] Label repair stopped after %d print(s); the next "
                       "start tries again: %s: %s", repaired, type(e).__name__, e)
            return repaired
    persistence.mark_labels_repaired()
    _log.info("[Prints] Filled labels on %d print(s) from their queue job; the old "
              "store is in backups/%s", repaired, copy.name)
    return repaired
