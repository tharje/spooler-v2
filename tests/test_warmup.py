"""#315: the time a printer spends getting ready (heating, levelling, homing)
before its own clock starts, measured per print and learned per printer.

The printer core only reports neutral, canonical state (whether it is levelling
now, its own total, the slicer's time) and what a start asked for. warmup.py
listens on the bus: it times the preparation, adds it to the history entry and
publishes what it learned for the printer's state (#325 review)."""

import asyncio

import pytest

import persistence
import printers.base as base_mod
import state
import warmup
from printers.base import PrinterConnection
from printers.cc1 import CC1Connection
from printers.cc2 import CC2Connection


@pytest.fixture
def clock(monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(base_mod.time, "time", lambda: t[0])
    monkeypatch.setattr(warmup.time, "time", lambda: t[0])
    return t


@pytest.fixture(autouse=True)
def wired():
    state.reset_subscriptions()
    warmup.reset()
    warmup.wire()
    yield
    state.reset_subscriptions()
    warmup.reset()


@pytest.fixture
def printer(monkeypatch):
    p = PrinterConnection("pid1", "10.0.0.5", "Test Printer")
    p.connected = True
    monkeypatch.setattr(base_mod, "get_spool_density", lambda printer_id: 1.24)
    p._last_print_status = 0
    p.LEVELLING_STATUSES = frozenset({20})
    state.printers["pid1"] = p
    yield p
    state.printers.pop("pid1", None)


async def _settle():
    """Let this test's subscribers and relearns finish (not another test's leftovers)."""
    loop = asyncio.get_running_loop()
    for _ in range(3):
        await asyncio.gather(*[t for t in (*state._dispatched, *warmup._tasks)
                               if t.get_loop() is loop and not t.done()])


async def _step(printer, status, **pi):
    """One report from the printer: the print machine, then the state everyone sees."""
    printer.status = {"PrintInfo": {"Status": status, "Filename": "a.gcode", **pi}}
    await printer._check_print_transition()
    await printer._broadcast_state()
    await _settle()


def _view(printer):
    return printer.to_dict()["warmup"]


# ── the printer core reports, warmup measures ────────────────────────────────

@pytest.mark.asyncio
async def test_a_print_records_how_long_it_took_to_start_and_that_it_levelled(printer, clock):
    await _step(printer, 15)                     # warming up
    clock[0] += 200
    await _step(printer, 20)                     # levelling
    clock[0] += 310
    await _step(printer, 2, TotalExtrusion=0)    # the printer's clock starts
    clock[0] += 600
    await _step(printer, 2, TotalExtrusion=900)
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)

    entry = persistence.load_history()[0]
    assert entry["prep_s"] == 510
    assert entry["levelled"] is True


@pytest.mark.asyncio
async def test_a_print_without_levelling_says_so(printer, clock):
    await _step(printer, 15)
    clock[0] += 95
    await _step(printer, 2, TotalExtrusion=0)
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)

    entry = persistence.load_history()[0]
    assert entry["prep_s"] == 95
    assert entry["levelled"] is False


@pytest.mark.asyncio
async def test_the_levelling_chosen_at_the_start_counts_even_when_the_printer_never_says_so(printer, clock):
    printer._pending_leveling = True             # the start dialog asked for it
    await _step(printer, 16)                     # a printer that levels without reporting it
    clock[0] += 480
    await _step(printer, 2, TotalExtrusion=0)
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)

    assert persistence.load_history()[0]["levelled"] is True


@pytest.mark.asyncio
async def test_the_start_carries_the_levelling_choice_and_a_print_started_elsewhere_has_none(printer, clock):
    seen = []

    async def started(payload):
        seen.append(payload["data"].get("leveling"))

    state.subscribe("print_started", started)
    printer._pending_leveling = False
    await _step(printer, 15)
    await _step(printer, 9, TotalExtrusion=0)
    await _step(printer, 0)
    await _step(printer, 15)                     # from the slicer: nobody chose
    assert seen == [False, None]


@pytest.mark.asyncio
async def test_a_print_that_never_reached_printing_has_no_start_time(printer, clock):
    await _step(printer, 15)
    clock[0] += 60
    await _step(printer, 8, TotalExtrusion=0)    # cancelled while heating

    for entry in persistence.load_history():
        assert entry.get("prep_s") is None


@pytest.mark.asyncio
async def test_a_print_adopted_after_a_restart_has_no_start_time(printer, clock):
    printer._last_print_status = None            # Spooler restarted mid-print
    await _step(printer, 2, TotalExtrusion=400)
    clock[0] += 300
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)

    assert persistence.load_history()[0].get("prep_s") is None


# ── what the drivers say levelling is ────────────────────────────────────────

def test_the_drivers_name_their_levelling_status():
    # CC1: PrintInfo.Status 20 was seen on a real CC1 while it levelled (2026-10-07);
    # Elegoo's SDK labels 15 and 19 as levelling too, unverified, so they are not used.
    assert {20} == CC1Connection.LEVELLING_STATUSES
    # CC2: the driver itself turns the printer's auto-levelling (sub_status 2901/2902,
    # machine status 5) into 20, so 20 is the CC2 driver's own word for it.
    assert {20} == CC2Connection.LEVELLING_STATUSES
    assert not PrinterConnection.LEVELLING_STATUSES


def test_the_canonical_state_says_whether_it_levels_now(printer):
    printer.status = {"PrintInfo": {"Status": 20, "Filename": "a.gcode", "TotalTicks": 2880}}
    d = printer.to_dict()
    assert d["levelling"] is True and d["time_total"] == 2880
    printer.status = {"PrintInfo": {"Status": 16, "Filename": "a.gcode"}}
    assert printer.to_dict()["levelling"] is False


# ── learned per printer ─────────────────────────────────────────────────────

def _entries(printer_id, *preps, levelled=True, completed=True):
    return [{"printer_id": printer_id, "prep_s": s, "levelled": levelled, "completed": completed,
             "end_state": "complete" if completed else "cancelled"} for s in preps]


def test_the_median_of_recent_prints_is_learned_per_printer_and_levelling():
    history = (_entries("cc1", 510, 498, 530) + _entries("cc1", 100, 90, 120, levelled=False)
               + _entries("cc2", 118, 120, 101))
    assert warmup.learn(history, "cc1") == {"levelled": 510, "plain": 100, "any": 309}
    assert warmup.learn(history, "cc2") == {"levelled": 118, "plain": None, "any": 118}


def test_only_completed_prints_teach():
    history = _entries("cc1", 510, 498, 530) + _entries("cc1", 30, 20, 10, completed=False)
    assert warmup.learn(history, "cc1")["levelled"] == 510


def test_fewer_than_three_prints_teach_nothing():
    assert warmup.learn(_entries("cc1", 510, 498), "cc1") == {"levelled": None, "plain": None, "any": None}


def test_only_the_ten_newest_prints_count():
    history = _entries("cc1", *([900] * 10)) + _entries("cc1", *([500] * 10))   # oldest first
    assert warmup.learn(history, "cc1")["levelled"] == 500


def test_prints_from_before_it_was_measured_are_left_out():
    history = [{"printer_id": "cc1", "print_time_s": 600, "completed": True}] * 5 + _entries("cc1", 510, 498, 530)
    assert warmup.learn(history, "cc1")["levelled"] == 510


def _runs(printer_id, *pairs, pauses=None, end_state="complete"):
    """History entries from (slicer estimate, what it took) pairs, oldest first."""
    return [{"printer_id": printer_id, "estimated_time_s": est, "print_time_s": took,
             "completed": end_state == "complete", "end_state": end_state, "pauses": pauses or []}
            for est, took in pairs]


def test_how_far_a_printers_prints_run_over_is_the_median_of_its_recent_ones():
    # #313/#308: +10 %, +5 %, +20 % -> median +10 %
    history = _runs("cc1", (3600, 3960), (3600, 3780), (3600, 4320)) + _runs("cc2", (1000, 900), (1000, 950), (1000, 980))
    assert warmup.overrun(history, "cc1") == 10.0
    assert warmup.overrun(history, "cc2") == -5.0      # finishing early is a figure too; the planner decides


def test_only_completed_prints_without_a_pause_and_with_an_estimate_say_how_far_they_run_over():
    history = (_runs("cc1", (3600, 3960), (3600, 3960), (3600, 3960))
               + _runs("cc1", (3600, 9000), end_state="cancelled")
               + _runs("cc1", (3600, 9000), pauses=[{"layer": 10}])
               + _runs("cc1", (0, 9000), (None, 9000))
               + _runs("cc1", (3600, 0)))
    assert warmup.overrun(history, "cc1") == 10.0


def test_fewer_than_three_prints_say_nothing_about_running_over():
    assert warmup.overrun(_runs("cc1", (3600, 3960), (3600, 3960)), "cc1") is None


def test_only_the_ten_newest_prints_say_how_far_it_runs_over():
    history = _runs("cc1", *([(1000, 1500)] * 10)) + _runs("cc1", *([(1000, 1100)] * 10))
    assert warmup.overrun(history, "cc1") == 10.0


def test_a_start_of_one_kind_never_takes_the_other_kinds_time():
    learned = {"levelled": None, "plain": 100, "any": 100}
    assert warmup.expected(learned, True) is None       # only plain prints known: no guess for a levelled one
    assert warmup.expected(learned, False) == 100
    assert warmup.expected(learned, None) == 100        # not known which: all prints


def test_what_is_left_counts_down_from_the_learned_time():
    learned = {"levelled": 510, "plain": 100, "any": 480}
    assert warmup.left(learned, elapsed_s=200, levelled=True) == 310
    assert warmup.left(learned, elapsed_s=200, levelled=None) == 280      # not known yet: all prints
    assert warmup.left(learned, elapsed_s=600, levelled=True) == 0        # overdue: nothing more to add
    assert warmup.left({"levelled": None, "plain": None, "any": None}, 0, True) is None


# ── on the printer's state ──────────────────────────────────────────────────

def _history(monkeypatch, entries):
    monkeypatch.setattr(warmup, "load_history", lambda: list(entries))


@pytest.mark.asyncio
async def test_while_it_gets_ready_the_state_says_how_long_is_left(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530) + _entries("pid1", 100, 90, 120, levelled=False))
    await _step(printer, 15)
    clock[0] += 100
    await _step(printer, 15)
    assert _view(printer)["left_s"] == 209          # levelling not known yet: all prints (309)
    await _step(printer, 20)
    assert _view(printer)["left_s"] == 410          # it levels: 510 − 100
    clock[0] += 500
    await _step(printer, 20)
    assert _view(printer)["left_s"] == 0            # overdue
    await _step(printer, 2, TotalExtrusion=0)
    assert _view(printer)["left_s"] is None         # printing: the printer's clock runs


@pytest.mark.asyncio
async def test_a_start_without_levelling_counts_down_from_plain_prints(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530) + _entries("pid1", 100, 90, 120, levelled=False))
    printer._pending_leveling = False
    await _step(printer, 15)
    clock[0] += 40
    await _step(printer, 15)
    assert _view(printer)["left_s"] == 60


@pytest.mark.asyncio
async def test_the_state_carries_the_learned_times_for_the_start_dialog(printer, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    await printer._broadcast_state()
    await _settle()
    assert _view(printer) == {"levelled": 510, "plain": None, "any": 510, "overrun_pct": None,
                              "left_s": None, "finish_in_s": None}


@pytest.mark.asyncio
async def test_the_state_carries_how_far_the_printers_prints_run_over(printer, monkeypatch):
    _history(monkeypatch, _runs("pid1", (3600, 3960), (3600, 3780), (3600, 4320)))
    await printer._broadcast_state()
    await _settle()
    assert _view(printer)["overrun_pct"] == 10.0


@pytest.mark.asyncio
async def test_a_finished_print_is_learned_from_at_once(printer, clock, monkeypatch):
    entries = _entries("pid1", 500, 500)
    # two older prints, then this one as the store has it once its warm-up is joined on
    monkeypatch.setattr(warmup, "load_history", lambda: entries + persistence.load_history())
    await _step(printer, 20)
    assert _view(printer)["levelled"] is None
    clock[0] += 520
    await _step(printer, 2, TotalExtrusion=0)
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)
    await _step(printer, 9)
    assert _view(printer)["levelled"] == 500


@pytest.mark.asyncio
async def test_while_it_gets_ready_the_finish_counts_the_rest_of_it_and_the_whole_print(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    await _step(printer, 20, RemainTime=3000)                    # the printer's figure for the print itself
    clock[0] += 110
    await _step(printer, 20, RemainTime=3000)
    assert _view(printer)["finish_in_s"] == 400 + 3000


@pytest.mark.asyncio
async def test_a_printer_with_no_figure_yet_takes_the_slicers_time(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    monkeypatch.setattr(base_mod.gcode, "cached_meta", lambda name: {"estimated_time": "50m 0s"})
    await _step(printer, 20, RemainTime=0)
    await _step(printer, 20, RemainTime=0)
    assert _view(printer)["finish_in_s"] == 510 + 3000


@pytest.mark.asyncio
async def test_a_cc1_that_has_only_its_total_yet_counts_that(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    await _step(printer, 16, TotalTicks=2880, CurrentTicks=0)   # a CC1 heating: no RemainTime yet
    await _step(printer, 16, TotalTicks=2880, CurrentTicks=0)
    assert _view(printer)["finish_in_s"] == 510 + 2880
