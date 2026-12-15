"""#148: during a print, a spool that won't last the rest of it, or that drops
under the spool_low threshold, is warned about while the print runs, not only
at its end. "Left now" is Spoolman's weight minus what this print has used of
that spool so far; nothing is written to Spoolman during the print (#142)."""

import job_queue

PLA = {"filament_type": "PLA"}
WHITE_PLA = {"id": 1, "name": "White PLA", "material": "PLA", "remaining_g": 100}


# ── what is left now (pure) ──────────────────────────────────────────────────

def test_the_print_so_far_comes_off_the_spool_it_started_on():
    left = job_queue.spools_left_now(PLA, 120, 30, [WHITE_PLA], start_ids={1})
    assert [sp["remaining_g"] for sp in left] == [70]


def test_a_spool_loaded_after_the_start_has_given_nothing_to_this_print():
    fresh = dict(WHITE_PLA, id=2, remaining_g=500)
    left = job_queue.spools_left_now(PLA, 120, 30, [fresh], start_ids={1})
    assert [sp["remaining_g"] for sp in left] == [500]


def test_it_does_not_guess_which_of_two_spools_fed_the_print():
    # two spools of the material at the start: either may have fed it
    other = dict(WHITE_PLA, id=2, remaining_g=300)
    left = job_queue.spools_left_now(PLA, 120, 30, [WHITE_PLA, other], start_ids={1, 2})
    assert [sp["remaining_g"] for sp in left] == [100, 300]


def test_a_multicolour_print_takes_each_colours_share_off_its_spool():
    meta = {"filament_type": "PLA;PLA", "filament_colour": "#FFFFFF;#000000", "filament_used_g_tools": [40.0, 20.0]}
    white = dict(WHITE_PLA, color_hex="FFFFFF", remaining_g=300)
    black = {"id": 2, "name": "Black PLA", "material": "PLA", "color_hex": "000000", "remaining_g": 50}
    # 30 of 60 g used: half of each colour so far
    left = job_queue.spools_left_now(meta, 60, 30, [white, black], start_ids={1, 2})
    assert [sp["remaining_g"] for sp in left] == [280, 40]


def test_nothing_comes_off_without_a_planned_figure_or_a_weight():
    assert job_queue.spools_left_now(PLA, None, 30, [WHITE_PLA], start_ids={1})[0]["remaining_g"] == 100
    unknown = dict(WHITE_PLA, remaining_g=None)
    assert job_queue.spools_left_now(PLA, 120, 30, [unknown], start_ids={1})[0]["remaining_g"] is None


def test_left_now_never_goes_below_zero():
    left = job_queue.spools_left_now(PLA, 300, 150, [WHITE_PLA], start_ids={1})
    assert left[0]["remaining_g"] == 0


# ── won't last the rest of the print (pure) ──────────────────────────────────

def test_a_spool_swapped_in_mid_print_with_too_little_for_the_rest():
    small = dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=20)
    assert job_queue.shortfall_mid_print(PLA, 120, 60, "CC1", [small], start_ids={1}) == (
        "Too little filament: Spare PLA in CC1 has 20 g left, the rest of this print needs 60 g.")


def test_the_spool_it_started_on_is_weighed_after_what_the_print_used():
    # 100 g at the start for a 120 g print: short from the start, and still short
    assert job_queue.shortfall_mid_print(PLA, 120, 30, "CC1", [WHITE_PLA], start_ids={1}) == (
        "Too little filament: White PLA in CC1 has 70 g left, the rest of this print needs 90 g.")
    assert job_queue.shortfall_mid_print(PLA, 80, 30, "CC1", [WHITE_PLA], start_ids={1}) is None


def test_nothing_to_say_once_the_print_has_used_what_it_planned():
    assert job_queue.shortfall_mid_print(PLA, 120, 125, "CC1", [dict(WHITE_PLA, remaining_g=0)], start_ids={1}) is None


def test_a_multicolour_print_is_weighed_per_colour_for_the_rest():
    meta = {"filament_type": "PLA;PLA", "filament_colour": "#FFFFFF;#000000", "filament_used_g_tools": [40.0, 20.0]}
    white = dict(WHITE_PLA, color_hex="FFFFFF", remaining_g=300)
    black = {"id": 2, "name": "Black PLA", "material": "PLA", "color_hex": "000000", "remaining_g": 12}
    # half done: black has 12 - 10 = 2 g left, the rest needs 10 g of black
    assert job_queue.shortfall_mid_print(meta, 60, 30, "CC2", [white, black], start_ids={1, 2}) == (
        "Too little filament: Black PLA in CC2 has 2 g left, the rest of this print needs 10 g.")


# ── under the spool_low threshold during the print (pure) ───────────────────

def test_a_spool_crossing_the_threshold_during_the_print_is_named_once():
    before = [WHITE_PLA]                       # 100 g at the start
    now = job_queue.spools_left_now(PLA, 120, 30, before, start_ids={1})   # 70 g
    assert job_queue.spools_gone_low(before, now, threshold=80) == [now[0]]
    assert job_queue.spools_gone_low(before, now, threshold=50) == []


def test_a_spool_already_under_the_threshold_at_the_start_is_left_to_the_end_of_print_warning():
    before = [dict(WHITE_PLA, remaining_g=60)]
    now = job_queue.spools_left_now(PLA, 120, 30, before, start_ids={1})
    assert job_queue.spools_gone_low(before, now, threshold=80) == []


# ── the channel (status updates during a print → warnings, card estimate) ────

import asyncio

import pytest

import channels
import gcode
import notify
import spoolman
import state


class Printer:
    id = "p1"
    ip = "192.0.2.1"
    name = "CC1"
    print_id = "a"

    def __init__(self):
        self.progress = 0
        self.used = 0.0

    def print_context(self):
        return {"print_id": self.print_id}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "filename": "tree.gcode", "filament_planned_g": 80.0,
                "progress": self.progress, "filament_g": self.used}


@pytest.fixture
def wired(monkeypatch):
    state.reset_subscriptions()
    channels.wire()
    pr = Printer()
    state.printers["p1"] = pr
    loaded = {"spools": [WHITE_PLA]}
    monkeypatch.setattr(gcode, "cached_meta", lambda name: PLA if name == "tree.gcode" else {})
    monkeypatch.setattr(job_queue, "loaded_spools", lambda printer: [dict(sp) for sp in loaded["spools"]])
    monkeypatch.setattr(spoolman, "load_notif_settings", lambda: {"spool_low": {"threshold": 50}})
    monkeypatch.setattr(notify, "key_wanted", lambda key: True)
    sent = {"short": [], "low": []}
    monkeypatch.setattr(notify, "notify", lambda n: n.event == "spool_low" and sent["low"].append(n))

    async def spy(payload):
        sent["short"].append(payload)

    state.subscribe("spool_short", spy)
    yield pr, loaded, sent
    state.printers.pop("p1", None)
    state.reset_subscriptions()


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


async def _status(pr, progress, used):
    pr.progress, pr.used = progress, used
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _settle()


async def _start(pr):
    state.publish("print_started", printer_id="p1", printer=pr.to_dict(), data={"print_id": pr.print_id})
    await _settle()


async def test_a_spool_swapped_mid_print_that_wont_last_is_warned_about_once(wired):
    pr, loaded, sent = wired
    await _start(pr)                          # 100 g for 80 g: fine at the start
    assert sent["short"] == []
    loaded["spools"] = [dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=10)]
    await _status(pr, 25, 20)
    message = "Too little filament: Spare PLA in CC1 has 10 g left, the rest of this print needs 60 g."
    assert [p["data"]["message"] for p in sent["short"]] == [message]
    assert state.filament_notices["p1"] == message
    await _status(pr, 50, 40)                 # still short: no second warning
    assert len(sent["short"]) == 1


async def test_it_checks_again_only_when_the_progress_moves_on(wired):
    pr, loaded, sent = wired
    await _start(pr)
    calls = []
    real = job_queue.loaded_spools
    job_queue.loaded_spools = lambda printer: calls.append(1) or real(printer)
    try:
        await _status(pr, 11, 9)
        await _status(pr, 12, 10)             # the same 5 % step
        await _status(pr, 14, 11)
        assert len(calls) == 1
        await _status(pr, 15, 12)
        assert len(calls) == 2
    finally:
        job_queue.loaded_spools = real


async def test_a_print_short_from_the_start_is_not_warned_about_twice(wired):
    pr, loaded, sent = wired
    loaded["spools"] = [dict(WHITE_PLA, remaining_g=60)]
    await _start(pr)
    assert len(sent["short"]) == 1            # the start check (#141)
    await _status(pr, 30, 24)
    assert len(sent["short"]) == 1


async def test_a_spool_going_under_the_threshold_mid_print_sends_spool_low_once(wired):
    pr, loaded, sent = wired
    await _start(pr)                          # 100 g, threshold 50
    await _status(pr, 40, 32)                 # 68 g left
    assert sent["low"] == []
    await _status(pr, 65, 52)                 # 48 g left
    assert [(n.event, n.extra["spool_id"], n.extra["remaining_g"]) for n in sent["low"]] == [("spool_low", 1, 48)]
    await _status(pr, 90, 72)
    assert len(sent["low"]) == 1


async def test_the_card_shows_what_is_left_now_until_the_print_ends(wired):
    pr, loaded, sent = wired
    await _start(pr)
    await _status(pr, 40, 32)
    assert state.spool_estimates["p1"] == {"1": 68}
    state.publish("print_ended", printer_id="p1", printer=pr.to_dict())
    await _settle()
    assert "p1" not in state.spool_estimates


async def test_a_print_already_running_when_spooler_starts_is_followed_too(wired):
    pr, loaded, sent = wired
    loaded["spools"] = [dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=10)]
    await _status(pr, 25, 20)                 # no print_started seen
    assert len(sent["short"]) == 1


def test_the_canonical_state_carries_the_estimate():
    from printers.base import PrinterConnection
    p = PrinterConnection("p9", "192.0.2.9", "CC1")
    assert p.to_dict()["spool_estimates"] == {}
    state.spool_estimates["p9"] = {"1": 68}
    try:
        assert p.to_dict()["spool_estimates"] == {"1": 68}
    finally:
        state.spool_estimates.pop("p9", None)
