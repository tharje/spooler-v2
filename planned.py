"""Planned starts (#313): start a print at a set time, or so it finishes by one.

A plan is the start dialog's choices kept for later: the file (or the queue job),
the print options and the time. The plate was confirmed clear when the plan was
made, so nothing else needs a person at the printer. One printer has at most one
plan. The browser works out a "finish by" time into a start time (it has the
print's time and the printer's warm-up, #315), so a plan here only has its start.

When the time comes the print starts as if the person had pressed start then:
their permission and the printer's visibility are checked again, and the
filament check (#141) runs as for any start. Anything that makes the moment
wrong calls the plan off with a notification instead of starting it: the printer
was used meanwhile (a print started or a file sent), is offline or reports an
error, or the time was missed by more than LATE_S. A plan never starts late.

The plate is only known to be clear while Spooler watches the printer. A restart
means it may have been used unseen, so on startup every plan is called off, with
a notification (that is why plans are kept in DATA_DIR/planned_starts.json).

planned.py is a consumer on the event bus, wired in channels.wire(); its view is
state.planned, which the printer's state only reads. One owner changes a plan:
every change takes _lock, and the loop claims a plan before starting it, so a
cancel or a new plan in between is never overwritten or started in its place.
"""

import asyncio
import json
import logging
import math
import threading
import time
from dataclasses import asdict, dataclass

import persistence
import state

log = logging.getLogger(__name__)

LATE_S = 5 * 60              # past this, a missed time is called off, never started late
MAX_AHEAD_S = 7 * 86400      # a week ahead at most
MIN_AHEAD_S = 30             # sooner than this is "now": start it instead
MAX_PRINT_S = 30 * 86400     # a finish further than this after the start is not a time
TICK_S = 10

# A printer in one of these states is free; complete/cancelled count, since the
# plate was confirmed clear when the plan was made.
FREE = ("idle", "complete", "cancelled")

REASONS = {
    "late":    "Spooler wasn't running at the planned time.",
    "offline": "The printer was offline at the planned time.",
    "error":   "The printer reported an error at the planned time.",
    "busy":    "The printer was used for another print.",
    "sent":    "Another file was sent to the printer.",
    "restart": "Spooler restarted, so it can't tell whether the plate is still clear.",
    "denied":  "The person who planned it may no longer start prints on this printer.",
}


class PlanError(Exception):
    pass


@dataclass
class Plan:
    printer_id: str
    filename: str
    job_id: str | None
    print_opts: dict | None
    start_at: float
    finish_at: float | None
    by: str


_lock = threading.Lock()


def _file():
    return persistence.DATA_DIR / "planned_starts.json"


# The printer's state reads the plan on every update: keep the file's contents in
# memory, read again only when the data directory is another one (tests).
_cache: tuple | None = None


def _load() -> dict[str, Plan]:
    global _cache
    path = _file()
    if _cache is not None and _cache[0] == path:
        return dict(_cache[1])
    plans = _read(path)
    _cache = (path, plans)
    return dict(plans)


def _read(path) -> dict[str, Plan]:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        # Never quietly: say so, and keep the file aside so a new plan can't overwrite it.
        log.error(f"[Planned] could not read {path.name} ({type(e).__name__}: {e}); "
                  "its plans are not used")
        try:
            path.rename(path.with_name(f"{path.name}.unreadable-{int(time.time())}"))
        except OSError:
            pass
        return {}
    out = {}
    for d in raw if isinstance(raw, list) else []:
        try:
            out[d["printer_id"]] = Plan(**d)
        except (TypeError, KeyError):
            log.warning("[Planned] skipped an unreadable plan")
    return out


def _save(plans: dict[str, Plan]) -> None:
    global _cache
    path = _file()
    persistence._atomic_write(path, json.dumps([asdict(p) for p in plans.values()], indent=2))
    _cache = (path, dict(plans))


def get(printer_id: str) -> Plan | None:
    return _load().get(printer_id)


def validate(plan: Plan, now: float) -> None:
    """Refuse a plan that is not a real time: the HTTP layer passes what a browser sent."""
    if not plan.filename and not plan.job_id:
        raise PlanError("Nothing to print.")
    if not math.isfinite(plan.start_at):
        raise PlanError("The start time is not a time.")
    if plan.start_at < now:
        raise PlanError("The start time has already passed.")
    if plan.start_at < now + MIN_AHEAD_S:
        raise PlanError("The start time is too soon. Start the print now instead.")
    if plan.start_at > now + MAX_AHEAD_S:
        raise PlanError("A print can be planned at most a week ahead.")
    if plan.finish_at is not None and not (
            math.isfinite(plan.finish_at) and plan.start_at < plan.finish_at <= plan.start_at + MAX_PRINT_S):
        raise PlanError("The finish time must come after the start time.")


def add(plan: Plan) -> None:
    with _lock:
        plans = _load()
        if plan.printer_id in plans:
            raise PlanError("This printer already has a planned start. Cancel it first.")
        plans[plan.printer_id] = plan
        _save(plans)
    log.info(f"[Planned] {plan.filename} on {plan.printer_id} at "
             f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(plan.start_at))} (by {plan.by or '?'})")
    _show(plan.printer_id)


def remove(printer_id: str, only: Plan | None = None) -> Plan | None:
    """Take the printer's plan away and return it. With `only`, just that plan:
    one cancelled or replaced meanwhile is left alone and None comes back."""
    with _lock:
        plans = _load()
        plan = plans.get(printer_id)
        if plan is None or (only is not None and plan != only):
            return None
        del plans[printer_id]
        _save(plans)
    _show(printer_id)
    return plan


def view(printer_id: str) -> dict | None:
    """What the printer's state carries: what the card's line shows."""
    plan = get(printer_id)
    if plan is None:
        return None
    return {"start_at": plan.start_at, "finish_at": plan.finish_at, "filename": plan.filename}


def decide(plan: Plan, now: float, printer: dict) -> str:
    """"wait", "start", or why it is called off (a REASONS key)."""
    st = printer.get("state")
    if st not in FREE and st not in ("offline", "error"):
        return "busy"
    if now < plan.start_at:
        return "wait"
    if now > plan.start_at + LATE_S:
        return "late"
    if not printer.get("connected") or st == "offline":
        return "offline"
    if st == "error":
        return "error"
    return "start"


def _shown(filename: str) -> str:
    """The file's name as people know it: a CC1 lists its files as /local/<name>."""
    return filename.rsplit("/", 1)[-1]


def call_off(printer_id: str, reason: str, only: Plan | None = None) -> None:
    plan = remove(printer_id, only)
    if plan is None:
        return
    log.info(f"[Planned] called off on {printer_id}: {reason}")
    state.publish("planned_start_cancelled", printer_id=printer_id,
                  data={"filename": _shown(plan.filename), "reason": reason, "by": plan.by})


# ── the start itself (replaced in tests) ─────────────────────────────────────

def _allowed(plan: Plan) -> bool:
    import users
    if not plan.by:
        return True     # auth off: nobody to check
    return (users.has_permission(plan.by, "print.start")
            and users.can_see_printer(plan.by, plan.printer_id, list(state.printers)))


async def _start(plan: Plan) -> str | None:
    """Start it as the person who planned it. None on success, else why not.
    The plugins' print-start check sees a scheduled start, with the rights the
    person holds now (#331)."""
    import auth
    import job_queue
    import printer_actions
    printer = state.printers.get(plan.printer_id)
    if printer is None:
        return "The printer is gone."
    permissions = auth.permissions_for_user(plan.by)
    if plan.job_id:
        try:
            await job_queue.confirm_plate_cleared(plan.printer_id, plan.print_opts, plan.job_id,
                                                  started_by=plan.by or None,
                                                  source="scheduled", permissions=permissions)
            return None
        except job_queue.QueueError as e:
            return str(e)
    token = printer_actions.ACTOR.set(plan.by)
    try:
        return await printer_actions.start_print(printer, plan.filename, plan.print_opts,
                                                 source="scheduled", permissions=permissions)
    finally:
        printer_actions.ACTOR.reset(token)


async def tick(now: float | None = None) -> None:
    now = time.time() if now is None else now
    for printer_id, plan in _load().items():
        printer = state.printers.get(printer_id)
        if printer is None:
            continue
        verdict = decide(plan, now, printer.to_dict())
        if verdict == "wait":
            continue
        if verdict == "start" and not _allowed(plan):
            verdict = "denied"
        if verdict != "start":
            call_off(printer_id, REASONS[verdict], only=plan)
            continue
        # Claimed before it starts: a plan cancelled or replaced since the snapshot
        # is not this one, and its own print_started isn't taken for another print.
        if remove(printer_id, only=plan) is None:
            continue
        log.info(f"[Planned] starting {plan.filename} on {printer_id}")
        try:
            err = await _start(plan)
        except Exception as e:
            log.warning(f"[Planned] start on {printer_id} raised {type(e).__name__}: {e}")
            err = "Could not start the print."
        if err:
            state.publish("planned_start_cancelled", printer_id=printer_id,
                          data={"filename": _shown(plan.filename), "reason": err, "by": plan.by})


async def on_print_started(payload: dict) -> None:
    """Another print on a printer with a plan: the printer was used, call it off."""
    if payload.get("printer_id"):
        call_off(payload["printer_id"], REASONS["busy"])


async def on_file_sent(payload: dict) -> None:
    """A file sent to a printer with a plan, without starting it: the plate is
    no longer known to be clear, so call it off."""
    if payload.get("printer_id"):
        call_off(payload["printer_id"], REASONS["sent"])


_tasks: set = set()      # broadcasts in flight (strong refs, like state's _dispatched)


def _show(printer_id: str) -> None:
    """Put the plan in state.planned and send the printer's state to the browsers again."""
    v = view(printer_id)
    if v is None:
        state.planned.pop(printer_id, None)
    else:
        state.planned[printer_id] = v
    printer = state.printers.get(printer_id)
    if printer is None:
        return
    _broadcast_printer_state({"type": "printer_update", "printer": printer.to_dict()})


def _broadcast_printer_state(msg: dict) -> None:
    try:
        task = asyncio.get_running_loop().create_task(state.broadcast_to_browsers(msg))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
        return
    except RuntimeError:
        pass
    loop = state.main_loop()      # an HTTP thread: hand it to the server's loop
    if loop is not None and not loop.is_closed():
        asyncio.run_coroutine_threadsafe(state.broadcast_to_browsers(msg), loop)
    else:
        log.debug("[Planned] no event loop: the browsers see the plan on the next update")


def wire() -> None:
    state.subscribe("print_started", on_print_started)
    state.subscribe("file_sent", on_file_sent)
    state.planned.clear()
    for printer_id in _load():
        v = view(printer_id)
        if v is not None:
            state.planned[printer_id] = v


def call_off_after_restart() -> None:
    """On startup: a plan made before may meet a plate used while Spooler was not
    watching, so none of them starts; each is called off with a notification."""
    for printer_id, plan in _load().items():
        call_off(printer_id, REASONS["restart"], only=plan)


async def watch_loop() -> None:
    call_off_after_restart()
    while True:
        try:
            await tick()
        except Exception:
            log.exception("[Planned] tick failed")
        await asyncio.sleep(TICK_S)
