"""T22: filament deductions that survive Spoolman being down, repeated end
messages, restarts, counters that go backwards and spool changes."""

import asyncio

import pytest

import config
import features
import ledger
import persistence
import printers.base as base
import printaccount
import state
from printaccount import PrintAccounting
from printers.base import PrinterConnection
from persistence import filament_mm_to_grams


def filament_g(mm, density=1.24):
    return filament_mm_to_grams(mm, density)

NOW = 1_760_000_000


class FakeSpoolman:
    """Stands in for Spoolman: records what it actually applied."""
    def __init__(self):
        self.applied = []
        self.script = []          # outcomes to hand out first, then "ok"
        self.calls = 0

    def use(self, spool_id, grams):
        self.calls += 1
        out = self.script.pop(0) if self.script else {"outcome": "ok", "result": {"id": spool_id}}
        if out["outcome"] == "ok":
            self.applied.append((spool_id, grams))
        return out


def never(printer_id):
    return ("none", None)


@pytest.fixture
def sm():
    return FakeSpoolman()


def add(spool=12, grams=41.3, hid="h1", **kw):
    return ledger.add(hid, "p1", spool, grams, grams * 330, now=NOW, **kw)


# ── delivery ─────────────────────────────────────────────────────────────────

def test_spoolman_down_then_up_sends_exactly_once(sm):
    add()
    sm.script = [{"outcome": "error", "message": "Could not reach Spoolman (ConnectionRefusedError)"}]
    assert ledger.process_due(sm.use, never, now=NOW) == 1
    e = ledger.get("h1:12")
    assert e["status"] == "failed" and e["attempts"] == 1 and "Spoolman" in e["last_error"]
    assert sm.applied == []
    assert ledger.process_due(sm.use, never, now=NOW + 5) == 0           # backing off: not due yet
    assert ledger.process_due(sm.use, never, now=NOW + 31) == 1
    assert ledger.get("h1:12")["status"] == "sent" and ledger.get("h1:12")["sent_at"]
    assert sm.applied == [(12, 41.3)]
    assert ledger.process_due(sm.use, never, now=NOW + 99999) == 0       # sent entries are never sent again
    assert sm.calls == 2 and len(sm.applied) == 1


def test_backoff_grows_then_settles_at_an_hour(sm):
    add()
    waits = []
    t = NOW
    for _ in range(6):
        sm.script = [{"outcome": "error", "message": "down"}]
        ledger.process_due(sm.use, never, now=t)
        e = ledger.get("h1:12")
        waits.append(e["next_try_at"] - t)
        t = e["next_try_at"]
    assert waits == [30, 120, 600, 3600, 3600, 3600]


def test_same_print_and_spool_can_only_be_recorded_once(sm):
    assert add() is True
    assert add() is False                           # a repeated end message
    assert add(spool=13) is True                    # another spool of the same print is fine
    ledger.process_due(sm.use, never, now=NOW)
    assert len(sm.applied) == 2 and ledger.summary() == {"unsent": 0, "attention": 0}


def test_pending_entry_is_sent_after_a_restart(sm):
    add()
    assert ledger.recover_interrupted() == 0        # "pending" is not "interrupted"
    ledger.process_due(sm.use, never, now=NOW + 1)  # what the sender does after startup
    assert sm.applied == [(12, 41.3)]


def test_spool_deleted_in_spoolman_fails_readably_without_fast_retries(sm):
    add()
    sm.script = [{"outcome": "not_found", "message": "Spoolman has no spool with id 12 (was it deleted?)"}]
    ledger.process_due(sm.use, never, now=NOW)
    e = ledger.get("h1:12")
    assert e["status"] == "failed" and "no spool with id 12" in e["last_error"]
    assert e["next_try_at"] - NOW >= 3600
    assert ledger.process_due(sm.use, never, now=NOW + 600) == 0
    assert sm.calls == 1


def test_unknown_outcome_waits_for_a_person_and_is_never_resent(sm):
    add()
    sm.script = [{"outcome": "uncertain", "message": "Spoolman did not answer after the request was sent"}]
    ledger.process_due(sm.use, never, now=NOW)
    e = ledger.get("h1:12")
    assert e["status"] == "failed" and e["next_try_at"] is None
    assert ledger.process_due(sm.use, never, now=NOW + 10 ** 7) == 0
    assert sm.calls == 1 and ledger.summary()["attention"] == 1
    assert ledger.retry_now("h1:12")                # the person decides
    ledger.process_due(sm.use, never, now=NOW + 10 ** 7)
    assert sm.applied == [(12, 41.3)]


def test_entry_interrupted_mid_send_is_held_not_resent_after_restart(sm):
    add()
    assert ledger.mark_sending("h1:12")             # ... Spooler dies here
    assert ledger.mark_sending("h1:12") is None     # nobody else can claim it meanwhile
    assert ledger.recover_interrupted() == 1
    e = ledger.get("h1:12")
    assert e["status"] == "failed" and e["next_try_at"] is None and "not known whether Spoolman" in e["last_error"]
    assert ledger.process_due(sm.use, never, now=NOW + 10 ** 7) == 0 and sm.calls == 0


def test_retry_and_discard(sm):
    add()
    sm.script = [{"outcome": "error", "message": "down"}]
    ledger.process_due(sm.use, never, now=NOW)
    assert ledger.retry_now("h1:12") and ledger.get("h1:12")["next_try_at"] == 0
    assert ledger.discard("h1:12", "Discarded by the user")
    assert ledger.get("h1:12")["status"] == "discarded"
    assert not ledger.discard("h1:12", "again") and not ledger.retry_now("h1:12")
    assert ledger.process_due(sm.use, never, now=NOW + 10 ** 7) == 0 and sm.applied == []


def test_summary_flags_entries_needing_attention(sm):
    add()
    for i in range(ledger.ATTENTION_AFTER):
        sm.script = [{"outcome": "error", "message": "down"}]
        ledger.process_due(sm.use, never, now=NOW + i * 4000)
    assert ledger.summary() == {"unsent": 1, "attention": 1}


def test_unknown_spool_uses_the_printers_spool_at_send_time(sm):
    add(spool=None, location="CC2")
    assert ledger.process_due(sm.use, lambda pid: ("unreachable", None), now=NOW) == 1
    assert ledger.get("h1:none")["status"] == "failed" and sm.calls == 0
    assert ledger.process_due(sm.use, lambda pid: ("found", 77), now=NOW + 31) == 1
    assert sm.applied == [(77, 41.3)] and ledger.get("h1:none")["spool_id"] == 77
    add(spool=None, hid="h2")
    ledger.process_due(sm.use, never, now=NOW)
    e = ledger.get("h2:none")
    assert e["status"] == "failed" and "No spool is assigned" in e["last_error"] and e["next_try_at"] - NOW >= 3600


def test_a_discarded_entry_can_be_dismissed_from_the_list(sm):
    add()
    assert not ledger.dismiss("h1:12")                    # still waiting: dismissing is not allowed, discard first
    assert ledger.discard("h1:12", "x") and ledger.dismiss("h1:12")
    assert ledger.get("h1:12")["status"] == "dismissed" and not ledger.dismiss("h1:12")
    assert ledger.process_due(sm.use, never, now=NOW + 10 ** 7) == 0 and sm.applied == []


def test_old_sent_and_discarded_entries_are_forgotten_after_90_days(sm):
    add(); add(hid="h2"); add(hid="h3")
    ledger.process_due(sm.use, never, now=NOW)                  # all three sent
    ledger.discard("h2:12", "x") or None
    assert ledger.cleanup(now=NOW + 89 * 86400) == 0
    assert ledger.cleanup(now=NOW + 91 * 86400) == 3
    assert ledger.all_entries() == []


def test_unsent_entries_are_never_forgotten():
    add()
    assert ledger.cleanup(now=NOW + 500 * 86400) == 0 and len(ledger.unsent()) == 1


def test_ledger_file_is_private(tmp_path):
    add()
    assert (tmp_path / "spoolman_ledger.json").stat().st_mode & 0o077 == 0


def test_after_send_hook_gets_the_spoolman_reply(sm):
    add()
    seen = []
    ledger.process_due(sm.use, never, on_sent=lambda e, r: seen.append((e["spool_id"], r)), now=NOW)
    assert seen == [(12, {"id": 12})]


# ── per-print accounting ─────────────────────────────────────────────────────

def test_counter_going_backwards_is_a_reset_not_negative_use():
    a = PrintAccounting(current_spool=1)
    a.observe(100.0)
    assert a.observe(20.0) is True                  # printer counter reset
    a.observe(50.0)
    assert a.total_mm() == 150.0 and a.finish() == {1: 150.0}


def test_small_dips_in_an_estimated_figure_are_noise():
    a = PrintAccounting(current_spool=1)
    a.observe(1000.0)
    assert a.observe(990.0) is False                # CC2's figure is an estimate
    assert a.total_mm() == 1000.0
    a.observe(1200.0)
    assert a.finish() == {1: 1200.0}


@pytest.mark.parametrize("before,dip,after,end", [
    (71503.0, 59153.0, 59708.0, 0.0),   # #62: CC2 raised its time-left estimate mid-print
    (51816.0, 48711.0, 49233.0, 0.0),   # #61
])
def test_an_estimate_corrected_downwards_is_not_counted_twice(before, dip, after, end):
    a = PrintAccounting(current_spool=1)
    a.observe(before)
    assert a.observe(dip) is False                  # not a reset: the first part must not be carried
    a.observe(after)
    assert a.observe(end) is True                   # the printer's zero after the print is a reset
    assert a.finish() == {1: before}                # used to be before + after, nearly double


def test_spool_change_splits_usage_at_the_moment_of_the_change():
    a = PrintAccounting(current_spool=1)
    a.observe(100.0); a.switch_spool(2)
    a.observe(250.0); a.switch_spool(1)
    a.observe(300.0)
    assert a.finish() == {1: 150.0, 2: 150.0}       # 0-100 and 250-300 on spool 1; 100-250 on spool 2
    b = PrintAccounting(current_spool=1)
    b.observe(80.0); b.switch_spool(1)              # "changing" to the same spool changes nothing
    assert b.finish() == {1: 80.0}


def test_accounting_round_trips_through_the_state_file():
    a = PrintAccounting(current_spool=None, start_spool=9, filename="x.gcode", started_at=NOW)
    a.observe(100.0); a.switch_spool(3); a.observe(40.0)
    printaccount.save_active("p1", a)
    b = printaccount.load_active("p1")
    assert (b.print_id, b.current_spool, b.start_spool, b.filename) == (a.print_id, 3, 9, "x.gcode")
    assert b.total_mm() == a.total_mm() and b.per_spool == {None: 100.0}
    printaccount.clear_active("p1")
    assert printaccount.load_active("p1") is None and printaccount.load_active("nobody") is None


# ── the printer object ───────────────────────────────────────────────────────

@pytest.fixture
def make_printer(monkeypatch):
    sent = []

    async def broadcast(msg):
        sent.append(msg)
    monkeypatch.setattr(state, "broadcast_to_browsers", broadcast)
    monkeypatch.setattr(base, "get_spool_density", lambda pid: 1.24)
    monkeypatch.setattr(state, "tray_map", {"pid1": {"0": 1, "1": 2}})

    def make():
        p = PrinterConnection("pid1", "10.0.0.5", "Bench")
        p.connected = True
        p.emitted = []
        # bus-level recorder: every published event name lands here (the
        # notify formatting path is exercised elsewhere)
        import notify
        for ev in notify.MESSAGES:
            state.subscribe(ev, lambda payload, ev=ev, p=p: p.emitted.append(ev))

        async def noop(on):
            p.light.append(on)
        p.light = []
        p._auto_light = noop

        async def nopic(entry_id):
            pass
        p._save_print_picture = nopic
        return p
    make.sent = sent
    return make


def status(p, code, extrusion=0, tray=None, **extra):
    s = {"PrintInfo": {"Status": code, "TotalExtrusion": extrusion, "Filename": "a.gcode", **extra}}
    if tray is not None:
        s["canvas_info"] = {"active_tray_id": tray, "canvas_list": [{"canvas_id": 0}]}
    p.status = s


def entries_by_spool():
    return {e["spool_id"]: e for e in ledger.all_entries()}


@pytest.mark.asyncio
async def test_print_with_a_spool_change_is_split_between_the_spools(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 3300, tray=0); await p._check_print_transition()
    status(p, 13, 3300, tray=1); p._on_tray_change(2)                 # the change
    status(p, 13, 9900, tray=1); await p._check_print_transition()
    status(p, 9, 9900, tray=1); await p._check_print_transition()
    e = entries_by_spool()
    assert set(e) == {1, 2}
    assert e[1]["mm"] == 3300 and e[2]["mm"] == 6600
    assert e[1]["id"].endswith(":1") and e[1]["history_id"] == e[2]["history_id"]
    h = persistence.load_history()[0]
    assert h["id"] == e[1]["history_id"]


@pytest.mark.asyncio
async def test_correcting_a_wrong_link_moves_the_whole_print_to_the_right_spool(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 1000, tray=0); await p._check_print_transition()

    state.tray_map["pid1"]["0"] = 2               # the UI says 1 was the wrong spool
    p._tray_link_changed(0, 2, previous=1, mode="correct")

    status(p, 13, 2000, tray=0); await p._check_print_transition()
    status(p, 9, 2000, tray=0); await p._check_print_transition()

    e = entries_by_spool()
    assert set(e) == {2} and e[2]["mm"] == 2000


@pytest.mark.asyncio
async def test_a_spool_swapped_mid_print_takes_only_the_rest(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 1000, tray=0); await p._check_print_transition()

    state.tray_map["pid1"]["0"] = 2               # the person swapped the physical spool
    p._tray_link_changed(0, 2, previous=1, mode="swap")

    status(p, 13, 2000, tray=0); await p._check_print_transition()
    status(p, 9, 2000, tray=0); await p._check_print_transition()

    e = entries_by_spool()
    assert e[1]["mm"] == 1000 and e[2]["mm"] == 1000


@pytest.mark.asyncio
async def test_a_link_to_another_tray_does_not_change_the_print(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 1000, tray=0); await p._check_print_transition()

    state.tray_map["pid1"]["1"] = 3               # a different slot, not the one feeding
    p._tray_link_changed(1, 3, mode="correct")

    status(p, 13, 2000, tray=0); await p._check_print_transition()
    status(p, 9, 2000, tray=0); await p._check_print_transition()

    e = entries_by_spool()
    assert set(e) == {1} and e[1]["mm"] == 2000


@pytest.mark.asyncio
async def test_a_spool_linked_after_an_unlinked_start_takes_the_whole_print(make_printer):
    p = make_printer()
    state.tray_map["pid1"] = {}

    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 1000, tray=0); await p._check_print_transition()

    state.tray_map["pid1"]["0"] = 2
    p._tray_link_changed(0, 2, mode="correct")

    status(p, 13, 2000, tray=0); await p._check_print_transition()
    status(p, 9, 2000, tray=0); await p._check_print_transition()

    e = entries_by_spool()
    assert set(e) == {2} and e[2]["mm"] == 2000


@pytest.mark.asyncio
async def test_a_link_without_a_mode_leaves_the_running_print_alone(make_printer):
    """An API or MQTT caller was not asked whether the old link was wrong, so
    it must not move a running print's usage."""
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 1000, tray=0); await p._check_print_transition()

    state.tray_map["pid1"]["0"] = 2
    p._tray_link_changed(0, 2, previous=1)        # no mode

    status(p, 13, 2000, tray=0); await p._check_print_transition()
    status(p, 9, 2000, tray=0); await p._check_print_transition()

    e = entries_by_spool()
    assert set(e) == {1} and e[1]["mm"] == 2000


@pytest.mark.asyncio
async def test_single_material_print_queues_one_deduction_for_the_spool_at_the_printer(make_printer, monkeypatch):
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "found", "spool_id": 5})
    p = make_printer()
    status(p, 0); await p._check_print_transition()
    status(p, 13, 0); await p._check_print_transition()
    status(p, 9, 4000); await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] == 5 and e["status"] == "pending" and e["mm"] == 4000


@pytest.mark.asyncio
async def test_spoolman_unreachable_at_the_end_still_queues_the_deduction(make_printer, monkeypatch):
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "unreachable"})
    p = make_printer()
    status(p, 0); await p._check_print_transition()
    status(p, 13, 0); await p._check_print_transition()
    status(p, 9, 4000); await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] is None and e["status"] == "pending" and e["location"] == "Bench"


@pytest.mark.asyncio
async def test_spool_seen_at_the_start_is_the_target_when_spoolman_is_down_at_the_end(make_printer, monkeypatch):
    info = {"status": "found", "spool_id": 8}
    monkeypatch.setattr(base, "last_spool_info", lambda pid: dict(info))
    p = make_printer()
    status(p, 0); await p._check_print_transition()
    status(p, 13, 0); await p._check_print_transition()
    await asyncio.sleep(0.05)                       # the start-of-print lookup
    assert p._acct.start_spool == 8
    info.clear(); info["status"] = "unreachable"
    status(p, 9, 4000); await p._check_print_transition()
    assert ledger.all_entries()[0]["spool_id"] == 8


@pytest.mark.asyncio
async def test_unlinked_slot_is_recorded_as_discarded_with_the_reason(make_printer):
    p = make_printer()
    status(p, 0, tray=3); await p._check_print_transition()
    status(p, 13, 0, tray=3); await p._check_print_transition()
    status(p, 9, 1000, tray=3); await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] is None and e["status"] == "discarded" and "No spool is linked" in e["last_error"]
    assert ledger.summary()["unsent"] == 0


@pytest.mark.asyncio
async def test_spoolman_switched_off_creates_no_entries_but_keeps_old_ones(make_printer):
    add()
    features.set_enabled("spoolman", False)
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 9, 1000, tray=0); await p._check_print_transition()
    assert [e["id"] for e in ledger.all_entries()] == ["h1:12"]


@pytest.mark.asyncio
async def test_a_repeated_end_message_gives_no_second_deduction(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    acct = p._acct
    status(p, 9, 2000, tray=0); await p._check_print_transition()
    await p._check_print_transition()               # polling and push both delivering "complete"
    assert len(ledger.all_entries()) == 1
    # and even if the same record were written again, the id refuses it
    assert not ledger.add(acct.print_id, "pid1", 1, 6.5, 2000)


@pytest.mark.asyncio
async def test_restart_mid_print_neither_loses_nor_repeats_filament(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 100, tray=0); await p._check_print_transition()
    status(p, 13, 100, tray=1); p._on_tray_change(2)              # a swap, 100 mm on spool 1
    status(p, 13, 150, tray=1); await p._check_print_transition()
    p._save_accounting(force=True)
    print_id = p._acct.print_id

    q = make_printer()                                            # --- Spooler restarts ---
    status(q, 13, 150, tray=1); await q._check_print_transition()
    assert q._acct.print_id == print_id and q._acct.current_spool == 2
    assert q.emitted == [] and q.light == []                      # not announced as a new print
    status(q, 13, 300, tray=1); await q._check_print_transition()
    status(q, 9, 300, tray=1); await q._check_print_transition()
    e = entries_by_spool()
    assert e[1]["mm"] == 100 and e[2]["mm"] == 200                # 300 in total, nothing twice
    assert persistence.load_history()[0]["id"] == print_id


@pytest.mark.asyncio
async def test_the_light_goes_off_when_a_print_ends_even_if_spooler_restarted_during_it(make_printer):
    import asyncio
    p = make_printer()
    status(p, 13, 150, tray=0); await p._check_print_transition()
    p._save_accounting(force=True)
    q = make_printer()                                            # --- Spooler restarts ---
    status(q, 13, 150, tray=0); await q._check_print_transition()
    status(q, 9, 300, tray=0); await q._check_print_transition()
    await asyncio.sleep(0)
    assert q.light == [False]


@pytest.mark.asyncio
async def test_the_light_is_turned_off_if_the_print_ended_while_spooler_was_off(make_printer):
    import asyncio
    p = make_printer()
    a = PrintAccounting(current_spool=1, filename="a.gcode")
    a.observe(500.0)
    printaccount.save_active("pid1", a)
    status(p, 9, 1800, tray=0); await p._check_print_transition()   # restarted after it completed
    await asyncio.sleep(0)
    assert p.light == [False]


@pytest.mark.asyncio
async def test_restart_mid_print_with_no_saved_state_adopts_the_print_quietly(make_printer):
    q = make_printer()
    status(q, 13, 400, tray=0); await q._check_print_transition()
    assert q.emitted == [] and q.light == [] and q._print_start_time is None
    status(q, 9, 900, tray=0); await q._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] == 1 and e["mm"] == 900                  # the printer's per-print total, as before
    assert persistence.load_history()[0]["started_at"] is None


@pytest.mark.asyncio
async def test_print_that_ended_while_spooler_was_off_is_not_lost(make_printer):
    p = make_printer()
    a = PrintAccounting(current_spool=1, filename="a.gcode")
    a.observe(500.0)
    printaccount.save_active("pid1", a)
    status(p, 0, tray=0); await p._check_print_transition()      # first thing seen after restart: idle
    [e] = ledger.all_entries()
    assert e["spool_id"] == 1 and e["mm"] == 500 and "not running" in e["note"]
    assert printaccount.load_active("pid1") is None
    # It also gets the history entry it never had, with the deduction attached.
    h = persistence.load_history()[0]
    assert h["id"] == a.print_id and h["filament_mm"] == 500
    assert h["spools"][0]["id"] == 1


@pytest.mark.asyncio
async def test_counter_reset_in_a_running_print_adds_up(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 800, tray=0); await p._check_print_transition()
    status(p, 13, 50, tray=0); await p._check_print_transition()   # counter dropped
    status(p, 9, 250, tray=0); await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["mm"] == 1050                                          # 800 before the reset + the new count (250), never negative
    assert persistence.load_history()[0]["filament_mm"] == 1050     # the history agrees


@pytest.mark.asyncio
async def test_active_state_file_is_cleared_when_the_print_ends(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    assert printaccount.load_active("pid1") is not None
    status(p, 9, 100, tray=0); await p._check_print_transition()
    assert printaccount.load_active("pid1") is None and p._acct is None


# ── HTTP ─────────────────────────────────────────────────────────────────────

class _Req:
    def __init__(self, path):
        self.path, self.out = path, None

    def _read_body(self):
        return b""

    def _json(self, data, code=200):
        self.out = (code, data)

    def _ledger_changed(self):
        pass


def test_ledger_http_actions_and_gating(sm):
    import http_handler
    add()
    sm.script = [{"outcome": "error", "message": "down"}]
    ledger.process_due(sm.use, never, now=NOW)
    r = _Req("/api/spoolman-ledger")
    http_handler.SPHandler._handle_ledger_list(r)
    assert r.out[0] == 200 and r.out[1]["summary"]["unsent"] == 1 and r.out[1]["items"][0]["id"] == "h1:12"

    r = _Req("/api/spoolman-ledger/h1:12/retry")
    http_handler.SPHandler._handle_ledger_action(r, "retry")
    assert r.out == (200, {"ok": True}) and ledger.get("h1:12")["next_try_at"] == 0
    r = _Req("/api/spoolman-ledger/h1:12")
    http_handler.SPHandler._handle_ledger_action(r, "discard")
    assert r.out == (200, {"ok": True}) and ledger.get("h1:12")["status"] == "discarded"
    r = _Req("/api/spoolman-ledger/nope")
    http_handler.SPHandler._handle_ledger_action(r, "discard")
    assert r.out[0] == 404
    assert http_handler.SPHandler._handle_ledger_list._feature_gate == "spoolman"
    assert http_handler.SPHandler._handle_ledger_action._feature_gate == "spoolman"


@pytest.mark.asyncio
async def test_print_that_finished_while_spooler_was_off_uses_the_printers_final_figure(make_printer):
    p = make_printer()
    a = PrintAccounting(current_spool=1, filename="a.gcode")
    a.observe(500.0)                                              # all that was saved before the stop
    printaccount.save_active("pid1", a)
    status(p, 9, 1800, tray=0); await p._check_print_transition() # restarted after it completed: printer still says 1800
    [e] = ledger.all_entries()
    assert e["mm"] == 1800


@pytest.mark.asyncio
async def test_a_different_file_running_after_restart_flushes_the_old_print_and_starts_fresh(make_printer):
    p = make_printer()
    a = PrintAccounting(current_spool=1, filename="old.gcode")
    a.observe(500.0)
    printaccount.save_active("pid1", a)
    status(p, 13, 40, tray=0); await p._check_print_transition()  # a.gcode is running now
    [e] = ledger.all_entries()
    assert e["mm"] == 500 and "not running" in e["note"]          # the old print still counted
    assert p._acct.print_id != a.print_id and p._acct.filename == "a.gcode"


@pytest.mark.asyncio
async def test_missing_filename_after_restart_still_resumes_the_saved_print(make_printer):
    a = PrintAccounting(current_spool=1, filename="a.gcode")
    a.observe(500.0)
    printaccount.save_active("pid1", a)
    q = make_printer()
    q.status = {"PrintInfo": {"Status": 13, "TotalExtrusion": 600, "Filename": ""}}
    await q._check_print_transition()
    assert q._acct.print_id == a.print_id and q._acct.total_mm() == 600


@pytest.mark.asyncio
async def test_shutdown_saves_the_running_prints_figures(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 30, tray=0); await p._check_print_transition()   # too little for a throttled save
    status(p, 13, 45, tray=0)
    p.save_accounting_now()
    assert printaccount.load_active("pid1").total_mm() == 45


@pytest.mark.asyncio
async def test_print_that_ends_from_a_busy_status_is_still_recorded(make_printer):
    """The printer's last status before idle was not 'printing' (e.g. 15 'preparing'): the print still ended."""
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 700, tray=0); await p._check_print_transition()
    status(p, 15, 0, tray=0); await p._check_print_transition()     # busy, counter shows 0
    status(p, 0, 0, tray=0); await p._check_print_transition()      # idle
    [e] = ledger.all_entries()
    assert e["mm"] == 700
    assert persistence.load_history()[0]["filament_mm"] == 700
    assert printaccount.load_active("pid1") is None


def test_filament_counted_before_a_slot_is_active_goes_to_the_first_spool():
    a = PrintAccounting(current_spool=None)         # print starts while the printer reports no active slot (-1)
    a.observe(4600.0); a.switch_spool(5, from_idle=True)
    a.observe(4700.0)
    assert a.finish() == {5: 4700.0}                # not {None: 4600, 5: 100}
    b = PrintAccounting(current_spool=None)
    b.observe(300.0); b.switch_spool(5)             # an unlinked slot that was really feeding stays unknown
    b.observe(400.0)
    assert b.finish() == {None: 300.0, 5: 100.0}
    c = PrintAccounting(current_spool=3)
    c.observe(100.0); c.switch_spool(None); c.observe(150.0); c.switch_spool(5, from_idle=True)
    assert c.finish() == {3: 100.0, None: 50.0}     # only the gap at the very start is reassigned


@pytest.mark.asyncio
async def test_a_stopped_print_does_not_take_the_printers_closing_estimate(make_printer):
    p = make_printer()
    p.estimated_filament = True                                        # as on the CC2
    status(p, 0, tray=1); await p._check_print_transition()
    status(p, 13, 0, tray=1); await p._check_print_transition()
    status(p, 13, 600, tray=1); await p._check_print_transition()
    status(p, 14, 42000, tray=1); await p._check_print_transition()    # stopped; closing figure = whole-file estimate
    assert persistence.load_history()[0]["filament_mm"] == 600
    assert sum(e["mm"] for e in ledger.all_entries()) == 600


@pytest.mark.asyncio
async def test_no_spool_assigned_to_a_trayless_printer_is_discarded_with_the_reason(make_printer, monkeypatch):
    """A trayless printer (Prusa/Moonraker) whose Spoolman assignment is gone:
    the deduction must not silently land on 'unknown spool, pending' — it is
    discarded with the readable reason, like an unlinked tray slot."""
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "none"})
    p = make_printer()
    p.status = {"PrintInfo": {"Status": 0, "TotalExtrusion": 0, "Filename": "a.gcode"}}
    await p._check_print_transition()
    p.status = {"PrintInfo": {"Status": 13, "TotalExtrusion": 0, "Filename": "a.gcode"}}
    await p._check_print_transition()
    p.status = {"PrintInfo": {"Status": 9, "TotalExtrusion": 4000, "Filename": "a.gcode"}}
    await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] is None
    assert e["status"] == "discarded"
    assert "No spool is assigned to this printer" in (e.get("reason") or e.get("last_error") or "")


async def test_a_tiny_deduction_with_no_density_is_skipped_not_queued(make_printer, monkeypatch):
    """grams <= 0 (no density known): nothing is queued, nothing is kicked."""
    monkeypatch.setattr(base, "get_spool_density", lambda pid: 0.0)
    p = make_printer()
    p.status = {"PrintInfo": {"Status": 0, "TotalExtrusion": 0, "Filename": "a.gcode"}}
    await p._check_print_transition()
    p.status = {"PrintInfo": {"Status": 13, "TotalExtrusion": 0, "Filename": "a.gcode"}}
    await p._check_print_transition()
    p.status = {"PrintInfo": {"Status": 9, "TotalExtrusion": 4000, "Filename": "a.gcode"}}
    await p._check_print_transition()
    assert ledger.all_entries() == []


@pytest.mark.asyncio
async def test_the_end_of_a_print_does_not_file_the_tail_as_no_spool(make_printer):
    """A CC2 stops reporting an active slot (-1) when the print finishes. That
    is not a spool change: the filament feeding the extruder is the same, so
    the last millimetres must stay with that spool. Treating it as a switch to
    None filed a small "discarded · no spool is linked" residue on every print
    (0.3 g and 0.4 g observed on two real prints)."""
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 3000, tray=0); await p._check_print_transition()
    status(p, 13, 3000, tray=-1); p._on_tray_change(None)      # completion clears the slot
    status(p, 9, 3300, tray=-1); await p._check_print_transition()

    [e] = ledger.all_entries()
    assert e["spool_id"] == 1 and e["status"] == "pending"
    assert e["mm"] == 3300
    assert persistence.load_history()[0]["filament_mm"] == 3300


# ── deductions during a print (#142) ─────────────────────────────────────────
# At 1.24 g/cm³ on 1.75 mm filament, 50 g is about 16 760 mm.

def booked_mm_by_spool():
    """What the ledger will deduct per spool, partial and final entries
    together (a discarded entry deducts nothing)."""
    out: dict = {}
    for e in ledger.all_entries():
        if e["status"] != "discarded":
            out[e["spool_id"]] = out.get(e["spool_id"], 0) + e["mm"]
    return out


async def settle():
    """Let the bus deliver: the ledger is a consumer of the printer's events."""
    loop = asyncio.get_running_loop()
    while pending := [t for t in state._dispatched if t.get_loop() is loop and not t.done()]:
        await asyncio.gather(*pending)


@pytest.mark.asyncio
async def test_a_long_print_deducts_while_it_is_still_printing(make_printer):
    config.set("spoolman.deduct_every_g", 50)          # parts of 50 g, not the default
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition()

    await settle()
    [part] = ledger.all_entries()                     # still printing, 60 g used
    assert part["spool_id"] == 1 and part["mm"] == 20000 and part["status"] == "pending"
    assert part["id"] == f"{p._acct.print_id}:1:1"

    status(p, 13, 30000, tray=0); await p._check_print_transition()
    status(p, 9, 30000, tray=0); await p._check_print_transition()
    await settle()
    assert booked_mm_by_spool() == {1: 30000}         # the end books only the rest
    final = [e for e in ledger.all_entries() if e["id"] != part["id"]]
    assert [e["mm"] for e in final] == [10000] and final[0]["id"].count(":") == 1


@pytest.mark.asyncio
async def test_correcting_a_link_keeps_a_part_spoolman_has_and_says_so_in_the_ledger(make_printer, sm):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()   # part 1 -> spool 1
    ledger.process_due(sm.use, never)                                   # Spoolman has it

    state.tray_map["pid1"]["0"] = 2                                     # 1 was the wrong spool
    p._tray_link_changed(0, 2, previous=1, mode="correct"); await settle()
    status(p, 13, 25000, tray=0); await p._check_print_transition()
    status(p, 9, 25000, tray=0); await p._check_print_transition(); await settle()

    # Spoolman can't take the part back: it stays on 1, and only the rest moves.
    await settle()
    assert booked_mm_by_spool() == {1: 20000, 2: 5000}
    [part] = [e for e in ledger.all_entries() if e["spool_id"] == 1]
    assert part["status"] == "sent" and "59.7 g" in part["check"] and "Spoolman" in part["check"]
    # The print itself used spool 2: that is what its history says.
    assert persistence.load_history()[0]["spools"] == [{"id": 2, "g": round(filament_g(25000), 1)}]


@pytest.mark.asyncio
async def test_correcting_a_link_moves_a_part_spoolman_does_not_have_yet(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()   # pending: Spoolman is down

    state.tray_map["pid1"]["0"] = 2
    p._tray_link_changed(0, 2, previous=1, mode="correct"); await settle()
    [old] = [e for e in ledger.all_entries() if e["spool_id"] == 1]
    assert old["status"] == "discarded" and "spool #2" in old["last_error"] and old["moved_to"] == 2

    q = make_printer()                                  # --- a restart re-adds nothing to spool 1 ---
    status(q, 13, 25000, tray=0); await q._check_print_transition(); await settle()
    status(q, 9, 25000, tray=0); await q._check_print_transition(); await settle()
    assert booked_mm_by_spool() == {2: 25000}


@pytest.mark.asyncio
async def test_the_ledger_is_written_off_the_event_loop(make_printer, monkeypatch):
    import threading
    where = []
    real_add = ledger.add
    monkeypatch.setattr(ledger, "add", lambda *a, **k: where.append(threading.current_thread()) or real_add(*a, **k))
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()
    assert where and threading.main_thread() not in where


@pytest.mark.asyncio
async def test_parts_are_weighed_with_the_density_of_this_print_s_spool(make_printer, monkeypatch):
    p = make_printer()
    p.filament_density = 1.24                                     # what the previous print left
    monkeypatch.setattr(base, "get_spool_density", lambda pid: 1.0)
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    await asyncio.sleep(0.05)                                     # the start looks up the spool
    status(p, 13, 25000, tray=0); await p._check_print_transition(); await settle()
    [part] = ledger.all_entries()
    assert part["grams"] == round(filament_g(25000, 1.0), 2)


@pytest.mark.asyncio
async def test_a_part_whose_state_could_not_be_saved_is_not_sent_yet(make_printer, monkeypatch):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    real_save = base.save_active
    monkeypatch.setattr(base, "save_active", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()
    assert ledger.all_entries() == [] and p._acct.parts == []     # tried again once it can be saved
    monkeypatch.setattr(base, "save_active", real_save)
    status(p, 13, 21000, tray=0); await p._check_print_transition(); await settle()
    assert booked_mm_by_spool() == {1: 21000}


@pytest.mark.asyncio
async def test_a_restart_after_a_part_neither_repeats_nor_loses_it(make_printer, monkeypatch):
    config.set("spoolman.deduct_every_g", 50)          # parts of 50 g, not the default
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    real_add = ledger.add
    monkeypatch.setattr(ledger, "add", lambda *a, **k: False)            # Spooler dies before the ledger write
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()
    monkeypatch.setattr(ledger, "add", real_add)
    await settle()
    assert ledger.all_entries() == [] and len(p._acct.parts) == 1

    q = make_printer()                                                  # --- Spooler restarts ---
    status(q, 13, 21000, tray=0); await q._check_print_transition()
    status(q, 13, 26000, tray=0); await q._check_print_transition()
    status(q, 9, 26000, tray=0); await q._check_print_transition()
    await settle()
    assert booked_mm_by_spool() == {1: 26000}
    assert sorted(e["id"].count(":") for e in ledger.all_entries()) == [1, 2]   # one part, one final


@pytest.mark.asyncio
async def test_with_the_interval_off_only_a_spool_change_deducts_early(make_printer):
    config.set("spoolman.deduct_every_g", 0)
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition()
    await settle()
    assert ledger.all_entries() == []

    status(p, 13, 20000, tray=1); p._on_tray_change(2)
    await settle()
    assert booked_mm_by_spool() == {1: 20000}                 # the outgoing spool, at once
    status(p, 13, 60000, tray=1); await p._check_print_transition()
    await settle()
    assert booked_mm_by_spool() == {1: 20000}


@pytest.mark.asyncio
async def test_a_printer_without_slots_deducts_from_its_spoolman_spool_while_printing(make_printer, monkeypatch):
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "found", "spool_id": 5})
    p = make_printer()
    status(p, 0); await p._check_print_transition()
    status(p, 13, 0); await p._check_print_transition()
    status(p, 13, 20000); await p._check_print_transition()
    await settle()
    assert booked_mm_by_spool() == {5: 20000}
    status(p, 9, 30000); await p._check_print_transition()
    await settle()
    assert booked_mm_by_spool() == {5: 30000}


@pytest.mark.asyncio
async def test_a_printer_without_slots_waits_for_the_end_when_its_spool_is_unknown(make_printer, monkeypatch):
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "unreachable"})
    p = make_printer()
    status(p, 0); await p._check_print_transition()
    status(p, 13, 0); await p._check_print_transition()
    status(p, 13, 20000); await p._check_print_transition()
    await settle()
    assert ledger.all_entries() == []


def test_the_ledger_list_carries_the_sent_parts_of_a_print_still_listed_and_parts_to_check(sm):
    import http_handler
    add(spool=7, grams=50, hid="h1", part=1)
    add(spool=7, grams=50, hid="h2", part=1)
    add(spool=9, grams=5, hid="h3", part=1)
    ledger.process_due(sm.use, never, now=NOW)                     # all three parts sent
    add(spool=7, grams=10, hid="h1")                                # h1's rest is still pending
    ledger.correct_spool("h2", 7, 8)                                # h2's part was the wrong spool
    r = _Req("/api/spoolman-ledger")
    http_handler.SPHandler._handle_ledger_list(r)
    ids = sorted(e["id"] for e in r.out[1]["items"])
    assert ids == ["h1:7", "h1:7:1", "h2:7:1"]                     # not h3, done and nothing to check
    assert r.out[1]["summary"]["unsent"] == 1

    r = _Req("/api/spoolman-ledger/h2:7:1")
    http_handler.SPHandler._handle_ledger_action(r, "discard")     # "Done in Spoolman"
    assert r.out == (200, {"ok": True}) and ledger.get("h2:7:1")["status"] == "sent"
    assert not ledger.get("h2:7:1")["check"]


# ── corrections never risk a second deduction (#340 review) ──────────────────

def _part(spool, status, next_try_at=0, hid="h9", n=1):
    ledger.add(hid, "p1", spool, 20, 6600, part=n, now=NOW)
    eid = f"{hid}:{spool}:{n}"
    ledger._update(eid, lambda e: e.update(status=status, next_try_at=next_try_at))
    return eid


def test_a_correction_moves_a_part_that_failed_and_will_be_retried(sm):
    eid = _part(1, "failed", next_try_at=NOW + 30)
    ledger.correct_spool("h9", 1, 2)
    assert ledger.get(eid)["status"] == "discarded" and ledger.get(eid)["moved_to"] == 2
    assert ledger.get(f"{eid}>2")["status"] == "pending"


def test_a_correction_never_moves_a_part_whose_outcome_is_unknown(sm):
    eid = _part(1, "failed", next_try_at=None)              # Spoolman went silent: it may have it
    ledger.correct_spool("h9", 1, 2)
    e = ledger.get(eid)
    assert e["status"] == "failed" and "spool #1" in e["check"] and ledger.get(f"{eid}>2") is None


def test_a_correction_never_moves_a_part_interrupted_mid_send(sm):
    eid = _part(1, "sending")
    ledger.recover_interrupted()                            # Spooler restarted mid-send
    ledger.correct_spool("h9", 1, 2)
    assert ledger.get(eid)["check"] and ledger.get(f"{eid}>2") is None
    assert [e["id"] for e in ledger.all_entries()] == [eid]


@pytest.mark.asyncio
async def test_a_second_correction_in_one_print_moves_the_part_again(make_printer):
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()   # pending on 1

    state.tray_map["pid1"]["0"] = 2
    p._tray_link_changed(0, 2, previous=1, mode="correct"); await settle()
    state.tray_map["pid1"]["0"] = 3                                     # 2 was wrong too
    p._tray_link_changed(0, 3, previous=2, mode="correct"); await settle()
    status(p, 9, 20000, tray=0); await p._check_print_transition(); await settle()

    assert booked_mm_by_spool() == {3: 20000}
    assert persistence.load_history()[0]["spools"] == [{"id": 3, "g": round(filament_g(20000), 1)}]


# ── filament reliability (#397): density is pinned per print/spool ───────────

def test_accounting_round_trips_pinned_densities():
    a = PrintAccounting(current_spool=1)
    a.pin_density(1, 1.3)
    a.pin_density(None, 1.16)
    printaccount.save_active("p1", a)
    b = printaccount.load_active("p1")
    assert b.density_for(1) == 1.3 and b.density_for(None) == 1.16
    assert b.density_for(2) is None


@pytest.mark.asyncio
async def test_a_spool_density_is_pinned_when_spoolman_goes_down_mid_print(make_printer, monkeypatch):
    config.set("spoolman.deduct_every_g", 50)
    calls = []

    def density(pid):
        calls.append(pid)
        return 1.3 if len(calls) == 1 else None      # start lookup works; end lookup fails

    monkeypatch.setattr(base, "get_spool_density", density)
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "found", "spool_id": 1})
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    await asyncio.sleep(0.05)                         # start-of-print density lookup
    assert p.filament_density == 1.3
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()
    status(p, 9, 30000, tray=0); await p._check_print_transition(); await settle()

    entries = sorted(ledger.all_entries(), key=lambda e: e["mm"], reverse=True)
    assert [(e["spool_id"], e["mm"], e["grams"]) for e in entries] == [
        (1, 20000, filament_g(20000, 1.3)),
        (1, 10000, filament_g(10000, 1.3)),
    ]
    h = persistence.load_history()[0]
    assert h["filament_g"] == filament_g(30000, 1.3)
    assert h["spools"] == [{"id": 1, "g": filament_g(30000, 1.3)}]
    assert p.filament_density == 1.3


@pytest.mark.asyncio
async def test_an_orphaned_print_uses_its_saved_pinned_density_when_spoolman_is_down(make_printer, monkeypatch):
    a = PrintAccounting(current_spool=1, filename="a.gcode")
    a.observe(10000.0)
    a.pin_density(1, 1.3)
    printaccount.save_active("pid1", a)
    monkeypatch.setattr(base, "get_spool_density", lambda pid: None)
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "unreachable"})
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    [e] = ledger.all_entries()
    assert e["spool_id"] == 1 and e["grams"] == filament_g(10000, 1.3)
    h = persistence.load_history()[0]
    assert h["filament_g"] == filament_g(10000, 1.3)
    assert h["spools"] == [{"id": 1, "g": filament_g(10000, 1.3)}]


@pytest.mark.asyncio
async def test_slicer_density_is_used_when_spoolman_is_unavailable_at_start(make_printer, monkeypatch, tmp_path):
    import gcode
    f = tmp_path / "g.gcode"
    f.write_text("; filament used [mm] = 10000\n; filament_density = 1.3\n")
    gcode.meta_for_file(f, "g.gcode")
    monkeypatch.setattr(base, "get_spool_density", lambda pid: None)
    monkeypatch.setattr(base, "last_spool_info", lambda pid: {"status": "unreachable"})
    p = make_printer()
    status(p, 0, tray=0, Filename="g.gcode"); await p._check_print_transition()
    status(p, 13, 0, tray=0, Filename="g.gcode"); await p._check_print_transition()
    await asyncio.sleep(0.05)
    status(p, 13, 10000, tray=0, Filename="g.gcode"); await p._check_print_transition()
    status(p, 9, 10000, tray=0, Filename="g.gcode"); await p._check_print_transition()
    h = persistence.load_history()[0]
    assert h["filament_g"] == filament_g(10000, 1.3)
    assert h["spools"] == [{"id": 1, "g": filament_g(10000, 1.3)}]


@pytest.mark.asyncio
async def test_each_spool_in_a_multicolour_print_is_weighed_with_its_own_density(make_printer, monkeypatch):
    config.set("spoolman.deduct_every_g", 50)
    info = {"status": "found", "spool_id": 1}
    densities = {1: 1.3, 2: 1.16}
    monkeypatch.setattr(base, "last_spool_info", lambda pid: dict(info))
    monkeypatch.setattr(base, "get_spool_density", lambda pid: densities[info["spool_id"]])
    p = make_printer()
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    await asyncio.sleep(0.05)
    status(p, 13, 20000, tray=0); await p._check_print_transition(); await settle()

    info["spool_id"] = 2
    status(p, 13, 20000, tray=1)
    p._update_filament_density()
    p._on_tray_change(2); await settle()
    status(p, 13, 40000, tray=1); await p._check_print_transition()
    status(p, 9, 40000, tray=1); await p._check_print_transition(); await settle()

    by_spool = {}
    for e in ledger.all_entries():
        by_spool.setdefault(e["spool_id"], []).append(e)
    assert sorted((e["mm"], e["grams"]) for e in by_spool[1]) == [(20000, filament_g(20000, 1.3))]
    assert [(e["mm"], e["grams"]) for e in by_spool[2]] == [(20000, filament_g(20000, 1.16))]
    h = persistence.load_history()[0]
    assert h["filament_g"] == round(filament_g(20000, 1.3) + filament_g(20000, 1.16), 1)


def test_an_estimated_figure_drop_is_not_a_counter_reset():
    """CC2's figure is a time-progress estimate; a revised estimate after a
    restart going down must not add a phantom reset segment."""
    a = PrintAccounting(current_spool=1)
    a.observe(20000.0, estimated=True)
    a.observe(12000.0, estimated=True)
    assert a.total_mm() == 20000.0 and a.resets == 0


@pytest.mark.asyncio
async def test_a_reported_estimate_lower_after_restart_keeps_the_saved_maximum(make_printer, monkeypatch):
    p = make_printer()
    p.estimated_filament = True
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 0, tray=0); await p._check_print_transition()
    status(p, 13, 20000, tray=0); await p._check_print_transition()
    saved_id = p._acct.print_id
    q = make_printer()
    q.estimated_filament = True
    q._last_print_status = None
    status(q, 13, 5000, tray=0); await q._check_print_transition()
    assert q._acct is not None and q._acct.print_id == saved_id
    assert q._acct.total_mm() == 20000 and q._acct.resets == 0


@pytest.mark.asyncio
async def test_resuming_after_a_restart_keeps_the_owner(make_printer):
    p = make_printer()
    p._pending_owner = "alice"
    status(p, 0, tray=0); await p._check_print_transition()
    status(p, 13, 100, tray=0); await p._check_print_transition()
    q = make_printer()
    q._last_print_status = None
    status(q, 13, 200, tray=0); await q._check_print_transition()
    assert q._acct is not None and q._current_print_owner == "alice"
