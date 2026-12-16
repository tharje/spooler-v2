"""#315: the time a printer spends getting ready (heating, levelling, homing)
before its own clock starts, measured per print and learned per printer."""

import pytest

import persistence
import printers.base as base_mod
from printers.base import PrinterConnection


@pytest.fixture
def clock(monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(base_mod.time, "time", lambda: t[0])
    return t


@pytest.fixture
def printer(monkeypatch):
    p = PrinterConnection("pid1", "10.0.0.5", "Test Printer")
    p.connected = True
    monkeypatch.setattr(base_mod, "get_spool_density", lambda printer_id: 1.24)
    p._last_print_status = 0
    return p


async def _step(printer, status, **pi):
    printer.status = {"PrintInfo": {"Status": status, "Filename": "a.gcode", **pi}}
    await printer._check_print_transition()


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


# ── learned per printer ─────────────────────────────────────────────────────

import warmup


def _entries(printer_id, *preps, levelled=True):
    return [{"printer_id": printer_id, "prep_s": s, "levelled": levelled} for s in preps]


def test_the_median_of_recent_prints_is_learned_per_printer_and_levelling():
    history = (_entries("cc1", 510, 498, 530) + _entries("cc1", 100, 90, 120, levelled=False)
               + _entries("cc2", 118, 120, 101))
    assert warmup.learn(history, "cc1") == {"levelled": 510, "plain": 100, "any": 309}
    assert warmup.learn(history, "cc2") == {"levelled": 118, "plain": None, "any": 118}


def test_fewer_than_three_prints_teach_nothing():
    assert warmup.learn(_entries("cc1", 510, 498), "cc1") == {"levelled": None, "plain": None, "any": None}


def test_only_the_ten_newest_prints_count():
    history = _entries("cc1", *([900] * 10)) + _entries("cc1", *([500] * 10))   # oldest first
    assert warmup.learn(history, "cc1")["levelled"] == 500


def test_prints_from_before_it_was_measured_are_left_out():
    history = [{"printer_id": "cc1", "print_time_s": 600}] * 5 + _entries("cc1", 510, 498, 530)
    assert warmup.learn(history, "cc1")["levelled"] == 510


def test_what_is_left_counts_down_from_the_learned_time():
    learned = {"levelled": 510, "plain": 100, "any": 480}
    assert warmup.left(learned, elapsed_s=200, levelled=True) == 310
    assert warmup.left(learned, elapsed_s=200, levelled=None) == 280      # not known yet: all prints
    assert warmup.left(learned, elapsed_s=600, levelled=True) == 0        # overdue: nothing more to add
    assert warmup.left({"levelled": None, "plain": None, "any": None}, 0, True) is None


# ── on the printer's state ──────────────────────────────────────────────────

def _history(monkeypatch, entries):
    monkeypatch.setattr(base_mod, "load_history", lambda: list(entries))


@pytest.mark.asyncio
async def test_while_it_gets_ready_the_state_says_how_long_is_left(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530) + _entries("pid1", 100, 90, 120, levelled=False))
    await _step(printer, 15)
    clock[0] += 100
    assert printer.to_dict()["warmup"]["left_s"] == 209          # levelling not known yet: all prints (309)
    await _step(printer, 20)
    assert printer.to_dict()["warmup"]["left_s"] == 410          # it levels: 510 − 100
    clock[0] += 500
    assert printer.to_dict()["warmup"]["left_s"] == 0            # overdue
    await _step(printer, 2, TotalExtrusion=0)
    assert printer.to_dict()["warmup"]["left_s"] is None         # printing: the printer's clock runs


@pytest.mark.asyncio
async def test_the_state_carries_the_learned_times_for_the_start_dialog(printer, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    assert printer.to_dict()["warmup"] == {"levelled": 510, "plain": None, "any": 510,
                                           "left_s": None, "finish_in_s": None}


@pytest.mark.asyncio
async def test_a_finished_print_is_learned_from_at_once(printer, clock, monkeypatch):
    entries = _entries("pid1", 500, 500)
    _history(monkeypatch, entries)
    assert printer.to_dict()["warmup"]["levelled"] is None
    monkeypatch.setattr(base_mod, "append_history", lambda e: entries.append(e))
    await _step(printer, 20)
    clock[0] += 520
    await _step(printer, 2, TotalExtrusion=0)
    await _step(printer, 9, TotalExtrusion=1000, PrintTime=600)
    assert printer.to_dict()["warmup"]["levelled"] == 500


@pytest.mark.asyncio
async def test_while_it_gets_ready_the_finish_counts_the_rest_of_it_and_the_whole_print(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    await _step(printer, 20, RemainTime=3000)                    # the printer's figure for the print itself
    clock[0] += 110
    assert printer.to_dict()["warmup"]["finish_in_s"] == 400 + 3000


@pytest.mark.asyncio
async def test_a_printer_with_no_figure_yet_takes_the_slicers_time(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    monkeypatch.setattr(base_mod.gcode, "cached_meta", lambda name: {"estimated_time": "50m 0s"})
    await _step(printer, 20, RemainTime=0)
    assert printer.to_dict()["warmup"]["finish_in_s"] == 510 + 3000


@pytest.mark.asyncio
async def test_a_cc1_that_has_only_its_total_yet_counts_that(printer, clock, monkeypatch):
    _history(monkeypatch, _entries("pid1", 510, 498, 530))
    await _step(printer, 16, TotalTicks=2880, CurrentTicks=0)   # a CC1 heating: no RemainTime yet
    assert printer.to_dict()["warmup"]["finish_in_s"] == 510 + 2880
