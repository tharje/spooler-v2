"""#148: during a print, a spool that won't last the rest of it, or that drops
under the spool_low threshold, is warned about while the print runs, not only
at its end. "Left now" is Spoolman's weight less the spool's share of what the
print used since the spool was loaded; nothing is written to Spoolman during
the print (#142)."""

import asyncio

import pytest

from notify import channels
import gcode
import job_queue
import notify
import spool_watch
import state
from job_queue import SpoolSeen

PLA = {"filament_type": "PLA"}
WHITE_PLA = {"id": 1, "name": "White PLA", "material": "PLA", "remaining_g": 100}
TWO_COLOURS = {"filament_type": "PLA;PLA", "filament_colour": "#FFFFFF;#000000",
               "filament_used_g_tools": [40.0, 20.0]}


def _seen(*spools, used_at=0.0, from_start=True):
    return {sp["id"]: SpoolSeen(sp["remaining_g"], used_at, from_start) for sp in spools}


# ── which spools the print has met (pure) ───────────────────────────────────

def test_on_the_first_look_the_spools_are_taken_as_loaded_from_the_start():
    assert job_queue.note_spools({}, [WHITE_PLA], 30) == {1: SpoolSeen(100, 0.0, True)}


def test_a_spool_met_later_is_charged_from_then():
    seen = _seen(WHITE_PLA)
    spare = dict(WHITE_PLA, id=2, remaining_g=500)
    assert job_queue.note_spools(seen, [spare], 30) == {2: SpoolSeen(500, 30.0, False)}


def test_a_spool_whose_weight_was_edited_is_weighed_again_from_then():
    seen = _seen(WHITE_PLA)
    edited = dict(WHITE_PLA, remaining_g=250)
    assert job_queue.note_spools(seen, [edited], 30) == {1: SpoolSeen(250, 30.0, False)}
    assert job_queue.note_spools(seen, [WHITE_PLA], 30) == seen       # unchanged: kept


# ── what is left now (pure) ──────────────────────────────────────────────────

def test_the_print_so_far_comes_off_the_spool_it_started_on():
    left = job_queue.spools_left_now(PLA, 30, [WHITE_PLA], _seen(WHITE_PLA))
    assert [sp["remaining_g"] for sp in left] == [70]


def test_a_spool_swapped_in_is_charged_only_for_what_was_used_since():
    spare = dict(WHITE_PLA, id=2, remaining_g=500)
    left = job_queue.spools_left_now(PLA, 50, [spare], _seen(spare, used_at=30, from_start=False))
    assert [sp["remaining_g"] for sp in left] == [480]


def test_it_does_not_guess_which_of_two_spools_fed_the_print():
    other = dict(WHITE_PLA, id=2, remaining_g=300)
    left = job_queue.spools_left_now(PLA, 30, [WHITE_PLA, other], _seen(WHITE_PLA, other))
    assert [sp["remaining_g"] for sp in left] == [100, 300]


def test_a_multicolour_print_takes_each_colours_share_off_its_spool():
    white = dict(WHITE_PLA, color_hex="FFFFFF", remaining_g=300)
    black = {"id": 2, "name": "Black PLA", "material": "PLA", "color_hex": "000000", "remaining_g": 50}
    # 30 g used: two thirds white, one third black, as the slicer planned
    left = job_queue.spools_left_now(TWO_COLOURS, 30, [white, black], _seen(white, black))
    assert [sp["remaining_g"] for sp in left] == [280, 40]


def test_without_a_slicer_figure_the_counter_alone_comes_off_the_one_spool():
    left = job_queue.spools_left_now({}, 30, [WHITE_PLA], _seen(WHITE_PLA))
    assert [sp["remaining_g"] for sp in left] == [70]


def test_an_unknown_weight_stays_unknown_and_nothing_goes_below_zero():
    unknown = dict(WHITE_PLA, remaining_g=None)
    assert job_queue.spools_left_now(PLA, 30, [unknown], _seen(unknown))[0]["remaining_g"] is None
    assert job_queue.spools_left_now(PLA, 150, [WHITE_PLA], _seen(WHITE_PLA))[0]["remaining_g"] == 0


# ── what the rest of the print will use (pure) ───────────────────────────────

@pytest.mark.parametrize("need,used,progress,rest", [
    (100, 50, 50, 50),          # on plan
    (100, 70, 50, 70),          # using more than planned: the pace so far says 70
    (100, 30, 50, 50),          # using less: the plan's 50 still stands
    (100, 5, 5, 95),            # too early to trust the pace
    (None, 30, 25, 90),         # no slicer figure: the pace alone
    (None, 3, 5, None),         # … and not before PROJECT_FROM %
    (100, 120, 100, 0),
])
def test_the_rest_is_the_plan_or_the_pace_so_far_whichever_is_more(need, used, progress, rest):
    assert job_queue.rest_of_print_g(need, used, progress) == rest


# ── won't last the rest of the print (pure) ──────────────────────────────────

def test_a_spool_that_was_enough_at_the_start_but_the_print_uses_more_than_planned():
    # 110 g for a 100 g plan: fine at the start. At half way the print has used 70 g.
    spool = dict(WHITE_PLA, remaining_g=110)
    now = job_queue.spools_left_now(PLA, 70, [spool], _seen(spool))
    assert job_queue.shortfall_at_start(PLA, 100, "CC1", [spool]) is None
    assert job_queue.shortfall_mid_print(PLA, 100, 70, 50, "CC1", now) == (
        "Too little filament: White PLA in CC1 has 40 g left, the rest of this print needs 70 g.")


def test_a_spool_swapped_in_mid_print_with_too_little_for_the_rest():
    small = dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=20)
    now = job_queue.spools_left_now(PLA, 60, [small], _seen(small, used_at=60, from_start=False))
    assert job_queue.shortfall_mid_print(PLA, 120, 60, 50, "CC1", now) == (
        "Too little filament: Spare PLA in CC1 has 20 g left, the rest of this print needs 60 g.")


def test_a_print_without_slicer_figures_is_weighed_at_its_pace():
    now = job_queue.spools_left_now({}, 40, [WHITE_PLA], _seen(WHITE_PLA))      # 60 g left
    assert job_queue.shortfall_mid_print({}, None, 40, 25, "CC1", now) == (
        "Too little filament: White PLA in CC1 has 60 g left, the rest of this print needs 120 g.")


def test_a_multicolour_print_is_weighed_per_colour_for_the_rest():
    white = dict(WHITE_PLA, color_hex="FFFFFF", remaining_g=300)
    black = {"id": 2, "name": "Black PLA", "material": "PLA", "color_hex": "000000", "remaining_g": 12}
    now = job_queue.spools_left_now(TWO_COLOURS, 30, [white, black], _seen(white, black))
    # half done: black has 12 - 10 = 2 g left, the rest needs 10 g of black
    assert job_queue.shortfall_mid_print(TWO_COLOURS, 60, 30, 50, "CC2", now) == (
        "Too little filament: Black PLA in CC2 has 2 g left, the rest of this print needs 10 g.")


# ── under the spool_low threshold during the print (pure) ───────────────────

def test_a_spool_crossing_the_threshold_during_the_print_is_named():
    seen = _seen(WHITE_PLA)                                                # 100 g at the start
    now = job_queue.spools_left_now(PLA, 30, [WHITE_PLA], seen)            # 70 g
    assert job_queue.spools_gone_low(seen, now, threshold=80) == now
    assert job_queue.spools_gone_low(seen, now, threshold=50) == []


def test_a_spool_already_under_the_threshold_at_the_start_is_left_to_the_end_of_print_warning():
    low = dict(WHITE_PLA, remaining_g=60)
    seen = _seen(low)
    assert job_queue.spools_gone_low(seen, job_queue.spools_left_now(PLA, 30, [low], seen), threshold=80) == []


def test_a_low_spool_swapped_in_or_edited_mid_print_is_named():
    low = dict(WHITE_PLA, id=2, remaining_g=60)
    seen = job_queue.note_spools(_seen(WHITE_PLA), [low], 30)
    assert job_queue.spools_gone_low(seen, job_queue.spools_left_now(PLA, 30, [low], seen), threshold=80) == [low]


# ── on the bus (channels.wire, status updates → warnings and the estimate) ───

class Printer:
    id = "p1"
    ip = "192.0.2.1"
    name = "CC1"

    def __init__(self):
        self.print_id = "a"
        self.progress = 0
        self.used = 0.0
        self.planned = 80.0

    def print_context(self):
        return {"print_id": self.print_id}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "filename": "tree.gcode", "filament_planned_g": self.planned,
                "progress": self.progress, "filament_g": self.used}


@pytest.fixture
def wired(monkeypatch):
    state.reset_subscriptions()
    channels.wire()
    pr = Printer()
    monkeypatch.setitem(state.printers, "p1", pr)
    loaded = {"spools": [WHITE_PLA], "reads": 0}

    def spools(printer):
        loaded["reads"] += 1
        return [dict(sp) for sp in loaded["spools"]]

    monkeypatch.setattr(gcode, "cached_meta", lambda name: PLA if name == "tree.gcode" else {})
    monkeypatch.setattr(job_queue, "loaded_spools", spools)
    monkeypatch.setattr(notify, "event_settings", lambda event: {"threshold": 50} if event == "spool_low" else {})
    heard = {"spool_short": [], "spool_low": []}
    for event, seen in heard.items():
        async def spy(payload, seen=seen):
            seen.append(payload["data"])
        state.subscribe(event, spy)
    yield pr, loaded, heard
    state.reset_subscriptions()


async def _settle():
    loop = asyncio.get_running_loop()
    for _ in range(5):
        await asyncio.gather(*[t for t in state._dispatched if t.get_loop() is loop and not t.done()])


async def _status(pr, progress, used):
    pr.progress, pr.used = progress, used
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _settle()


async def _start(pr):
    state.publish("print_started", printer_id="p1", printer=pr.to_dict(), data={"print_id": pr.print_id})
    await _settle()


async def test_a_spool_swapped_mid_print_that_wont_last_is_warned_about_once(wired):
    pr, loaded, heard = wired
    await _start(pr)                          # 100 g for 80 g: fine at the start
    assert heard["spool_short"] == []
    await _status(pr, 20, 16)
    loaded["spools"] = [dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=10)]
    state.publish("tray_map_changed", printer_id="p1")
    await _status(pr, 25, 20)
    # met at the next update (20 g used), and charged from then
    message = "Too little filament: Spare PLA in CC1 has 10 g left, the rest of this print needs 60 g."
    assert [d["message"] for d in heard["spool_short"]] == [message]
    assert state.filament_notices["p1"] == message
    await _status(pr, 50, 40)                 # still short: no second warning
    assert len(heard["spool_short"]) == 1


async def test_it_weighs_again_only_when_the_print_moves_on(wired):
    pr, loaded, heard = wired
    await _start(pr)
    reads = loaded["reads"]
    await _status(pr, 11, 9)
    await _status(pr, 12, 9.5)                # the same 5 % and 10 g step
    await _status(pr, 14, 9.9)
    assert loaded["reads"] == reads + 1
    await _status(pr, 15, 9.9)                # the next 5 %
    await _status(pr, 16, 10)                 # the next 10 g
    assert loaded["reads"] == reads + 3


async def test_a_print_short_from_the_start_is_not_warned_about_twice(wired):
    pr, loaded, heard = wired
    loaded["spools"] = [dict(WHITE_PLA, remaining_g=60)]
    await _start(pr)
    assert len(heard["spool_short"]) == 1     # the start check (#141)
    await _status(pr, 30, 24)
    assert len(heard["spool_short"]) == 1


async def test_a_spool_going_under_the_threshold_mid_print_publishes_spool_low_once(wired):
    pr, loaded, heard = wired
    await _start(pr)                          # 100 g, threshold 50
    await _status(pr, 40, 32)                 # 68 g left
    assert heard["spool_low"] == []
    await _status(pr, 65, 52)                 # 48 g left
    assert heard["spool_low"] == [{"spool_id": 1, "name": "White PLA", "remaining_g": 48, "estimated": True}]
    await _status(pr, 90, 72)
    assert len(heard["spool_low"]) == 1


async def test_spool_low_reads_as_a_notification():
    title, body = notify._render("spool_low", "CC1", {"spool_id": 1, "name": "White PLA",
                                                      "remaining_g": 48, "estimated": True})
    assert (title, body) == ("CC1 — Spool almost empty", "White PLA has about 48 g left.")


async def test_the_card_shows_what_is_left_now_until_the_print_ends(wired):
    pr, loaded, heard = wired
    await _start(pr)
    await _status(pr, 40, 32)
    assert state.spool_estimates["p1"] == {"1": 68}
    state.publish("print_ended", printer_id="p1", printer=pr.to_dict())
    await _settle()
    assert "p1" not in state.spool_estimates


async def test_a_print_without_slicer_figures_is_followed_too(wired):
    pr, loaded, heard = wired
    pr.planned = None
    await _start(pr)
    await _status(pr, 25, 30)                 # the pace says 120 g in all, 90 to come; 70 left
    assert state.spool_estimates["p1"] == {"1": 70}
    assert len(heard["spool_short"]) == 1


async def test_a_print_already_running_when_spooler_starts_is_followed_too(wired):
    pr, loaded, heard = wired
    loaded["spools"] = [dict(WHITE_PLA, id=2, name="Spare PLA", remaining_g=10)]
    await _status(pr, 25, 20)                 # no print_started seen
    assert len(heard["spool_short"]) == 1


async def test_a_reading_from_before_a_spool_change_is_dropped(wired, monkeypatch):
    """The checks for one printer run one at a time; one whose spools changed
    while Spoolman answered does not land on top of the newer state."""
    pr, loaded, heard = wired
    await _start(pr)
    real = spool_watch._read_now

    def slow(printer, d):
        out = real(printer, d)
        # the spool is swapped while this reading is in flight
        asyncio.run_coroutine_threadsafe(spool_watch.on_spools_changed({"printer_id": "p1"}), loop).result()
        return out

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(spool_watch, "_read_now", slow)
    await _status(pr, 40, 32)
    assert "p1" not in state.spool_estimates  # dropped …
    monkeypatch.setattr(spool_watch, "_read_now", real)
    await _status(pr, 41, 33)                 # … and weighed again at the next update
    assert state.spool_estimates["p1"] == {"1": 67}


async def test_two_updates_at_once_are_weighed_one_after_the_other(wired, monkeypatch):
    pr, loaded, heard = wired
    await _start(pr)
    inside, most = [0], [0]
    real = spool_watch._read_now

    def counted(printer, d):
        inside[0] += 1
        most[0] = max(most[0], inside[0])
        try:
            import time
            time.sleep(0.02)
            return real(printer, d)
        finally:
            inside[0] -= 1

    monkeypatch.setattr(spool_watch, "_read_now", counted)
    pr.progress, pr.used = 40, 32
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    pr.progress, pr.used = 50, 40
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _settle()
    assert most[0] == 1
    assert state.spool_estimates["p1"] == {"1": 60}     # the later one is what stays


def test_the_canonical_state_carries_the_estimate_or_null():
    from printers.base import PrinterConnection
    p = PrinterConnection("p9", "192.0.2.9", "CC1")
    assert p.to_dict()["spool_estimates"] is None
    state.spool_estimates["p9"] = {"1": 68}
    assert p.to_dict()["spool_estimates"] == {"1": 68}
