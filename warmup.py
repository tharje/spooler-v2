"""How long a printer takes to get ready before its own clock starts (#315).

Heating, levelling and homing happen before the printer counts print time, so
neither the printer's time left nor the slicer's estimate includes them. Each
print records that time (`prep_s`) and whether it levelled; a printer's figure
is the median of its recent completed prints, separately with and without
levelling.

This module is a consumer on the event bus (#325 review), wired in
channels.wire(). The printer core only reports: whether it levels now, its own
total and the slicer's time (canonical state), and the levelling a Spooler
start asked for (print_started). From those this module times each print's
preparation, joins it onto the saved history entry when the printer announces
it (print_record_changed, like the queue's link on 3.x: nothing is handed over
before the write), learns from the history and puts its view in
state.warmups, which the printer's state carries as "warmup".

The same history also says how far this printer's prints usually run over the
slicer's estimate (#308), so a planned "finish by" (#313) starts early enough.
"""

import asyncio
import time
from statistics import median

import state
from persistence import load_history, update_history_entry

RECENT = 10        # the newest prints that count
MIN_PRINTS = 3     # fewer than this teaches nothing: today's behaviour
NONE_LEARNED = {"levelled": None, "plain": None, "any": None, "overrun_pct": None}


# ── what a printer's history teaches ────────────────────────────────────────

def _median(values: list[int]) -> int | None:
    recent = values[-RECENT:]
    return round(median(recent)) if len(recent) >= MIN_PRINTS else None


def learn(history: list[dict], printer_id: str) -> dict:
    """{"levelled", "plain", "any"}: seconds, or None until there are enough
    completed prints. `history` is oldest first, as persistence keeps it."""
    mine = [e for e in history
            if e.get("printer_id") == printer_id and e.get("completed") is True
            and isinstance(e.get("prep_s"), (int, float))]
    return {
        "levelled": _median([e["prep_s"] for e in mine if e.get("levelled") is True]),
        "plain":    _median([e["prep_s"] for e in mine if e.get("levelled") is False]),
        "any":      _median([e["prep_s"] for e in mine]),
    }


def overrun(history: list[dict], printer_id: str) -> float | None:
    """How far this printer's prints run over the slicer's estimate, in percent
    (negative: they finish early): the median of its recent completed prints
    that kept an estimate and had no pause, like the statistics page's figure
    (#308). None until there are enough of them."""
    pcts = []
    for e in history:
        est, took = e.get("estimated_time_s"), e.get("print_time_s")
        if (e.get("printer_id") != printer_id or e.get("completed") is not True or e.get("pauses")
                or not isinstance(est, (int, float)) or est <= 0
                or not isinstance(took, (int, float)) or took <= 0):
            continue
        pcts.append(100 * (took - est) / est)
    recent = pcts[-RECENT:]
    return round(median(recent), 1) if len(recent) >= MIN_PRINTS else None


def expected(learned: dict, levelled: bool | None) -> int | None:
    """The time to expect for a start with levelling (True), without (False), or
    not known which (None: all prints). A kind with too few prints has no time:
    a levelled start never takes the plain prints' figure, or the other way."""
    kind = "any" if levelled is None else ("levelled" if levelled else "plain")
    return learned.get(kind)


def left(learned: dict, elapsed_s: float, levelled: bool | None) -> int | None:
    """What is still to come of the preparation, `elapsed_s` into it. 0 once it
    is overdue: the print starts any moment, nothing more to add."""
    total = expected(learned, levelled)
    if total is None:
        return None
    return max(0, round(total - elapsed_s))


# ── following the prints ─────────────────────────────────────────────────────

# printer id -> the print getting ready there: {print_id, started_at, chosen,
# seen, printing_at}. chosen is what the start asked for (None: not a Spooler
# start); seen is whether the printer reported levelling.
_runs: dict[str, dict] = {}
_learned: dict[str, dict] = {}
_learning: dict[str, int] = {}      # printer id -> the newest relearn asked for
_tasks: set = set()                 # relearns in flight (strong refs)


def reset() -> None:
    _runs.clear()
    _learned.clear()
    _learning.clear()
    _tasks.clear()
    state.warmups.clear()


def _levelled(run: dict) -> bool | None:
    """Whether this start levels: asked for, or seen. None while neither is known."""
    if run["chosen"] or run["seen"]:
        return True
    return False if run["chosen"] is False else None


def _view(printer_id: str, printer: dict) -> dict:
    learned = _learned.get(printer_id) or NONE_LEARNED
    run = _runs.get(printer_id)
    left_s = finish = None
    if run is not None and run["printing_at"] is None and printer.get("state") == "preparing":
        left_s = left(learned, time.time() - run["started_at"], _levelled(run))
        # Then the print itself: the printer's figure (a CC1 has only its total
        # until its clock starts), or the slicer's for a file Spooler saw.
        print_s = printer.get("time_remaining") or printer.get("time_total") or printer.get("planned_time_s")
        if left_s is not None and print_s:
            finish = left_s + int(print_s)
    return {**learned, "left_s": left_s, "finish_in_s": finish}


async def _relearn(printer_id: str) -> None:
    ask = _learning[printer_id] = _learning.get(printer_id, 0) + 1
    def read() -> dict:
        history = load_history()
        return {**learn(history, printer_id), "overrun_pct": overrun(history, printer_id)}
    learned = await asyncio.to_thread(read)
    if _learning.get(printer_id) != ask:            # a newer read may have finished first
        return
    _learned[printer_id] = learned
    if printer_id in state.warmups:                  # the state shows it at once
        state.warmups[printer_id] = {**state.warmups[printer_id], **learned}


def _learn_soon(printer_id: str) -> None:
    task = asyncio.get_running_loop().create_task(_relearn(printer_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def on_started(payload: dict) -> None:
    data = payload.get("data") or {}
    chosen = data.get("leveling")
    _runs[payload["printer_id"]] = {
        "print_id": data.get("print_id"), "started_at": time.time(),
        "chosen": chosen if isinstance(chosen, bool) else None,
        "seen": False, "printing_at": None,
    }


async def on_status(payload: dict) -> None:
    # No await in here: status events are handled in the order they came, and
    # none can overwrite a newer one's view. Reading the history runs aside.
    printer_id = payload["printer_id"]
    printer = payload.get("printer") or {}
    run = _runs.get(printer_id)
    if run is not None and run["printing_at"] is None:
        if printer.get("levelling"):
            run["seen"] = True
        if printer.get("state") == "printing":
            run["printing_at"] = time.time()
    if printer_id not in _learned and printer_id not in _learning:
        _learn_soon(printer_id)
    state.warmups[printer_id] = _view(printer_id, printer)


def _prep_fields(run: dict) -> dict:
    """What a followed print adds to its history entry: how long it took to get
    ready, and whether it levelled."""
    return {"prep_s": max(0, round(run["printing_at"] - run["started_at"])),
            "levelled": bool(_levelled(run))}


async def on_record(payload: dict) -> None:
    """A print was written to the history: join this print's preparation onto
    the saved entry, then learn from it at once. Nothing is joined for a print
    not followed from its start (adopted after a restart) or that never began
    printing; the event's repeat (after the spools update) finds no run left."""
    printer_id = payload.get("printer_id")
    if not printer_id:
        return
    print_id = (payload.get("data") or {}).get("print_id")
    run = _runs.get(printer_id)
    if run is not None and print_id and run["print_id"] == print_id:
        del _runs[printer_id]
        if run["printing_at"] is not None:
            await asyncio.to_thread(update_history_entry, print_id, _prep_fields(run))
    await _relearn(printer_id)


def wire() -> None:
    state.subscribe("print_started", on_started)
    state.subscribe("status_update", on_status)
    state.subscribe("print_record_changed", on_record)
