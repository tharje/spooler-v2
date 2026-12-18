"""canvas_autolink.py — a changed Canvas slot links the one matching spool.

Slot records below are the shapes a real CC2 reported (firmware 02.01.01.07
and 02.01.01.13): a genuine Elegoo tag, a custom tag in Elegoo's layout, and
slots set by hand on the printer (preset colors).
"""

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import canvas_autolink
from notify import channels
import features
import spoolman
import state
import tray_links

GRAY_PLA = {"material": "PLA", "name": "PLA", "brand": "ELEGOO", "color": "#747C7E",
            "min_temp": 190, "max_temp": 230}
RAINBOW = {"material": "PLA", "name": "", "brand": "ELEGOO", "color": "#5B4BB0",
           "min_temp": 210, "max_temp": 240}
RAPID_RED = {"material": "PETG", "name": "RAPID PETG", "brand": "ELEGOO", "color": "#F72221",
             "min_temp": 230, "max_temp": 260}
BLACK_PETG = {"material": "PETG", "name": "RAPID PETG", "brand": "ELEGOO", "color": "#000000",
              "min_temp": 230, "max_temp": 260}

INDEX = {
    5:  {"material": "PLA", "color_hex": "747c7e", "archived": False},
    19: {"material": "PLA", "color_hex": "5B4BB0", "archived": False},
    15: {"material": "PETG", "color_hex": "F72221", "archived": False},
    1:  {"material": "PETG", "color_hex": "000000", "archived": False},
    22: {"material": "PETG Basic", "color_hex": "000000", "archived": False},
    40: {"material": "PLA", "color_hex": "5B4BB0", "archived": True},
}


def _payload(pid, *slots, status=1, capabilities=("canvas_records",)):
    trays = [{"id": i, "status": status, **s} for i, s in enumerate(slots) if s is not None]
    return {"printer_id": pid, "printer": {"capabilities": list(capabilities),
                                           "canvas": {"active_tray": -1, "trays": trays}}}


@pytest.fixture
def env(monkeypatch):
    canvas_autolink.reset()
    features.set_enabled("canvas_autolink", True)
    monkeypatch.setattr(state, "tray_map", {})
    monkeypatch.setattr(state, "printers", {})
    monkeypatch.setattr(tray_links, "save_tray_map", lambda m: None)
    # Offline: a test that checks the Spoolman location patches these itself.
    monkeypatch.setattr(tray_links, "spoolman_set_location", lambda sid, pid: None)
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: None)
    index = dict(INDEX)
    calls = {"fetch": 0, "links": [], "sent": [], "index": index}

    async def nobody(msg):
        calls["sent"].append(msg)

    async def quiet(*a, **k):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)
    monkeypatch.setattr(state, "publish_now", quiet)

    def fetch():
        calls["fetch"] += 1
        if calls.get("down"):
            raise OSError("Spoolman down")
        return index
    monkeypatch.setattr(canvas_autolink.spoolman, "fetch_spool_index", fetch)

    real = tray_links.set_tray_link_held

    async def recording(pid, tray_id, spool_id, **kw):
        calls["links"].append((pid, str(tray_id), spool_id, kw.get("release_previous", True),
                               kw.get("mode")))
        return await real(pid, tray_id, spool_id, **kw)
    monkeypatch.setattr(canvas_autolink, "set_tray_link_held", recording)
    return calls


# ── the pieces ───────────────────────────────────────────────────────────────

def test_colors_are_compared_without_case_or_hash():
    assert canvas_autolink.norm_color("5b4bb0") == "#5B4BB0"
    assert canvas_autolink.norm_color("#5B4BB0") == "#5B4BB0"
    assert canvas_autolink.norm_color("") is None
    assert canvas_autolink.norm_color("#12345") is None
    assert canvas_autolink.norm_color("5b4bb0ff") == "#5B4BB0"     # Spoolman's alpha byte
    assert canvas_autolink.norm_color("5B4BB0F") is None


@pytest.mark.parametrize("slot, spool, match", [
    ("PLA", "PLA", True),
    ("PLA", "PLA+", True),
    ("PLA", "PLA-CF", True),
    ("PLA", "Silk PLA", True),
    ("PLA-CF", "PLA-CF", True),
    ("PLA-CF", "Elegoo PLA-CF", True),
    ("PLA-CF", "PLA", False),
    ("PETG-CF", "PETG", False),
    ("PETG", "PETG Basic", True),
    ("PA", "PPA", False),
    ("PA", "PA6-CF", False),
    ("PC", "PCTG", False),
    ("PLA", "PETG", False),
    ("PLA", None, False),
])
def test_material_is_a_word_of_the_spools_material(slot, spool, match):
    assert canvas_autolink.material_matches(slot, spool) is match


def test_an_incomplete_record_has_no_identity():
    assert canvas_autolink.identity({"material": "PLA", "color": ""}) is None
    assert canvas_autolink.identity({"material": "", "color": "#FFFFFF"}) is None


def test_candidates_skip_archived_spools_and_use_every_color_of_a_multicolor_filament():
    assert canvas_autolink.candidates(RAINBOW, INDEX) == [19]
    silk = {7: {"material": "PLA+", "color_hex": None, "multi_color_hexes": "D4AF37,5B4BB0"}}
    assert canvas_autolink.candidates(RAINBOW, silk) == [7]


def test_a_wider_material_is_a_tie_not_a_lower_ranked_match():
    index = {1: {"material": "PLA", "color_hex": "000000"},
             2: {"material": "PLA Matte", "color_hex": "000000"}}
    assert canvas_autolink.candidates(dict(GRAY_PLA, color="#000000"), index) == [1, 2]


def test_a_spool_spoolman_counts_as_empty_still_ties():
    index = {5: {"material": "PLA", "color_hex": "747C7E", "remaining_g": 0},
             6: {"material": "PLA", "color_hex": "747C7E", "remaining_g": 812.0}}
    assert canvas_autolink.candidates(GRAY_PLA, index) == [5, 6]


# ── reacting to slot changes ─────────────────────────────────────────────────

async def test_the_first_look_links_nothing(env):
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert env["links"] == [] and env["fetch"] == 0


PLA_PLUS_WHITE = {"material": "PLA+", "name": "PLA+", "brand": "ELEGOO", "color": "#F6F6F6",
                  "min_temp": 200, "max_temp": 230}


async def test_a_restart_keeps_a_link_the_first_record_agrees_with(env):
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {"p": {"0": 5}} and env["links"] == []


async def test_a_restart_drops_a_link_the_first_record_contradicts(env):
    """The printer says the slot holds a white PLA+ roll, not the linked black one."""
    features.set_enabled("canvas_autolink", False)      # off still means the truth
    state.tray_map["p"] = {"0": 4}
    env["index"][4] = {"material": "PLA+", "color_hex": "000000", "archived": False}
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert state.tray_map == {"p": {}}


async def test_a_restart_relinks_a_contradicted_slot_when_auto_link_is_on(env):
    state.tray_map["p"] = {"0": 4}
    env["index"][4] = {"material": "PLA+", "color_hex": "000000", "archived": False}
    env["index"][41] = {"material": "PLA+", "color_hex": "F6F6F6", "archived": False}
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert state.tray_map == {"p": {"0": 41}}


async def test_a_restart_relinks_as_a_swap_without_unlinking_first(env):
    """The old link is still known when the new one is made, so a print that is
    running keeps its old usage instead of moving all of it to the new spool."""
    state.tray_map["p"] = {"0": 4}
    env["index"][4] = {"material": "PLA+", "color_hex": "000000", "archived": False}
    env["index"][41] = {"material": "PLA+", "color_hex": "F6F6F6", "archived": False}
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert env["links"] == [("p", "0", 41, True, "swap")]


async def test_a_restart_keeps_the_links_when_spoolman_is_down(env):
    state.tray_map["p"] = {"0": 4}
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert state.tray_map == {"p": {"0": 4}}


async def test_a_change_the_link_contradicts_is_dropped_with_auto_link_off(env):
    features.set_enabled("canvas_autolink", False)
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {}}


async def test_a_pulled_spool_is_dropped_with_auto_link_off_too(env):
    """The same physical action gives the same result whichever way the toggle is set:
    the slot reported empty, and the close record that came back is not the old spool."""
    features.set_enabled("canvas_autolink", False)
    env["index"][50] = {"material": "PLA", "color_hex": "7A8182", "archived": False}
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, status=0))
    await canvas_autolink.on_status(_payload("p", dict(RAINBOW, color="#7A8182")))
    assert state.tray_map == {"p": {}}


async def test_a_change_is_checked_again_when_spoolman_returns_with_auto_link_off(env, monkeypatch):
    features.set_enabled("canvas_autolink", False)
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {"0": 5}}
    env["down"] = False
    monkeypatch.setattr(canvas_autolink, "_retry_after", {})   # the retry window has passed
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {}}


async def test_a_scan_that_matches_one_spool_links_it(env):
    await canvas_autolink.on_status(_payload("p", None, None, None, RAINBOW))
    await canvas_autolink.on_status(_payload("p", None, None, None, GRAY_PLA))
    assert state.tray_map == {"p": {"3": 5}}


async def test_a_slot_seen_for_the_first_time_after_startup_is_only_remembered(env):
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, RAINBOW))
    assert env["links"] == []


async def test_a_tie_links_nothing_and_clears_a_spool_of_another_material(env):
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    assert state.tray_map == {"p": {}}             # spools 1 and 22 are both black PETG
    assert state.tray_choices == {"p": {"0": [1, 22]}}


async def test_a_far_color_change_drops_the_link_and_asks(env):
    """The printer reports another colour: the linked spool is not in the slot."""
    state.tray_map["p"] = {"0": 15}
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    assert state.tray_map == {"p": {}}
    assert state.tray_choices == {"p": {"0": [1, 22]}}


async def test_a_preset_color_close_to_one_spool_links_it(env):
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, color="#898989")))
    assert state.tray_map == {"p": {"0": 5}}       # 6.6 from #747C7E


async def test_two_close_colors_are_a_tie(env, monkeypatch):
    index = {**INDEX, 7: {"material": "PLA", "color_hex": "808080", "archived": False}}
    monkeypatch.setattr(spoolman, "fetch_spool_index", lambda: index)
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, color="#898989")))
    assert not state.tray_map.get("p") and state.tray_choices == {"p": {"0": [5, 7]}}


def test_an_exact_color_beats_a_close_one():
    """A tag reports its filament's own color, so a scan stays exact."""
    index = {15: INDEX[15], 16: {"material": "PETG", "color_hex": "ED2C2C"}}
    assert canvas_autolink.candidates(RAPID_RED, index) == [15]
    assert canvas_autolink.candidates(dict(RAPID_RED, color="#F02828"), index) == [15, 16]


def test_still_fits_needs_a_known_unarchived_match():
    assert canvas_autolink.still_fits(GRAY_PLA, INDEX[5])
    assert not canvas_autolink.still_fits(GRAY_PLA, INDEX[40])    # archived
    assert not canvas_autolink.still_fits(GRAY_PLA, None)         # gone from Spoolman
    assert not canvas_autolink.still_fits(GRAY_PLA, INDEX[15])    # another material and color


async def test_a_tie_that_includes_the_linked_spool_keeps_it(env):
    state.tray_map["p"] = {"0": 22}
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    await canvas_autolink.on_status(_payload("p", dict(BLACK_PETG, min_temp=235)))
    assert state.tray_map == {"p": {"0": 22}} and env["links"] == []


# ── asking when several spools match (#140: "it asks and only shows the matching spools")

def _card(pid):
    printer = MagicMock()
    printer.to_dict.side_effect = lambda: {"id": pid, "tray_choices": dict(state.tray_choices.get(pid) or {})}
    state.printers[pid] = printer


async def test_a_tie_asks_on_the_card_with_only_the_matching_spools(env):
    _card("p")
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    assert state.tray_choices == {"p": {"0": [1, 22]}}
    cards = [m for m in env["sent"] if m["type"] == "printer_update"]
    assert cards[-1]["printer"]["tray_choices"] == {"0": [1, 22]}


async def test_a_tie_that_includes_the_linked_spool_still_asks(env):
    state.tray_map["p"] = {"0": 22}
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    await canvas_autolink.on_status(_payload("p", dict(BLACK_PETG, min_temp=235)))
    assert state.tray_choices == {"p": {"0": [1, 22]}} and state.tray_map == {"p": {"0": 22}}


async def test_linking_the_slot_by_hand_answers_the_question(env):
    _card("p")
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    env["sent"].clear()
    await tray_links.set_tray_link("p", 0, 22)
    assert state.tray_choices == {} and state.tray_map == {"p": {"0": 22}}
    assert {"type": "printer_update", "printer": {"id": "p", "tray_choices": {}}} in env["sent"]


async def test_linking_the_active_tray_tells_a_printing_printer(env):
    calls = []
    printer = MagicMock()
    printer._tray_link_changed.side_effect = (
        lambda tray_id, spool_id, previous, mode: calls.append((str(tray_id), spool_id, previous, mode)))
    state.printers["p"] = printer

    await tray_links.set_tray_link("p", 0, 22)

    assert calls == [("0", 22, None, None)]
    calls.clear()
    await tray_links.set_tray_link("p", 0, 22, mode="correct")
    assert calls == [("0", 22, 22, "correct")]
    calls.clear()
    await tray_links.set_tray_link("p", 0, 22, mode="swap")
    assert calls == [("0", 22, 22, "swap")]


async def test_auto_link_adopts_a_first_tag_and_swaps_a_replacement(env):
    calls = []
    printer = MagicMock()
    printer._tray_link_changed.side_effect = (
        lambda tray_id, spool_id, previous, mode: calls.append((str(tray_id), spool_id, previous, mode)))
    state.printers["p"] = printer

    await canvas_autolink.on_status(_payload("p", RAPID_RED))     # watching
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert calls[-1] == ("0", 5, None, "correct")        # first tag: takes the unknown usage

    calls.clear()
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    assert calls[-1] == ("0", 15, 5, "swap")             # replaced spool: splits at the link


async def test_a_hand_link_made_while_auto_link_works_stays_answered(env, monkeypatch):
    # Auto-link pauses inside its first link (slot 2 gets spool 5); a Link
    # Spool for slot 1 arrives then. Auto-link's question for slot 1 must not
    # come back after the person has answered it.
    await canvas_autolink.on_status(_payload("p", RAPID_RED, RAINBOW))
    paused, go = asyncio.Event(), asyncio.Event()

    async def slow_first(*a, **k):
        if not paused.is_set():
            paused.set()
            await go.wait()
    monkeypatch.setattr(state, "publish_now", slow_first)
    auto = asyncio.create_task(canvas_autolink.on_status(_payload("p", BLACK_PETG, GRAY_PLA)))
    await paused.wait()
    by_hand = asyncio.create_task(tray_links.set_tray_link("p", 0, 22))
    for _ in range(5):
        await asyncio.sleep(0)
    go.set()
    await asyncio.gather(auto, by_hand)
    assert state.tray_map == {"p": {"0": 22, "1": 5}}
    assert state.tray_choices == {}


async def test_unlinking_the_slot_by_hand_answers_it_too(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED, GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG, GRAY_PLA))
    await tray_links.set_tray_link("p", 0, None)
    assert state.tray_choices == {}


async def test_a_link_to_another_slot_leaves_the_question(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED, GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG, GRAY_PLA))
    await tray_links.set_tray_link("p", 1, 5)
    assert state.tray_choices == {"p": {"0": [1, 22]}}


async def test_the_slot_changing_to_one_match_drops_the_question(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    assert state.tray_choices == {} and state.tray_map == {"p": {"0": 15}}


async def test_the_slot_changing_to_no_match_drops_the_question(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    await canvas_autolink.on_status(_payload("p", dict(BLACK_PETG, color="#123456")))
    assert state.tray_choices == {}


async def test_two_slots_claiming_one_spool_ask_about_it(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED, RAPID_RED))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, GRAY_PLA))
    assert state.tray_choices == {"p": {"0": [5], "1": [5]}}
    await tray_links.set_tray_link("p", 1, 5)
    assert state.tray_choices == {"p": {"0": [5]}}


async def test_turning_it_off_drops_the_questions(env):
    _card("p")
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    features.set_enabled("canvas_autolink", False)
    env["sent"].clear()
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    assert state.tray_choices == {}
    assert env["sent"][-1]["printer"]["tray_choices"] == {}


async def test_no_match_clears_the_link_the_new_record_rules_out(env, monkeypatch):
    """A PETG spool unloaded, the slot set to a PLA by hand, then loaded:
    keeping the old link would book the print to the PETG spool."""
    released = []
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: released.append(sid))
    state.tray_map["p"] = {"0": 15}
    unknown = dict(GRAY_PLA, color="#FF00FF")
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", unknown))
    await _drain()
    assert state.tray_map == {"p": {}} and released == [15]


async def test_a_cleared_spool_that_moved_to_another_slot_is_not_released(env, monkeypatch):
    released = []
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: released.append(sid))
    state.tray_map["p"] = {"0": 5}
    unknown = dict(BLACK_PETG, color="#FF00FF")
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, RAINBOW))
    await canvas_autolink.on_status(_payload("p", unknown, GRAY_PLA))
    await _drain()
    assert state.tray_map == {"p": {"1": 5}} and released == []


async def test_a_status_change_alone_is_not_a_slot_change(env):
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, status=1))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, status=2))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, status=0))
    assert env["fetch"] == 0 and env["links"] == []


async def test_a_manual_link_stays_until_the_slot_changes_again(env):
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    state.tray_map["p"] = {"0": 15}                 # set by hand, on purpose
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {"p": {"0": 15}}
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {"0": 19}}


async def test_an_already_linked_spool_is_not_linked_again(env):
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert env["links"] == []


async def test_a_spool_scanned_into_another_slot_leaves_the_old_one(env):
    state.tray_map["p"] = {"3": 5}
    await canvas_autolink.on_status(_payload("p", RAINBOW, None, None, GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, None, None, GRAY_PLA))
    assert state.tray_map == {"p": {"0": 5}}
    # The spool's Spoolman location is being set for its new slot: the old
    # slot must not release it.
    assert ("p", "3", None, False, None) in env["links"]


async def test_a_spool_scanned_into_another_printer_leaves_the_first(env):
    state.tray_map["a"] = {"1": 5}
    await canvas_autolink.on_status(_payload("b", RAINBOW))
    await canvas_autolink.on_status(_payload("b", GRAY_PLA))
    assert state.tray_map == {"a": {}, "b": {"0": 5}}


async def test_a_spool_linked_under_an_odd_tray_key_is_still_unlinked(env):
    state.tray_map["x"] = {"left": 5}
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {"x": {}, "p": {"0": 5}}


async def test_two_slots_changing_to_the_same_spool_link_neither(env):
    await canvas_autolink.on_status(_payload("p", RAPID_RED, RAPID_RED))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, GRAY_PLA))
    assert env["links"] == []


async def test_a_cleared_record_keeps_the_link(env):
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, color="")))
    assert state.tray_map == {"p": {"0": 5}} and env["fetch"] == 1


async def test_a_record_that_blanks_and_comes_back_is_not_a_scan(env):
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    state.tray_map["p"] = {"0": 19}                 # set by hand
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, material="", color="")))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {"p": {"0": 19}} and env["fetch"] == 0


async def test_a_tag_scanned_into_an_empty_slot_links(env):
    empty = {"material": "", "name": "", "brand": "", "color": "", "min_temp": 0, "max_temp": 0}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, None, None, empty))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, None, None, RAINBOW))
    assert state.tray_map == {"p": {"3": 19}}


async def test_spoolman_down_leaves_the_change_for_link_spool(env, caplog):
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))   # inside the retry window
    assert env["links"] == [] and env["fetch"] == 1
    assert "link it with Link Spool" in caplog.text


async def test_a_change_is_checked_again_once_spoolman_returns(env, monkeypatch):
    """A failed check keeps the change pending instead of forgetting the record."""
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {}
    env["down"] = False
    monkeypatch.setattr(canvas_autolink, "_retry_after", {})   # the retry window has passed
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert state.tray_map == {"p": {"0": 5}}


async def test_a_failed_check_waits_before_asking_spoolman_again(env):
    """Status arrives every second or two; a Spoolman that is down must not be hammered."""
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    for _ in range(3):
        await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert env["fetch"] == 1


async def test_a_record_field_spooler_adds_later_counts_as_a_change(env):
    """A custom tag may differ from another only in a field the canonical
    record doesn't carry yet (the tag's filament code): it still counts."""
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, code="0x0013")))
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, code="0x0014")))
    assert state.tray_map == {"p": {"0": 5}}


async def test_two_slots_swapping_spools_release_neither(env, monkeypatch):
    released = []
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: released.append(sid))
    state.tray_map["p"] = {"0": 5, "1": 15}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, RAPID_RED))
    await canvas_autolink.on_status(_payload("p", RAPID_RED, GRAY_PLA))
    for _ in range(20):
        await asyncio.sleep(0.01)                   # releases run on the executor
    assert state.tray_map == {"p": {"0": 15, "1": 5}}
    assert released == []


async def test_two_slots_swapping_spools_of_one_material_swap_their_links(env):
    """Both colours are contradicted at once, so each slot takes the other's spool."""
    state.tray_map["p"] = {"0": 5, "1": 19}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, RAINBOW))
    await canvas_autolink.on_status(_payload("p", RAINBOW, GRAY_PLA))
    assert state.tray_map == {"p": {"0": 19, "1": 5}}
    assert state.tray_choices == {}


async def test_an_archived_linked_spool_is_cleared_not_asked_about(env):
    env["index"][15] = dict(INDEX[15], archived=True)
    state.tray_map["p"] = {"0": 15}
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", BLACK_PETG))
    assert state.tray_map == {"p": {}} and state.tray_choices == {"p": {"0": [1, 22]}}


async def test_a_close_color_on_a_linked_slot_asks(env):
    """Close isn't exact: it may be the linked spool set to a preset color."""
    env["index"][50] = {"material": "PLA", "color_hex": "7A8182", "archived": False}
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", dict(RAINBOW, color="#7A8182")))
    assert state.tray_map == {"p": {"0": 5}} and state.tray_choices == {"p": {"0": [5, 50]}}


async def test_off_means_off_and_turning_it_on_does_not_relink_an_old_record(env):
    """Turning auto-link back on applies to the next change, not to a record it has
    already seen; a contradiction was dropped while it was off."""
    features.set_enabled("canvas_autolink", False)
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert env["links"] == [] and env["fetch"] == 0
    features.set_enabled("canvas_autolink", True)
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))   # nothing changed
    assert env["links"] == []
    await canvas_autolink.on_status(_payload("p", RAINBOW))     # the next change links
    assert state.tray_map == {"p": {"0": 19}}


async def test_a_printer_whose_slot_records_were_never_tested_is_not_watched(env):
    """A CC1's Canvas also reports slots, but nobody has tested what makes its
    records change: a change there links nothing."""
    await canvas_autolink.on_status(_payload("p", RAINBOW, capabilities=()))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, capabilities=()))
    assert env["links"] == [] and env["fetch"] == 0


def test_it_is_off_until_switched_on_and_needs_spoolman():
    assert features.is_enabled("canvas_autolink") is False
    features.set_enabled("canvas_autolink", True)
    features.set_enabled("spoolman", False)
    assert features.is_enabled("canvas_autolink") is False


# ── wired the way server startup wires it ────────────────────────────────────

async def test_the_channel_is_wired_through_the_bus(env):
    channels.wire()
    state.publish("status_update", printer_id="p", printer=_payload("p", RAINBOW)["printer"])
    await _drain()
    state.publish("status_update", printer_id="p", printer=_payload("p", GRAY_PLA)["printer"])
    await _drain()
    assert state.tray_map == {"p": {"0": 5}}


async def _drain():
    for _ in range(20):
        await asyncio.sleep(0.01)


# ── Spoolman's contract: a multicolor filament ───────────────────────────────

@patch("spoolman.urllib.request.urlopen")
def test_the_spool_index_carries_spoolmans_multicolor_field(mock_urlopen):
    """Spoolman returns a multicolor filament with color_hex null and its
    colors as one comma-separated string (FilamentResponse.multi_color_hexes)."""
    resp = MagicMock()
    resp.__enter__.return_value.read.return_value = json.dumps([{
        "id": 11, "remaining_weight": 900.0, "initial_weight": 1000.0, "archived": False,
        "filament": {"material": "PLA+", "name": "Silk Dual-Color", "color_hex": None,
                     "multi_color_hexes": "FF2020,D4AF37", "multi_color_direction": "coaxial",
                     "vendor": {"name": "SUNLU"}},
    }]).encode()
    mock_urlopen.return_value = resp
    index = spoolman.fetch_spool_index()
    assert index[11]["multi_color_hexes"] == "FF2020,D4AF37"
    assert canvas_autolink.candidates({"material": "PLA", "color": "#D4AF37"}, index) == [11]


# ── the printer's own messages, captured from a CC2 ──────────────────────────

PUSHES = json.loads((Path(__file__).parent / "fixtures" / "cc2_canvas_6000.json").read_text())["pushes"]


@pytest.fixture
def cc2(env):
    """Feeds the captured pushes, by name, through the CC2 driver and the wired
    channel. The spools are the ones in slot 4 at the time."""
    from printers.cc2 import CC2Connection

    class _Msg:
        def __init__(self, data):
            self.topic = "elegoo/SN123/api_status"
            self.payload = json.dumps(data).encode()

    p = CC2Connection("cc2", "10.0.0.5", "Test CC2")
    p.connected, p._mqtt_serial, p._mqtt_client_id, p._mqtt_registered = True, "SN123", "cli1", True
    p._update_filament_density = lambda: None
    channels.wire()
    env["index"].update({30: {"material": "PLA+", "color_hex": "000000", "archived": False},
                         31: {"material": "PLA+", "color_hex": "9B6A4D", "archived": False}})

    async def feed(*names):
        for name in names:
            push = next(x for x in PUSHES if x["what"].startswith(name + ":"))
            await p._handle_mqtt_message(_Msg(push["message"]))
            await _drain()
    return feed


async def test_a_black_set_on_a_cc2_screen_links_its_spool(env, cc2):
    await cc2("before", "black")
    assert state.tray_map == {"cc2": {"3": 30}}


async def test_a_tag_scanned_on_a_cc2_links_its_spool(env, cc2):
    await cc2("black", "brown")
    assert state.tray_map == {"cc2": {"3": 31}}


async def test_a_tag_scanned_without_pulling_the_spool_relinks_the_new_one(env, cc2):
    """PLA+ Black set on the screen, then a RAPID Brown tag scanned with no spool
    pulled: the printer reports brown, so the black link is not kept."""
    await cc2("before", "black", "brown")
    assert state.tray_map == {"cc2": {"3": 31}}
    assert state.tray_choices == {}


async def test_a_spool_swapped_on_a_cc2_links_the_new_one(env, cc2, monkeypatch):
    """The slot reported empty before its new record: the linked spool was
    pulled out, so its link is cleared and the close yellow is linked."""
    released = []
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: released.append(sid))
    env["index"][32] = {"material": "PLA", "color_hex": "FFEE40", "archived": False}
    state.tray_map["cc2"] = {"3": 31}
    await cc2("brown", "pulled", "inserted", "preset")
    assert state.tray_map == {"cc2": {"3": 32}} and state.tray_choices == {}
    assert released == [31]


async def test_a_cc2_slot_set_on_the_screen_relinks_the_matching_spool(env, cc2):
    env["index"][32] = {"material": "PLA", "color_hex": "FFEE40", "archived": False}
    state.tray_map["cc2"] = {"3": 31}
    await cc2("brown", "preset")
    assert state.tray_map == {"cc2": {"3": 32}}
    assert state.tray_choices == {}


async def test_pulling_a_spool_and_putting_one_back_changes_no_link(env, cc2):
    """No new record, so nothing is known about the spool now in the slot."""
    state.tray_map["cc2"] = {"3": 31}
    await cc2("brown", "pulled", "inserted")
    assert state.tray_map == {"cc2": {"3": 31}} and env["fetch"] == 1


async def test_an_empty_slot_is_forgotten_once_its_record_changes(env):
    """The empty state counts for the next record only, not a later one."""
    state.tray_map["p"] = {"0": 5}
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA, status=0))
    await canvas_autolink.on_status(_payload("p", dict(GRAY_PLA, min_temp=200)))
    assert state.tray_map == {"p": {"0": 5}}          # the same spool, re-set
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {"0": 19}} and state.tray_choices == {}


async def test_loading_and_unloading_on_a_cc2_changes_no_link(env, cc2):
    state.tray_map["cc2"] = {"3": 31}
    await cc2("brown", "load", "unload")
    assert state.tray_map == {"cc2": {"3": 31}} and env["fetch"] == 1


# ── follow-ups from the #280 review (2026-12-14) ────────────────────────────

async def test_a_first_look_waits_for_spoolman(env, monkeypatch):
    """A Spoolman down at startup must not skip the stored-link check."""
    state.tray_map["p"] = {"0": 4}
    env["index"][4] = {"material": "PLA+", "color_hex": "000000", "archived": False}
    env["index"][41] = {"material": "PLA+", "color_hex": "F6F6F6", "archived": False}
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert state.tray_map == {"p": {"0": 4}}          # not checked yet
    env["down"] = False
    monkeypatch.setattr(canvas_autolink, "_retry_after", {})
    await canvas_autolink.on_status(_payload("p", PLA_PLUS_WHITE))
    assert state.tray_map == {"p": {"0": 41}}         # the pending first look relinked


async def test_a_first_look_waits_for_spoolman_with_auto_link_off(env, monkeypatch):
    features.set_enabled("canvas_autolink", False)
    state.tray_map["p"] = {"0": 5}
    env["down"] = True
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {"0": 5}}
    env["down"] = False
    monkeypatch.setattr(canvas_autolink, "_retry_after", {})
    await canvas_autolink.on_status(_payload("p", RAINBOW))
    assert state.tray_map == {"p": {}}


async def test_a_failed_apply_backs_off_instead_of_retrying_every_status(env, monkeypatch, caplog):
    calls = {"apply": 0}

    async def boom(*args, **kwargs):
        calls["apply"] += 1
        raise RuntimeError("store down")

    monkeypatch.setattr(canvas_autolink, "_apply", boom)
    await canvas_autolink.on_status(_payload("p", RAPID_RED))
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert calls["apply"] == 1 and env["fetch"] == 1
    for _ in range(3):
        await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert calls["apply"] == 1 and env["fetch"] == 1   # inside the window: no retries
    assert "applying a slot change failed" in caplog.text
    monkeypatch.setattr(canvas_autolink, "_retry_after", {})
    await canvas_autolink.on_status(_payload("p", GRAY_PLA))
    assert calls["apply"] == 2 and env["fetch"] == 2   # once the window ends, it tries again
