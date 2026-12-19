"""
Filament bookkeeping for ONE running print.

The printer reports a running total of extruded filament for the print. This
object turns that into "how much came off which spool" and survives three
things that used to lose or double-count filament:

* a printer counter that resets or goes backwards mid-print (the segments are
  added up instead of being read as negative use),
* a spool/slot change mid-print (usage is attributed to the spool that was
  feeding at the time),
* Spooler restarting mid-print (the state is saved to disk and picked up again).

Pure logic plus one row in the store; nothing here talks to a printer or Spoolman.
"""

import sqlite3
import uuid
from typing import NamedTuple

import persistence
import state

# A counter reset starts again from (near) zero: the figure falls below half of
# what it was, and by more than NOISE_MM. A smaller drop is an estimate being
# corrected (CC2's figure is computed from the time left, which the printer
# revises), not a new segment, so the higher figure is kept (#61, #62).
NOISE_MM = 5.0
RESET_FRACTION = 0.5

class PrintFinishingError(Exception):
    """An edit could not be applied to the print's live record: the print is
    ending, or the printer did not take or save the edit in time to apply it."""


def _snapshot_finish(acct) -> dict:
    state.mark_print_finishing(acct.print_id)
    return dict(acct.labels)


def begin_finish(acct) -> dict:
    """Mark the print as ending and return its final label snapshot."""
    with state.print_fields_lock:
        return _snapshot_finish(acct)


def begin_finish_from_store(acct) -> dict:
    """The orphaned-print path: the saved accounting may predate an edit to the
    stored running row, so read its labels under the same lock as the snapshot."""
    with state.print_fields_lock:
        found = persistence.load_running_by_id(acct.print_id)
        if found is not None and isinstance(found[1], dict):
            labels = found[1].get("labels")
            if isinstance(labels, dict):
                acct.labels = dict(labels)
        return _snapshot_finish(acct)


def update_running_labels(print_id: str, job_id: str, labels: dict) -> bool:
    """Update the stored running row's labels when the printer is not live
    (offline or not reported since a restart). False when the row is not that
    job's running print anymore."""
    found = persistence.load_running_by_id(print_id)
    if found is None:
        return False
    printer_id, data = found
    if not isinstance(data, dict) or data.get("job_id") != job_id:
        return False
    data = dict(data)
    data["labels"] = dict(labels)
    persistence.save_running(printer_id, data)
    return True


class Part(NamedTuple):
    """A deduction booked while the print runs (#142). `key` is the
    per_spool key it came from, `spool` where the ledger sends it, `n` its
    number for that spool: the ledger id is `<print>:<spool>:<n>`."""
    key: object
    n: int
    spool: object
    mm: float
    grams: float


class PrintAccounting:
    def __init__(self, print_id: str | None = None, current_spool=None, start_spool=None,
                 filename: str = "", started_at: float | None = None, job_id: str | None = None,
                 owner: str | None = None, labels: dict | None = None, started_by: str | None = None,
                 via: str | None = None):
        self.print_id = print_id or uuid.uuid4().hex
        self.job_id = job_id                  # the queue job that started this print, when there is one
        self.owner = owner                    # who queued it (a queue job), else who started it
        self.via = via                        # the API key name it came through, when one sent it
        self.labels = dict(labels or {})      # the queue's reference/project/note, carried from the start
        self.started_by = started_by          # who pressed start on a queued job, when known
        self.current_spool = current_spool    # spool feeding the extruder now (None = none linked)
        self.start_spool = start_spool        # printer-location spool seen at the start (single-material)
        self.filename = filename
        self.started_at = started_at          # epoch seconds, None if unknown (adopted mid-print)
        self.carry_mm = 0.0                   # extrusion before the last counter reset(s)
        self.last_raw_mm = 0.0                # the printer's most recent figure
        self.snapshot_mm = 0.0                # total at the last spool switch
        self.per_spool: dict = {}             # spool id (or None) -> mm
        self.resets = 0
        # Deductions booked while the print runs (#142). Saved, so a restart
        # neither repeats nor loses one.
        self.parts: list[Part] = []
        # Links corrected during the print: {wrong spool: right spool}. Parts
        # keep the spool the ledger booked them to; the history follows this.
        self.corrected: dict = {}

    # ── numbers ──────────────────────────────────────────────────────────────

    def total_mm(self) -> float:
        return self.carry_mm + self.last_raw_mm

    def observe(self, raw_mm) -> bool:
        """Feed the printer's latest figure. Returns True if it was read as a
        counter reset (so the caller can log it)."""
        try:
            raw = float(raw_mm or 0)
        except (TypeError, ValueError):
            return False
        reset = False
        if raw >= self.last_raw_mm:
            self.last_raw_mm = raw
        elif raw < RESET_FRACTION * self.last_raw_mm and self.last_raw_mm - raw > NOISE_MM:
            self.carry_mm += self.last_raw_mm       # new segment; what came before still counts
            self.last_raw_mm = raw
            self.resets += 1
            reset = True
        # else: a dip, not a reset -- keep the higher value
        return reset

    def switch_spool(self, new_spool, from_idle: bool = False) -> None:
        """The feeding spool changed: everything extruded since the last switch
        belongs to the outgoing spool.

        from_idle: the printer reported no active slot until now (e.g. -1 right
        after a print starts). What was counted in that gap has no spool of its
        own, so it goes to the first spool that takes over instead of being
        thrown away as "unknown"."""
        if new_spool == self.current_spool:
            return
        if from_idle and new_spool is not None and self.current_spool is None and not self.per_spool:
            self.current_spool = new_spool
            return
        self._attribute_to_current()
        self.current_spool = new_spool

    def reassign_spool(self, old_spool, new_spool) -> None:
        """A link was corrected: what this print charged to old_spool is new_spool's.

        Used when a person links the spool that was really in the slot during
        the print. Everything the old link has taken so far moves over; the
        current segment is closed first, so nothing is left on the old id.

        Except what partial deductions already booked to the old spool (#142):
        those are the ledger's to move (what Spoolman doesn't have yet) or
        to flag (what it has). Only the rest moves here; the history follows
        `corrected`."""
        if old_spool == new_spool:
            return
        if old_spool is not None:
            self.corrected[old_spool] = new_spool
        self._attribute_to_current()
        booked = self.booked_mm(old_spool)
        mm = self.per_spool.pop(old_spool, 0.0) - booked
        if booked:
            self.per_spool[old_spool] = booked
        if mm > 0:
            self.per_spool[new_spool] = self.per_spool.get(new_spool, 0.0) + mm
        if self.current_spool == old_spool:
            self.current_spool = new_spool
        if self.start_spool == old_spool:
            self.start_spool = new_spool

    def _attribute_to_current(self) -> None:
        delta = self.total_mm() - self.snapshot_mm
        if delta > 0:
            self.per_spool[self.current_spool] = self.per_spool.get(self.current_spool, 0.0) + delta
        self.snapshot_mm = self.total_mm()

    def unbooked_mm(self, key) -> float:
        """What `key` has used that no partial deduction has booked yet,
        counting the running segment when it is the feeding spool."""
        mm = self.per_spool.get(key, 0.0)
        if key == self.current_spool:
            mm += self.total_mm() - self.snapshot_mm
        return mm - self.booked_mm(key)

    def booked_mm(self, key) -> float:
        return sum(p.mm for p in self.parts if p.key == key)

    def book_part(self, key, spool, mm: float, grams: float) -> Part:
        """Note a partial deduction of `mm` from `key` (sent to `spool`),
        numbered from 1 per spool, as the ledger id is `<print>:<spool>:<n>`."""
        part = Part(key, 1 + sum(1 for p in self.parts if p.spool == spool), spool, mm, grams)
        self.parts.append(part)
        return part

    def drop_part(self, part: Part) -> None:
        """Take back a part that could not be saved: it is booked again later."""
        self.parts.remove(part)

    def right_spool(self, spool):
        """The spool a corrected link says it really was."""
        seen = set()
        while spool in self.corrected and spool not in seen:
            seen.add(spool)
            spool = self.corrected[spool]
        return spool

    def part_grams_by_spool(self) -> dict:
        """{right spool: grams} the parts took, for the history."""
        out: dict = {}
        for p in self.parts:
            spool = self.right_spool(p.spool)
            out[spool] = out.get(spool, 0) + p.grams
        return out

    def finish(self) -> dict:
        """The print is over: attribute the rest and return {spool: mm}."""
        self._attribute_to_current()
        return dict(self.per_spool)

    # ── persistence ──────────────────────────────────────────────────────────

    def to_dict(self) -> dict:
        return {
            "print_id": self.print_id, "job_id": self.job_id, "owner": self.owner,
            "via": self.via,
            "labels": dict(self.labels),
            "started_by": self.started_by,
            "current_spool": self.current_spool, "start_spool": self.start_spool,
            "filename": self.filename, "started_at": self.started_at, "carry_mm": self.carry_mm,
            "last_raw_mm": self.last_raw_mm, "snapshot_mm": self.snapshot_mm, "resets": self.resets,
            "per_spool": [[k, v] for k, v in self.per_spool.items()],   # JSON keys can't be None/int
            "parts": [list(p) for p in self.parts],
            "corrected": [[k, v] for k, v in self.corrected.items()],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PrintAccounting":
        labels = d.get("labels")
        a = cls(d.get("print_id"), d.get("current_spool"), d.get("start_spool"),
                d.get("filename", ""), d.get("started_at"), d.get("job_id"), d.get("owner"),
                labels if isinstance(labels, dict) else None, d.get("started_by"),
                via=d.get("via"))
        a.carry_mm = float(d.get("carry_mm") or 0)
        a.last_raw_mm = float(d.get("last_raw_mm") or 0)
        a.snapshot_mm = float(d.get("snapshot_mm") or 0)
        a.resets = int(d.get("resets") or 0)
        a.per_spool = {k: float(v) for k, v in (d.get("per_spool") or [])}
        a.parts = [Part(*p) for p in (d.get("parts") or [])]
        a.corrected = {k: v for k, v in (d.get("corrected") or [])}
        return a


# ── the running print, as a row in the store ────────────────────────────────

def save_active_data(printer_id: str, data: dict) -> None:
    try:
        persistence.save_running(printer_id, data)
    except sqlite3.Error as e:
        # The printer loop treats a save failure like a disk error: log and
        # carry on, the print itself is still running.
        raise OSError(f"could not save the running print: {e}") from e


def save_active(printer_id: str, acct: PrintAccounting) -> None:
    save_active_data(printer_id, acct.to_dict())


def migrate_active_prints() -> int:
    """One-time 2.x upgrade step: copy active_prints.json into running rows.
    Returns how many running prints were imported (0 on an already-migrated
    or brand-new install)."""
    return persistence.import_active()


def load_active(printer_id: str) -> PrintAccounting | None:
    data = persistence.load_running(printer_id)
    return _from_dict(data)


def load_active_by_id(print_id: str) -> tuple[str, PrintAccounting] | None:
    found = persistence.load_running_by_id(print_id)
    if found is None:
        return None
    printer_id, data = found
    acct = _from_dict(data)
    return None if acct is None else (printer_id, acct)


def clear_active(printer_id: str, print_id: str) -> None:
    persistence.clear_running(printer_id, print_id)


def _from_dict(data) -> PrintAccounting | None:
    if not isinstance(data, dict):
        return None
    try:
        return PrintAccounting.from_dict(data)
    except Exception:
        return None
