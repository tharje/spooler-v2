"""#141: a print that starts on a spool with too little left for it is
warned about, also when it does not come from the queue. A warning only:
Spooler cannot stop a print it did not start."""

import asyncio
import threading

import pytest

from notify import channels
import gcode
import job_queue
import notify
import state

WHITE_PLA = {"name": "White PLA", "material": "PLA", "remaining_g": 40}


# ── the check (pure) ─────────────────────────────────────────────────────────

def test_a_spool_with_less_than_the_print_needs_is_too_short():
    meta = {"filament_type": "PLA"}
    assert job_queue.shortfall_at_start(meta, 55, "CC1", [WHITE_PLA]) == (
        "Too little filament: White PLA in CC1 has 40 g left, this print needs 55 g.")


def test_enough_on_the_spool_or_on_another_of_the_material_is_fine():
    meta = {"filament_type": "PLA"}
    assert job_queue.shortfall_at_start(meta, 30, "CC1", [WHITE_PLA]) is None
    assert job_queue.shortfall_at_start(meta, 55, "CC1", [WHITE_PLA, dict(WHITE_PLA, remaining_g=300)]) is None


def test_it_cannot_tell_without_a_planned_figure_spools_or_weights():
    meta = {"filament_type": "PLA"}
    assert job_queue.shortfall_at_start(meta, None, "CC1", [WHITE_PLA]) is None    # a slicer-direct file
    assert job_queue.shortfall_at_start(meta, 55, "CC1", []) is None
    assert job_queue.shortfall_at_start(meta, 55, "CC1", [dict(WHITE_PLA, remaining_g=None)]) is None


def test_another_material_loaded_is_not_its_business():
    # the print is already running on whatever feeds it; a material mismatch is
    # the queue's warning before a start, not a guess about the amount here
    assert job_queue.shortfall_at_start({"filament_type": "PETG"}, 55, "CC1", [WHITE_PLA]) is None


# A multicolour file names each tool's material, colour and grams; the spools
# have theirs in Spoolman. A tool is matched to the loaded spools of its
# material with a close colour (the Canvas auto-link's rule).
TWO_COLOURS = {"filament_type": "PLA;PLA", "filament_colour": "#FFFFFF;#000000", "filament_used_g_tools": [40.0, 15.0]}
WHITE = {"name": "White PLA", "material": "PLA", "color_hex": "FFFFFF", "remaining_g": 300}
BLACK = {"name": "Black PLA", "material": "PLA", "color_hex": "000000", "remaining_g": 8}


def test_a_multicolour_print_is_checked_per_colour():
    assert job_queue.shortfall_at_start(TWO_COLOURS, 55, "CC2", [WHITE, BLACK]) == (
        "Too little filament: Black PLA in CC2 has 8 g left, this print needs 15 g.")
    assert job_queue.shortfall_at_start(TWO_COLOURS, 55, "CC2", [WHITE, dict(BLACK, remaining_g=200)]) is None


def test_a_colour_no_loaded_spool_has_is_not_guessed_at():
    red = dict(BLACK, color_hex="C00000", remaining_g=1)
    assert job_queue.shortfall_at_start(TWO_COLOURS, 55, "CC2", [WHITE, red]) is None


def test_tools_of_the_same_colour_add_up():
    meta = {"filament_type": "PLA;PLA", "filament_colour": "#FFFFFF;#FFFFFF", "filament_used_g_tools": [30.0, 30.0]}
    assert job_queue.shortfall_at_start(meta, 60, "CC2", [dict(WHITE, remaining_g=50)]) == (
        "Too little filament: White PLA in CC2 has 50 g left, this print needs 60 g.")


def test_every_short_colour_is_named():
    spools = [dict(WHITE, remaining_g=10), BLACK]
    assert job_queue.shortfall_at_start(TWO_COLOURS, 55, "CC2", spools) == (
        "Too little filament: White PLA in CC2 has 10 g left, this print needs 40 g; "
        "Black PLA in CC2 has 8 g left, this print needs 15 g.")


def test_the_queue_still_words_its_own_warning_for_a_job():
    job = {"material": None, "gcode_filament_type": "PLA", "print_info": {"filament_g": 55, "color_map": []}}
    assert job_queue.filament_problem(job, "CC1", [WHITE_PLA]) == (
        "Too little filament: White PLA in CC1 has 40 g left, the job needs 55 g.")


# ── the channel (print_started → warning and card notice) ────────────────────

class Printer:
    id = "p1"
    name = "CC1"
    print_id = "a"

    def print_context(self):
        return {"print_id": self.print_id}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "filename": "tree.gcode", "filament_planned_g": 55.0}


@pytest.fixture
def wired(monkeypatch):
    state.reset_subscriptions()
    channels.wire()
    state.printers["p1"] = Printer()
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"filament_type": "PLA"} if name == "tree.gcode" else {})
    monkeypatch.setattr(job_queue, "loaded_spools", lambda printer: [WHITE_PLA])
    seen = []

    async def spy(payload):
        seen.append(payload)

    state.subscribe("spool_short", spy)
    yield seen
    state.printers.pop("p1", None)
    state.filament_notices.clear()
    state.reset_subscriptions()


async def _wait_for(cond, timeout=2.0):
    async def _poll():
        while not cond():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_poll(), timeout)


async def test_a_short_spool_at_start_is_announced_and_shown_on_the_card(wired):
    pr = state.printers["p1"]
    state.publish("print_started", printer_id="p1", printer=pr.to_dict())
    await _wait_for(lambda: wired)

    message = "Too little filament: White PLA in CC1 has 40 g left, this print needs 55 g."
    assert wired[0]["data"]["message"] == message
    assert state.filament_notices["p1"] == message


async def test_the_card_notice_goes_when_the_print_ends(wired):
    state.filament_notices["p1"] = "Too little filament: …"
    await state.publish_now("print_ended", printer_id="p1", data={"end_state": "complete"})
    assert "p1" not in state.filament_notices


async def test_a_new_print_with_enough_clears_an_old_notice(wired, monkeypatch):
    state.filament_notices["p1"] = "Too little filament: …"
    monkeypatch.setattr(job_queue, "loaded_spools", lambda printer: [dict(WHITE_PLA, remaining_g=500)])
    await state.publish_now("print_started", printer_id="p1", printer=state.printers["p1"].to_dict())
    await _wait_for(lambda: "p1" not in state.filament_notices)
    assert wired == []


def _slow_check(monkeypatch, result):
    """check_print_start that waits until released, as Spoolman can."""
    release = threading.Event()

    def check(printer, filename, need_g):
        release.wait(2)
        return result
    monkeypatch.setattr(job_queue, "check_print_start", check)
    return release


async def test_a_check_that_returns_after_the_print_ended_leaves_no_notice(wired, monkeypatch):
    release = _slow_check(monkeypatch, "Too little filament: …")
    pr = state.printers["p1"]
    state.publish("print_started", printer_id="p1", printer=pr.to_dict(), data={"print_id": "a"})
    await asyncio.sleep(0.05)
    pr.print_id = None                                   # cancelled while Spoolman was slow
    await state.publish_now("print_ended", printer_id="p1", data={"end_state": "cancelled"})
    release.set()
    await asyncio.sleep(0.2)
    assert "p1" not in state.filament_notices
    assert wired == []


async def test_a_late_check_does_not_clear_the_notice_of_a_newer_print(wired, monkeypatch):
    release = _slow_check(monkeypatch, None)
    pr = state.printers["p1"]
    state.publish("print_started", printer_id="p1", printer=pr.to_dict(), data={"print_id": "a"})
    await asyncio.sleep(0.05)
    pr.print_id = "b"
    state.filament_notices["p1"] = "Too little filament: the newer print"
    release.set()
    await asyncio.sleep(0.2)
    assert state.filament_notices["p1"] == "Too little filament: the newer print"


def test_the_notification_names_the_printer_and_the_shortfall():
    title, body = notify._render("spool_short", "CC1", {"message": "Too little filament: White PLA …"})
    assert title == "CC1 — Too little filament"
    assert body == "Too little filament: White PLA …"
    assert notify.EVENT_SETTING["spool_short"] == "spool_low"      # the same switch as a low spool


def test_the_canonical_state_carries_the_card_notice():
    from printers.base import PrinterConnection
    p = PrinterConnection("p9", "192.0.2.9", "CC1")
    assert p.to_dict()["filament_notice"] is None
    state.filament_notices["p9"] = "Too little filament: …"
    try:
        assert p.to_dict()["filament_notice"] == "Too little filament: …"
    finally:
        state.filament_notices.pop("p9", None)
