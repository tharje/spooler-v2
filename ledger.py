"""
Ledger of filament deductions waiting to reach (or already sent to) Spoolman.

Why it exists: a print's filament use used to be sent to Spoolman once, in the
background, and forgotten if that failed (Spoolman down, restarting, deleted
spool ...). Now every deduction is written here FIRST, and a sender keeps
trying until Spoolman has taken it, or a person decides what to do.

Rules that make it safe:
* The entry id is "<print id>:<spool id>", so the same print can never produce
  two entries for the same spool, however often an end-of-print is seen. A
  part booked while the print runs (#142) is "<print id>:<spool id>:<n>".
* An entry is never sent twice: Spoolman's /use is not idempotent, so before
  sending an entry is marked "sending". If Spooler stops mid-send, or Spoolman
  goes silent after receiving the request, the outcome is unknown; those
  entries stop and wait for a person (Retry / Discard) instead of guessing.
* Failures back off (30 s, 2 min, 10 min, then hourly) instead of hammering.
"""

import logging
import threading
import time

import persistence

log = logging.getLogger(__name__)

STATUSES = ("pending", "sending", "sent", "failed", "discarded", "dismissed")
UNSENT = ("pending", "sending", "failed")
BACKOFF_S = (30, 120, 600, 3600)          # then hourly
ATTENTION_AFTER = 3                        # attempts before the menu badge shows up
KEEP_DAYS = 90

_lock = threading.Lock()


def backoff_s(attempts: int) -> int:
    return BACKOFF_S[min(max(attempts, 1), len(BACKOFF_S)) - 1]


def entry_id(history_id: str, spool_id) -> str:
    return f"{history_id}:{spool_id if spool_id is not None else 'none'}"


def new_entry(history_id: str, printer_id: str, spool_id, grams: float, mm: float, *,
              job_id: str | None = None, status: str = "pending", reason: str | None = None,
              location: str | None = None, note: str | None = None,
              part: int | None = None, now: float | None = None) -> dict:
    """The ledger row for one deduction, without writing it (see `add`).

    `job_id` is the queue job that started the print, when there is one; it
    lets the ledger join the queue without going through the history row.

    `part` marks a partial deduction booked while the print runs (#142): its
    id is `<print>:<spool>:<part>`, so each part is recorded once and the
    final entry, which books only the rest, keeps `<print>:<spool>`."""
    now = now if now is not None else time.time()
    entry = {
        "id": entry_id(history_id, spool_id) + (f":{part}" if part is not None else ""),
        "history_id": history_id, "job_id": job_id,
        "printer_id": printer_id, "spool_id": spool_id,
        "grams": round(float(grams), 2), "mm": round(float(mm), 1),
        "created_at": int(now), "status": status, "attempts": 0,
        "last_error": reason if status == "discarded" else None, "sent_at": None,
        "next_try_at": 0 if status == "pending" else None,
        "location": location, "note": note,
    }
    if part is not None:
        entry["part"] = part
    return entry


def add(history_id: str, printer_id: str, spool_id, grams: float, mm: float, *, status: str = "pending",
        reason: str | None = None, location: str | None = None, note: str | None = None,
        job_id: str | None = None, part: int | None = None, now: float | None = None) -> bool:
    """Record a deduction. False (and nothing changes) if this print already
    has an entry for that spool."""
    entry = new_entry(history_id, printer_id, spool_id, grams, mm, status=status, reason=reason,
                      location=location, note=note, job_id=job_id, part=part, now=now)
    return persistence.add_ledger_entry(entry)


def get(eid: str) -> dict | None:
    return persistence.get_ledger_entry(eid)


def all_entries() -> list:
    return persistence.all_ledger_entries()


def for_job(job_id: str) -> list:
    """The deductions a queue job produced, oldest first."""
    return persistence.ledger_for_job(job_id)


def unsent() -> list:
    return [e for e in all_entries() if e.get("status") in UNSENT]


def summary() -> dict:
    items = unsent()
    attention = [e for e in items if e["status"] == "failed" and (e.get("attempts", 0) >= ATTENTION_AFTER
                                                                   or e.get("next_try_at") is None)]
    return {"unsent": len(items), "attention": len(attention)}


def due(now: float | None = None) -> list:
    now = now if now is not None else time.time()
    return persistence.due_ledger_entries(now)


def _update(eid: str, fn) -> dict | None:
    with _lock:
        entry = persistence.get_ledger_entry(eid)
        if entry is None:
            return None
        fn(entry)
        persistence.save_ledger_entry(entry)
        return dict(entry)


def mark_sending(eid: str) -> dict | None:
    """Claim an entry before sending it. None if it is no longer sendable
    (already sent, discarded, or claimed by someone else)."""
    claimed = {}

    def f(e):
        if e.get("status") in ("pending", "failed"):
            e["status"] = "sending"
            e["attempts"] = e.get("attempts", 0) + 1
            claimed["ok"] = True
    out = _update(eid, f)
    return out if claimed else None


def mark_sent(eid: str, now: float | None = None) -> None:
    def f(e):
        e["status"] = "sent"
        e["sent_at"] = int(now if now is not None else time.time())
        e["last_error"] = None
        e["next_try_at"] = None
    _update(eid, f)


def mark_failed(eid: str, error: str, *, retry: bool = True, min_wait_s: int = 0, now: float | None = None) -> None:
    """The attempt didn't go through. retry=False means "wait for a person"."""
    now = now if now is not None else time.time()

    def f(e):
        e["status"] = "failed"
        e["last_error"] = error
        e["next_try_at"] = int(now + max(backoff_s(e.get("attempts", 1)), min_wait_s)) if retry else None
    _update(eid, f)


def retry_now(eid: str) -> bool:
    done = {}

    def f(e):
        if e.get("status") in ("failed", "pending"):
            e["status"] = "pending"
            e["next_try_at"] = 0
            done["ok"] = True
    _update(eid, f)
    return bool(done)


def discard(eid: str, reason: str) -> bool:
    done = {}

    def f(e):
        if e.get("status") in UNSENT:
            e["status"] = "discarded"
            e["last_error"] = reason
            e["next_try_at"] = None
            done["ok"] = True
    _update(eid, f)
    return bool(done)


def dismiss(eid: str) -> bool:
    """Hide an already-discarded entry from the list (the user has seen it),
    or clear what a sent one asks to check in Spoolman."""
    done = {}

    def f(e):
        if e.get("status") == "discarded":
            e["status"] = "dismissed"
            done["ok"] = True
        elif e.get("check"):
            e["check"] = None
            done["ok"] = True
    _update(eid, f)
    return bool(done)


def add_parts(history_id: str, printer_id: str, location: str | None, parts: list,
              job_id: str | None = None) -> int:
    """Record the parts a running print booked (#142), each [key, n, spool,
    mm, grams]. Safe to repeat: a part already here (in any state) is
    refused by its id. Returns how many were new."""
    new = 0
    for _key, n, spool, mm, grams in parts:
        if add(history_id, printer_id, spool, grams, mm, part=n, location=location,
               job_id=job_id, note="Deducted while the print was running"):
            new += 1
            log.info(f"[Ledger] {location}: part {n}, {mm:.0f} mm / {grams} g -> spool {spool}")
    return new


def correct_spool(history_id: str, wrong, right) -> None:
    """A print's link was corrected: `wrong` was never in the slot (#142).
    A part Spoolman surely doesn't have moves to `right`: the old entry is
    discarded (its id stays, so a restart can't add it again) and a new one
    takes its place. A part Spoolman has, or may have, stays, and asks the
    person to correct it in Spoolman: sent, sending, and failed without a
    retry time (Spoolman went silent, or Spooler stopped mid-send), because
    moving those could deduct twice."""
    now = int(time.time())
    with _lock:
        for e in persistence.all_ledger_entries():
            if e.get("history_id") != history_id or e.get("spool_id") != wrong or e.get("part") is None:
                continue
            unsent = e.get("status") == "pending" or (e.get("status") == "failed" and e.get("next_try_at") is not None)
            if unsent:
                moved = {**e, "id": f"{e['id']}>{right}", "spool_id": right, "status": "pending", "moved_to": None,
                         "attempts": 0, "last_error": None, "sent_at": None, "next_try_at": 0, "created_at": now,
                         "note": f"Deducted while the print was running; moved from spool #{wrong}"}
                e.update(status="discarded", next_try_at=None, moved_to=right,
                         last_error=f"Moved to spool #{right}: the link was corrected")
                persistence.replace_ledger_entry(e, moved)    # one transaction; moved is never added twice
            elif e.get("status") in ("sent", "sending", "failed"):
                e["check"] = (f"{e.get('grams', 0):.1f} g went to spool #{wrong} before its link was "
                              f"corrected to #{right}. Correct it in Spoolman if needed.")
                persistence.save_ledger_entry(e)


def wire() -> None:
    """The ledger is a consumer of the printer's events: the printer books,
    the ledger writes, off the event loop."""
    import asyncio

    import state

    async def parts(payload: dict) -> None:
        d = payload.get("data") or {}
        if d.get("print_id") and await asyncio.to_thread(
                add_parts, str(d["print_id"]), str(payload.get("printer_id") or ""),
                d.get("location"), d.get("parts") or [], d.get("job_id")):
            kick()

    async def corrected(payload: dict) -> None:
        d = payload.get("data") or {}
        if d.get("print_id"):
            await asyncio.to_thread(correct_spool, str(d["print_id"]), d.get("wrong"), d.get("right"))
            kick()

    state.subscribe("filament_parts_booked", parts)
    state.subscribe("spool_link_corrected", corrected)


def recover_interrupted() -> int:
    """At startup: entries left "sending" were interrupted, so whether Spoolman
    took them is unknown. Stop them for a person to decide (never auto-resend)."""
    n = 0
    with _lock:
        for entry in persistence.all_ledger_entries():
            if entry.get("status") == "sending":
                entry["status"] = "failed"
                entry["next_try_at"] = None
                entry["last_error"] = ("Spooler stopped while sending this, so it is not known whether Spoolman "
                                       "received it. Check the spool in Spoolman, then Retry or Discard.")
                persistence.save_ledger_entry(entry)
                n += 1
    return n


def cleanup(days: int = KEEP_DAYS, now: float | None = None) -> int:
    """Forget sent/discarded entries older than `days`."""
    cutoff = (now if now is not None else time.time()) - days * 86400
    with _lock:
        expired = [e["id"] for e in persistence.all_ledger_entries()
                   if e.get("status") not in UNSENT
                   and (e.get("sent_at") or e.get("created_at") or 0) < cutoff]
        persistence.delete_ledger_entries(expired)
        return len(expired)


# ── sending ──────────────────────────────────────────────────────────────────

def process_due(use_fn, find_spool_fn, on_sent=None, now: float | None = None) -> int:
    """Try every entry that is due, once. Blocking (network); run in an
    executor. `use_fn(spool_id, grams)` -> spoolman.spoolman_use-style dict;
    `find_spool_fn(printer_id)` -> ("found", id) | ("none", None) | ("unreachable", None).
    Returns how many entries changed state."""
    changed = 0
    for e in due(now):
        claimed = mark_sending(e["id"])
        if claimed is None:
            continue
        changed += 1
        spool_id = claimed.get("spool_id")
        if spool_id is None:
            # Spoolman was unreachable when the print ended, so the spool wasn't
            # known; use whatever spool is at this printer's location now.
            outcome, found = find_spool_fn(claimed["printer_id"])
            if outcome == "unreachable":
                mark_failed(claimed["id"], "Could not reach Spoolman", now=now)
                continue
            if outcome == "none":
                mark_failed(claimed["id"], "No spool is assigned to this printer in Spoolman",
                            min_wait_s=3600, now=now)
                continue
            spool_id = found
            # Bind via default arg: ruff B023 — the lambda runs synchronously in
            # _update, but binding _sid makes the capture independent of the loop.
            _update(claimed["id"], lambda x, _sid=spool_id: x.update(spool_id=_sid))
        log.debug("[Ledger] sending %s: %.1f g -> spool %s (attempt %s)",
                  claimed["id"], claimed.get("grams") or 0, spool_id,
                  claimed.get("attempts"))
        res = use_fn(spool_id, claimed["grams"])
        kind = res.get("outcome")
        if kind == "ok":
            log.debug("[Ledger] sent %s: %.1f g -> spool %s",
                      claimed["id"], claimed.get("grams") or 0, spool_id)
            mark_sent(claimed["id"], now)
            if on_sent:
                try:
                    on_sent(claimed, res.get("result") or {})
                except Exception as err:
                    log.warning(f"[Ledger] after-send hook failed: {type(err).__name__}")
        elif kind == "not_found":
            mark_failed(claimed["id"], res.get("message", "Spool not found"), min_wait_s=3600, now=now)
        elif kind == "uncertain":
            log.debug("[Ledger] uncertain for %s: %s", claimed["id"], res.get("message"))
            mark_failed(claimed["id"], res.get("message", "Unknown whether Spoolman received this"),
                        retry=False, now=now)
        else:
            log.debug("[Ledger] failed for %s (spool %s): %s",
                      claimed["id"], spool_id, res.get("message"))
            mark_failed(claimed["id"], res.get("message", "Spoolman did not accept it"), now=now)
    return changed


# ── background sender ────────────────────────────────────────────────────────

_wake_cb = None


def set_wake(callback) -> None:
    """The sender registers how to wake it up (called from any thread)."""
    global _wake_cb
    _wake_cb = callback


def kick() -> None:
    """New or retried work: try soon instead of waiting for the next tick."""
    cb = _wake_cb
    if cb is not None:
        try:
            cb()
        except Exception:
            pass


async def sender_loop(enabled_fn, use_fn, find_spool_fn, on_sent=None, on_change=None,
                      tick_s: float = 30.0) -> None:
    """Forever: send what is due (while `enabled_fn()`), clean old entries now
    and then, and tell `on_change(summary)` after anything moved."""
    import asyncio
    loop = asyncio.get_running_loop()
    wake = asyncio.Event()
    set_wake(lambda: loop.call_soon_threadsafe(wake.set))
    recovered = await loop.run_in_executor(None, recover_interrupted)
    if recovered:
        log.info(f"[Ledger] {recovered} deduction(s) were interrupted by a restart and now wait for a decision")
    last_cleanup = 0.0
    while True:
        try:
            if time.time() - last_cleanup > 6 * 3600:
                last_cleanup = time.time()
                removed = await loop.run_in_executor(None, cleanup)
                if removed:
                    log.debug(f"[Ledger] Forgot {removed} old entr{'y' if removed == 1 else 'ies'}")
            if enabled_fn():
                changed = await loop.run_in_executor(
                    None, lambda: process_due(use_fn, find_spool_fn, on_sent))
                if changed and on_change:
                    on_change(summary())
        except Exception as e:
            log.warning(f"[Ledger] sender error: {type(e).__name__}: {e}")
        try:
            await asyncio.wait_for(wake.wait(), tick_s)
        except TimeoutError:
            pass
        wake.clear()
