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

Pure logic plus a tiny state file; nothing here talks to a printer or Spoolman.
"""

import json
import threading
import uuid
from typing import NamedTuple

import persistence

# A counter reset starts again from (near) zero: the figure falls below half of
# what it was, and by more than NOISE_MM. A smaller drop is an estimate being
# corrected (CC2's figure is computed from the time left, which the printer
# revises), not a new segment, so the higher figure is kept (#61, #62).
NOISE_MM = 5.0
RESET_FRACTION = 0.5

_lock = threading.Lock()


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
                 owner: str | None = None, started_by: str | None = None):
        self.print_id = print_id or uuid.uuid4().hex
        self.job_id = job_id                  # the queue job that started this print, when there is one
        self.owner = owner                    # who queued it (a queue job), else who started it
        self.started_by = started_by          # who pressed start on a queued job, when known
        self.current_spool = current_spool    # spool feeding the extruder now (None = none linked)
        self.start_spool = start_spool        # printer-location spool seen at the start (single-material)
        self.filename = filename
        self.started_at = started_at          # epoch seconds, None if unknown (adopted mid-print)
        self.carry_mm = 0.0                   # extrusion before the last counter reset(s)
        self.last_raw_mm = 0.0                # the printer's most recent figure
        self.snapshot_mm = 0.0                # total at the last spool switch
        self.per_spool: dict = {}             # spool id (or None) -> mm
        self.densities: dict = {}             # spool key -> g/cm³ pinned for this print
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

    def pin_density(self, key, density) -> None:
        """Pin the filament density used for `key` for the whole print.

        A print must not mix densities for the same spool because Spoolman
        happened to be unreachable or the active tray changed; the pin travels
        in the active-print file across restarts."""
        if density is None:
            return
        try:
            value = float(density)
        except (TypeError, ValueError):
            return
        if key not in self.densities:
            self.densities[key] = value

    def density_for(self, key) -> float | None:
        return self.densities.get(key)

    def observe(self, raw_mm, *, estimated: bool = False) -> bool:
        """Feed the printer's latest figure. Returns True if it was read as a
        counter reset (so the caller can log it).

        `estimated` is for adapters whose figure is a progress estimate, not a
        hardware counter: a revised estimate can go down after a restart and is
        never a new extrusion segment, so only the high-water mark counts."""
        try:
            raw = float(raw_mm or 0)
        except (TypeError, ValueError):
            return False
        if estimated:
            if raw > self.last_raw_mm:
                self.last_raw_mm = raw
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
            "started_by": self.started_by,
            "current_spool": self.current_spool, "start_spool": self.start_spool,
            "filename": self.filename, "started_at": self.started_at, "carry_mm": self.carry_mm,
            "last_raw_mm": self.last_raw_mm, "snapshot_mm": self.snapshot_mm, "resets": self.resets,
            "per_spool": [[k, v] for k, v in self.per_spool.items()],   # JSON keys can't be None/int
            "densities": [[k, v] for k, v in self.densities.items()],
            "parts": [list(p) for p in self.parts],
            "corrected": [[k, v] for k, v in self.corrected.items()],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PrintAccounting":
        a = cls(d.get("print_id"), d.get("current_spool"), d.get("start_spool"),
                d.get("filename", ""), d.get("started_at"), d.get("job_id"), d.get("owner"),
                d.get("started_by"))
        a.carry_mm = float(d.get("carry_mm") or 0)
        a.last_raw_mm = float(d.get("last_raw_mm") or 0)
        a.snapshot_mm = float(d.get("snapshot_mm") or 0)
        a.resets = int(d.get("resets") or 0)
        a.per_spool = {k: float(v) for k, v in (d.get("per_spool") or [])}
        a.densities = {k: float(v) for k, v in (d.get("densities") or [])}
        a.parts = [Part(*p) for p in (d.get("parts") or [])]
        a.corrected = {k: v for k, v in (d.get("corrected") or [])}
        return a


# ── the state file: one entry per printer with a print in progress ──────────

def _file():
    return persistence.DATA_DIR / "active_prints.json"


def _load_all() -> dict:
    try:
        data = json.loads(_file().read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_active(printer_id: str, acct: PrintAccounting) -> None:
    with _lock, persistence.file_lock(_file()):
        data = _load_all()
        data[printer_id] = acct.to_dict()
        persistence._atomic_write(_file(), json.dumps(data))


def load_active(printer_id: str) -> PrintAccounting | None:
    with _lock, persistence.file_lock(_file()):
        d = _load_all().get(printer_id)
    if not isinstance(d, dict):
        return None
    try:
        return PrintAccounting.from_dict(d)
    except Exception:
        return None


def clear_active(printer_id: str) -> None:
    with _lock, persistence.file_lock(_file()):
        data = _load_all()
        if data.pop(printer_id, None) is not None:
            persistence._atomic_write(_file(), json.dumps(data))
