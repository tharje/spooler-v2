"""The filament on a running print (#141, #148): a consumer on the event bus,
wired in channels.wire().

#141: a print that starts on spools with too little left for it gets a notice
on its card and a spool_short notification. A warning only: the print is
already running, and may not be Spooler's.

#148: while it runs, the spools are weighed again each time the print moves
on (a 5 % step, or 10 g used). What a spool has left now is Spoolman's weight
less its share of what the print used since the spool was loaded (the printer's
extrusion counter, so a print without slicer figures is followed too):
- a spool that won't last the rest of the print gets the same notice and
  spool_short notification, once per print;
- a spool that is at or under the spool_low threshold gets a spool_low
  notification, once per spool and print;
- the card shows the estimate (state.spool_estimates) until the print ends.
Nothing is written to Spoolman during the print (#142).

One printer's checks run one at a time (a lock per printer), and every change
to its tracking happens on the event loop: only reading Spoolman and the file
runs in a thread. A result read before the spools changed (tray_map_changed)
is dropped and read again. The pure parts are in job_queue."""

import asyncio
import logging
from dataclasses import dataclass, field

import job_queue
import notify
import state

log = logging.getLogger(__name__)

STEP_PCT = 5            # weigh again each time the progress moves on this much …
STEP_G = 10             # … or the print has used this many more grams


@dataclass
class Track:
    """One running print, as this consumer follows it."""
    print_id: object
    seen: dict = field(default_factory=dict)        # spool id -> job_queue.SpoolSeen
    step: tuple | None = None                       # the last (progress, grams) step weighed at
    spools_gen: int = 0                             # bumped when the spools change
    short_sent: bool = False
    low_sent: set = field(default_factory=set)


_tracks: dict[str, Track] = {}
_locks: dict[str, asyncio.Lock] = {}


def reset() -> None:
    _tracks.clear()
    _locks.clear()


def _lock(printer_id: str) -> asyncio.Lock:
    lock = _locks.get(printer_id)
    if lock is None:
        lock = _locks[printer_id] = asyncio.Lock()
    return lock


def _current(pr, track: Track | None) -> bool:
    """The track still belongs to the print running now."""
    return (track is not None and _tracks.get(pr.id) is track
            and pr.print_context().get("print_id") == track.print_id)


def _short(pr, d: dict, track: Track, msg: str) -> None:
    track.short_sent = True
    state.filament_notices[pr.id] = msg
    state.publish("spool_short", printer_id=pr.id, printer=d,
                  data={"message": msg, "filename": d.get("filename")})


# ── the start (#141) ─────────────────────────────────────────────────────────

def _read_start(pr, d: dict) -> tuple:
    """Blocking: Spoolman (cached a minute) and the file's parsed g-code."""
    msg = job_queue.check_print_start(pr, d.get("filename") or "", d.get("filament_planned_g"))
    return msg, job_queue.loaded_spools(pr)


async def on_started(payload: dict) -> None:
    pr = state.printers.get(payload["printer_id"])
    if pr is None:
        return
    d = payload.get("printer") or {}
    print_id = (payload.get("data") or {}).get("print_id")
    async with _lock(pr.id):
        track = _tracks[pr.id] = Track(print_id)
        state.spool_estimates.pop(pr.id, None)
        msg, spools = await asyncio.to_thread(_read_start, pr, d)
        # Spoolman can be slow: the print may have ended, or another started,
        # meanwhile. Only the print still running gets (or loses) the notice.
        if print_id is not None and not _current(pr, track):
            return
        track.seen = job_queue.note_spools({}, spools, 0.0)
        if msg is None:
            state.filament_notices.pop(pr.id, None)
        else:
            _short(pr, d, track, msg)


# ── while it prints (#148) ───────────────────────────────────────────────────

def _read_now(pr, d: dict) -> tuple:
    """Blocking: the loaded spools, the file's parsed g-code and the spool_low
    threshold. Reads only; the caller changes the tracking."""
    from gcode import cached_meta
    meta = cached_meta(d["filename"]) if d.get("filename") else {}
    threshold = float(notify.event_settings("spool_low").get("threshold", 100))
    return job_queue.loaded_spools(pr), meta, threshold


async def on_status(payload: dict) -> None:
    pr = state.printers.get(payload["printer_id"])
    d = payload.get("printer") or {}
    used, progress = d.get("filament_g"), d.get("progress")
    if pr is None or used is None or progress is None:
        return
    print_id = pr.print_context().get("print_id")
    if print_id is None:
        return
    step = (int(float(progress) // STEP_PCT), int(float(used) // STEP_G))
    track = _tracks.get(pr.id)
    if track is not None and track.print_id == print_id and track.step == step:
        return          # cheap: most updates land here, without waiting for the lock
    async with _lock(pr.id):
        track = _tracks.get(pr.id)
        if track is None or track.print_id != print_id:
            # A print Spooler did not see start (it was restarted mid-print):
            # follow it from here, with the spools loaded now.
            track = _tracks[pr.id] = Track(print_id, short_sent=pr.id in state.filament_notices)
        if track.step == step:
            return
        gen = track.spools_gen
        spools, meta, threshold = await asyncio.to_thread(_read_now, pr, d)
        if not _current(pr, track):
            return      # the print ended or another started while Spoolman answered
        if track.spools_gen != gen:
            return      # the spools changed meanwhile: weigh again at the next update
        track.step = step
        _weigh(pr, d, track, spools, meta, threshold, float(used), float(progress))


def _weigh(pr, d: dict, track: Track, spools: list, meta: dict, threshold: float,
           used: float, progress: float) -> None:
    track.seen = job_queue.note_spools(track.seen, spools, used)
    now = job_queue.spools_left_now(meta, used, spools, track.seen)
    estimates = {str(sp.get("id")): round(sp["remaining_g"]) for was, sp in zip(spools, now)
                 if sp.get("remaining_g") is not None and sp["remaining_g"] != was.get("remaining_g")}
    if estimates:
        state.spool_estimates[pr.id] = estimates
    else:
        state.spool_estimates.pop(pr.id, None)
    if not track.short_sent:
        msg = job_queue.shortfall_mid_print(meta, d.get("filament_planned_g"), used, progress, pr.name, now)
        if msg:
            _short(pr, d, track, msg)
    for sp in job_queue.spools_gone_low(track.seen, now, threshold):
        if sp.get("id") in track.low_sent:
            continue
        track.low_sent.add(sp.get("id"))
        state.publish("spool_low", printer_id=pr.id, printer=d,
                      data={"spool_id": sp.get("id"), "name": sp.get("name") or f"Spool {sp.get('id')}",
                            "remaining_g": round(sp["remaining_g"]), "estimated": True})


async def on_ended(payload: dict) -> None:
    printer_id = payload["printer_id"]
    _tracks.pop(printer_id, None)
    state.filament_notices.pop(printer_id, None)
    state.spool_estimates.pop(printer_id, None)


async def on_spools_changed(payload: dict) -> None:
    """A spool swapped in or relinked: weigh again at the next update, and
    drop a result that was read before the change."""
    track = _tracks.get(payload.get("printer_id") or "")
    if track is not None:
        track.spools_gen += 1
        track.step = None


def wire() -> None:
    state.subscribe("print_started", on_started)
    state.subscribe("status_update", on_status)
    state.subscribe("print_ended", on_ended)
    state.subscribe("tray_map_changed", on_spools_changed)
