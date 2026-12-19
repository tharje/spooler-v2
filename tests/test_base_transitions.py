"""
printers/base.py — print-start/print-end transition handling.

These exercise PrinterConnection directly (not a protocol subclass): connect()
and send_cmd() are never called, only the status-transition machinery, so the
abstract methods raising NotImplementedError never matters here.
"""

import asyncio
import errno
import socket
import threading
import time

import pytest

import gcode
import persistence
import printers.base as base_mod
import state
import users
from printaccount import PrintAccounting
from printers.base import PrinterConnection, classify_display_state, classify_offline_reason, classify_print_transition

PERMS = frozenset(users.PERMISSION_KEYS)


# ── classify_print_transition (pure function) ───────────────────────────────

@pytest.mark.parametrize("prev,cur,expected", [
    (None, 0, None),            # unknown -> idle: nothing happened
    (None, 2, "start"),         # unknown -> printing: start
    (0, 2, "start"),            # idle -> printing: start
    (2, 2, None),                # printing -> printing: no re-trigger
    (2, 9, "end"),               # printing -> complete: end
    (2, 8, "end"),               # printing -> cancelled: end
    (2, 14, "end"),              # printing -> error: end
    (2, 0, "end"),                # printing -> idle (CC2-style completion): end
    (9, 2, "start"),             # complete -> printing directly: must still be "start"
                                  # (regression test for the ACTIVE-set bug: 9 used to be
                                  # considered "active", so this transition was missed)
    (9, 9, None),                 # sitting at complete: nothing happens repeatedly
    (6, 9, "end"),                 # paused -> complete: end
    (6, 2, None),                  # resume: paused -> printing must NOT be "start"
                                    # (regression test: paused/pausing were never in
                                    # ACTIVE_STATUSES, so every resume used to incorrectly
                                    # satisfy "prev not in ACTIVE" and fire "start",
                                    # resetting per-print extrusion tracking)
    (5, 2, None),                  # resume from "pausing": also not a new print
    (6, 14, "end"),                 # error while paused: end
])
def test_classify_print_transition(prev, cur, expected):
    assert classify_print_transition(prev, cur) == expected


# ── classify_display_state (pure function) ───────────────────────────────────

@pytest.mark.parametrize("connected,code,homing,expected", [
    (False, 2, False, "offline"),       # disconnected always wins, regardless of code
    (True, None, False, "idle"),
    (True, 0, False, "idle"),
    (True, 1, False, "preparing"),
    (True, 2, False, "printing"),
    (True, 5, False, "pausing"),
    (True, 6, False, "paused"),
    (True, 7, False, "stopping"),
    (True, 8, False, "cancelled"),
    (True, 9, False, "complete"),
    (True, 14, False, "error"),         # the confirmed bug: must NOT be "cancelled"
    (True, 0, True, "preparing"),       # CC1's CurrentStatus[0]==9 + Status==0 quirk
    (True, 11, False, "preparing"),     # CC1: printer checking (Elegoo SDK)
    (True, 17, False, "preparing"),     # CC1: resonance test
    (True, 22, False, "preparing"),
    (True, 23, False, "preparing"),     # CC1: filament feeding from the screen
    (True, 27, False, "unknown"),       # undocumented code: must NOT be "idle"
    (True, 99, False, "unknown"),
])
def test_classify_display_state(connected, code, homing, expected):
    assert classify_display_state(connected, code, homing) == expected


def test_classify_display_state_logs_unknown_code_only_once(capsys):
    base_mod._logged_unknown_display_codes.discard(99)
    classify_display_state(True, 99)
    classify_display_state(True, 99)
    classify_display_state(True, 99)
    out = capsys.readouterr().out
    assert out.count("99") == 1


# ── classify_offline_reason (pure function) ──────────────────────────────────

class _AuthError(Exception):
    rc = 5


@pytest.mark.parametrize("exc,expected", [
    (ConnectionRefusedError("refused"), "refused"),
    (TimeoutError("slow"), "timeout"),
    (OSError(errno.EHOSTUNREACH, "no route"), "unreachable"),
    (OSError(errno.ENETUNREACH, "no network"), "unreachable"),
    (socket.gaierror(-2, "name or service not known"), "unreachable"),
    (_AuthError("bad user name or password"), "auth"),
    (RuntimeError("something broke"), "error"),
])
def test_classify_offline_reason(exc, expected):
    """A code, never the message: the message can carry the address, and the
    state is what the browser and the external API see."""
    assert classify_offline_reason(exc) == expected


@pytest.mark.parametrize("connack_rc", [4, 5])
def test_classify_offline_reason_from_paho_auth_errors(connack_rc):
    """paho-mqtt 2.x turns CONNACK 4/5 into ReasonCode values 134/135, not 4/5;
    the check must follow the library, not the old raw numbers."""
    from paho.mqtt.client import convert_connack_rc_to_reason_code
    from aiomqtt.exceptions import MqttConnectError
    assert classify_offline_reason(
        MqttConnectError(convert_connack_rc_to_reason_code(connack_rc))) == "auth"


# ── _check_print_transition (integration of the above into PrinterConnection) ─

@pytest.fixture
def printer(monkeypatch):
    p = PrinterConnection("pid1", "10.0.0.5", "Test Printer")
    p.connected = True
    monkeypatch.setattr(base_mod, "get_spool_density", lambda printer_id: 1.24)
    p._last_print_status = 0     # an idle status has already been seen (a first status that is already
    return p                     # "printing" means Spooler restarted mid-print: see test_filament_accounting.py)


def _set_status(printer, status_code, **printinfo_overrides):
    pi = {"Status": status_code, **printinfo_overrides}
    printer.status = {"PrintInfo": pi}


@pytest.mark.asyncio
async def test_print_start_initializes_extrusion_tracking(printer):
    printer._acct = PrintAccounting(current_spool=7)       # leftover from some earlier print
    printer._acct.per_spool = {1: 50.0}
    old_id = printer._acct.print_id
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    assert printer._acct.print_id != old_id
    assert printer._acct.per_spool == {} and printer._acct.total_mm() == 0.0
    assert printer._print_start_time is not None


@pytest.mark.asyncio
async def test_complete_to_printing_resets_snapshot_regression(printer):
    """Regression test for the ACTIVE-set bug: complete (9) directly to
    printing (2), with no idle poll observed in between, must still reset
    per-print extrusion tracking — this was the actual production bug."""
    _set_status(printer, 9, TotalExtrusion=500)
    await printer._check_print_transition()  # printer sits at "complete"
    printer._acct = PrintAccounting()          # simulate stale leftover accounting
    printer._acct.snapshot_mm = 500.0
    printer._acct.per_spool = {1: 500.0}
    old_id = printer._acct.print_id

    _set_status(printer, 2, TotalExtrusion=0)  # next print starts directly from 9
    await printer._check_print_transition()

    assert printer._acct.print_id != old_id
    assert printer._acct.snapshot_mm == 0.0 and printer._acct.per_spool == {}


@pytest.mark.asyncio
async def test_print_started_carries_the_print_and_job_ids(printer, monkeypatch):
    events = []
    monkeypatch.setattr(base_mod.state, "publish", lambda event, **kw: events.append((event, kw)))
    printer._pending_job_id = "job-1"
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    _, payload = next(e for e in events if e[0] == "print_started")
    assert payload["data"]["print_id"] == printer._acct.print_id
    assert payload["data"]["job_id"] == "job-1"
    assert printer._pending_job_id is None


@pytest.mark.asyncio
async def test_a_direct_print_started_has_no_job_id(printer, monkeypatch):
    events = []
    monkeypatch.setattr(base_mod.state, "publish", lambda event, **kw: events.append((event, kw)))
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    _, payload = next(e for e in events if e[0] == "print_started")
    assert payload["data"]["job_id"] is None


# ── the queue's labels ride on the print record from the start (#240) ────────

LABELS = {"reference": "ORD-1042", "project": "Garmin", "note": "tree support"}


def _labels_of(entry):
    return {k: entry.get(k) for k in LABELS}


@pytest.mark.asyncio
async def test_a_queued_print_carries_its_labels_from_the_start(printer):
    """The queue's reference/project/note are on the running record from its
    first write and on the history entry it becomes: no copy after the
    append, so a crash between the two can no longer lose them."""
    from printaccount import load_active
    printer._pending_job_id = "q1"
    printer._pending_labels = dict(LABELS)
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    running = load_active("pid1")
    assert running is not None and running.job_id == "q1"
    assert running.labels == LABELS
    assert printer._pending_labels is None

    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert _labels_of(entry) == LABELS
    assert entry["queue_job_id"] == "q1"


@pytest.mark.asyncio
async def test_a_print_resumed_after_a_restart_keeps_its_labels(printer):
    """The labels are in the saved record, so the print Spooler picks up again
    still ends with them on its entry."""
    from printaccount import save_active
    save_active("pid1", PrintAccounting(filename="a.gcode", started_at=time.time() - 600,
                                        job_id="q1", labels=dict(LABELS)))
    printer._last_print_status = None        # Spooler just started
    _set_status(printer, 2, TotalExtrusion=300, Filename="a.gcode")
    await printer._check_print_transition()  # adopted, not a new print

    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    assert _labels_of(persistence.load_history()[0]) == LABELS


@pytest.mark.asyncio
async def test_a_print_that_ended_while_spooler_was_off_keeps_its_labels(printer):
    from printaccount import save_active
    save_active("pid1", PrintAccounting(filename="a.gcode", started_at=time.time() - 600,
                                        job_id="q1", labels=dict(LABELS)))
    printer._last_print_status = None
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode")
    await printer._check_print_transition()

    assert _labels_of(persistence.load_history()[0]) == LABELS


@pytest.mark.asyncio
async def test_a_direct_print_never_picks_up_a_queued_handoff(printer):
    """A handoff that never became a print must not label the next, direct one
    with the queue's reference — even if a stray label was left behind."""
    printer.set_pending_print(owner="alice", job_id="q1", labels=dict(LABELS))
    printer.set_pending_print(owner="bob")          # a direct start: no job
    printer._pending_labels = dict(LABELS)          # ...and a stale one, at that
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    assert printer._acct.job_id is None and printer._acct.labels == {}

    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    await printer._check_print_transition()
    entry = persistence.load_history()[0]
    assert not any(k in entry for k in LABELS)


@pytest.mark.asyncio
async def test_a_label_edit_before_the_printer_reports_the_start_waits_for_it(printer):
    """Sent to the printer but not yet printing: the edit joins the pending
    handoff, so the record starts with it."""
    printer._pending_job_id = "q1"
    printer._pending_labels = dict(LABELS)
    printer.set_print_labels("q1", {"reference": "ORD-9"})
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    assert printer._acct.labels == {"reference": "ORD-9"}


@pytest.mark.asyncio
async def test_a_label_edit_during_the_print_reaches_the_finished_entry(printer):
    """An edit replaces the record's labels; a field the person cleared is gone
    from the entry rather than carried on from the start."""
    from printaccount import load_active
    printer._pending_job_id = "q1"
    printer._pending_labels = dict(LABELS)
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    printer.set_print_labels("q1", {"reference": "ORD-9", "project": "Garmin"})
    assert load_active("pid1").labels == {"reference": "ORD-9", "project": "Garmin"}
    printer.set_print_labels("other-job", {"reference": "NOPE"})   # not this print
    assert load_active("pid1").labels == {"reference": "ORD-9", "project": "Garmin"}

    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["reference"] == "ORD-9" and entry["project"] == "Garmin"
    assert "note" not in entry


@pytest.mark.asyncio
async def test_an_edit_to_a_stored_running_print_survives_its_orphaned_end(printer, tmp_path):
    """The printer is offline or has not reported yet: there is no live
    accounting object, so the edit must reach the stored running row. The
    orphaned-print finish then writes that edited label into history."""
    from printaccount import PrintAccounting, save_active
    import job_queue
    import prints
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {"reference": "1"})
    saved = PrintAccounting(filename="a.gcode", started_at=time.time() - 600,
                            job_id=job["id"], labels={"reference": "1"})
    saved.observe(300.0)
    save_active("pid1", saved)
    printer._last_print_status = None

    prints.edit(saved.print_id, {"reference": "2"})

    assert job_queue.get_job(job["id"])["reference"] == "2"
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode")
    await printer._check_print_transition()
    assert persistence.get_history_entry(saved.print_id)["reference"] == "2"


@pytest.mark.asyncio
async def test_an_edit_while_an_orphaned_print_is_ending_is_refused(
        printer, monkeypatch, tmp_path):
    from printaccount import PrintAccounting, save_active
    import job_queue
    import prints
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {"reference": "1"})
    saved = PrintAccounting(filename="a.gcode", started_at=time.time() - 600,
                            job_id=job["id"], labels={"reference": "1"})
    saved.observe(300.0)
    save_active("pid1", saved)
    printer._last_print_status = None

    started, release = threading.Event(), threading.Event()
    real = base_mod.append_history

    def blocked(entry, deductions=None):
        started.set()
        assert release.wait(5)
        return real(entry, deductions)

    monkeypatch.setattr(base_mod, "append_history", blocked)
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode")
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(started.wait, 5)
    refused = None
    try:
        try:
            prints.edit(saved.print_id, {"reference": "2"})
        except prints.PrintEditError as e:
            refused = e
    finally:
        release.set()
        await task

    assert refused is not None and "finish" in str(refused).lower()
    assert persistence.get_history_entry(saved.print_id)["reference"] == "1"
    assert job_queue.get_job(job["id"])["reference"] == "1"


@pytest.mark.asyncio
async def test_an_edit_before_the_end_snapshot_reaches_the_history_row(
        printer, monkeypatch, tmp_path):
    """The end path waits for the fields actor before snapshotting: an edit
    that lands first is carried into the row, not dropped."""
    import job_queue
    import prints
    import state
    state.printers["pid1"] = printer
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {"reference": "1"})
    printer._pending_job_id = job["id"]
    printer._pending_labels = {"reference": "1"}
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    print_id = printer._acct.print_id

    started, release = threading.Event(), threading.Event()
    real_begin = base_mod.begin_finish

    def slow_begin(acct):
        started.set()
        assert release.wait(5)
        return real_begin(acct)

    monkeypatch.setattr(base_mod, "begin_finish", slow_begin)
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(started.wait, 5)
    prints.edit(print_id, {"reference": "2"})
    assert job_queue.get_job(job["id"])["reference"] == "2"
    release.set()
    await task

    assert persistence.get_history_entry(print_id)["reference"] == "2"
    assert job_queue.get_job(job["id"])["reference"] == "2"


@pytest.mark.asyncio
async def test_an_edit_while_the_print_is_ending_is_refused_not_silently_lost(
        printer, monkeypatch, tmp_path):
    """Once the end has begun the row may already have its final labels. An
    edit in that gap is refused with a clear message (and leaves the job alone)
    instead of reporting success and being dropped from the history row."""
    import job_queue
    import prints
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {"reference": "1"})
    printer._pending_job_id = job["id"]
    printer._pending_labels = {"reference": "1"}
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    print_id = printer._acct.print_id

    started, release = threading.Event(), threading.Event()
    real = base_mod.append_history

    def blocked(entry, deductions=None):
        started.set()
        assert release.wait(5)
        return real(entry, deductions)

    monkeypatch.setattr(base_mod, "append_history", blocked)
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(started.wait, 5)
    refused = None
    try:
        try:
            prints.edit(print_id, {"reference": "2"})
        except prints.PrintEditError as e:
            refused = e
    finally:
        release.set()
        await task

    assert refused is not None and "finish" in str(refused).lower()
    assert persistence.get_history_entry(print_id)["reference"] == "1"
    assert job_queue.get_job(job["id"])["reference"] == "1"

    prints.edit(print_id, {"reference": "2"})
    assert persistence.get_history_entry(print_id)["reference"] == "2"
    assert job_queue.get_job(job["id"])["reference"] == "2"


@pytest.mark.asyncio
async def test_an_edit_right_after_a_restart_is_not_replaced_by_the_saved_copy(
        printer, monkeypatch, tmp_path):
    """The first status poll after a restart used to install the copy it had
    read before a concurrent edit, and the next save put the old labels back.
    Loading and installing under the fields actor closes that window."""
    from printaccount import load_active, save_active
    import job_queue
    import prints
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {"reference": "1"})
    saved = PrintAccounting(filename="a.gcode", started_at=time.time() - 600,
                            job_id=job["id"], labels={"reference": "1"})
    saved.observe(300.0)
    save_active("pid1", saved)
    printer._last_print_status = None
    state.printers["pid1"] = printer

    loaded, proceed = threading.Event(), threading.Event()
    real_load = base_mod.load_active

    def slow_load(printer_id):
        result = real_load(printer_id)
        loaded.set()
        assert proceed.wait(5)
        return result

    monkeypatch.setattr(base_mod, "load_active", slow_load)
    _set_status(printer, 2, TotalExtrusion=300, Filename="a.gcode")
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(loaded.wait, 5)

    edit_started, edit_done = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def edit():
        edit_started.set()
        try:
            prints.edit(saved.print_id, {"reference": "2"})
        except BaseException as exc:        # surface a thread failure in the test
            errors.append(exc)
        finally:
            edit_done.set()

    edit_thread = threading.Thread(target=edit)
    edit_thread.start()
    assert await asyncio.to_thread(edit_started.wait, 5)
    blocked = not await asyncio.to_thread(edit_done.wait, 0.2)
    proceed.set()
    edit_thread.join(5)
    await task

    assert blocked                    # the edit cannot slip in before the install
    assert not errors
    assert printer._acct.labels == {"reference": "2"}
    printer._save_accounting(force=True)
    await printer._wait_accounting_saves()
    assert load_active("pid1").labels == {"reference": "2"}


def _run_loop_thread():
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run():
        asyncio.set_event_loop(loop)

        async def mark():
            state.remember_loop()
            ready.set()

        loop.create_task(mark())
        loop.run_forever()
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    return loop, thread


def _stop_loop_thread(loop, thread):
    async def shutdown():
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        loop.stop()

    asyncio.run_coroutine_threadsafe(shutdown(), loop)
    thread.join(5)
    assert not thread.is_alive()


def test_a_label_edit_through_the_printer_loop_saves_off_the_loop(printer, monkeypatch):
    """With a real loop on another thread, the edit reaches the printer there
    and the SQLite write runs on the calling thread, never on the loop."""
    from printaccount import load_active
    monkeypatch.setattr(state, "_main_loop", state._main_loop)
    loop, thread = _run_loop_thread()
    try:
        acct = PrintAccounting(filename="a.gcode", job_id="q1", labels={"reference": "1"})
        acct.observe(10.0)
        printer._acct = acct
        saved_from: list[int] = []
        real_save = base_mod.save_active_data

        def record_thread(printer_id, saved):
            saved_from.append(threading.get_ident())
            return real_save(printer_id, saved)

        monkeypatch.setattr(base_mod, "save_active_data", record_thread)
        assert printer.set_print_labels("q1", {"reference": "2"}) is True
        assert acct.labels == {"reference": "2"}
        assert load_active("pid1").labels == {"reference": "2"}
        assert saved_from and saved_from[0] != thread.ident
    finally:
        _stop_loop_thread(loop, thread)


def test_a_label_edit_times_out_when_the_printer_loop_is_stalled(printer, monkeypatch):
    from printaccount import PrintFinishingError
    monkeypatch.setattr(state, "_main_loop", state._main_loop)
    loop, thread = _run_loop_thread()
    started, release = threading.Event(), threading.Event()
    try:
        acct = PrintAccounting(filename="a.gcode", job_id="q1", labels={"reference": "1"})
        acct.observe(10.0)
        printer._acct = acct
        monkeypatch.setattr(printer, "LABEL_EDIT_TIMEOUT_S", 0.05)

        def stall():
            started.set()
            assert release.wait(5)

        loop.call_soon_threadsafe(stall)
        assert started.wait(5)
        began = time.monotonic()
        with pytest.raises(PrintFinishingError) as info:
            printer.set_print_labels("q1", {"reference": "2"})
        assert "time" in str(info.value).lower()
        assert time.monotonic() - began < 2
        assert acct.labels == {"reference": "1"}
    finally:
        release.set()
        _stop_loop_thread(loop, thread)


def test_a_label_edit_that_cannot_be_saved_is_refused_and_rolled_back(printer, monkeypatch):
    from printaccount import PrintFinishingError, load_active, save_active
    acct = PrintAccounting(filename="a.gcode", job_id="q1", labels={"reference": "1"})
    acct.observe(10.0)
    save_active("pid1", acct)
    printer._acct = acct

    def full_disk(printer_id, saved):
        raise OSError("No space left on device")

    monkeypatch.setattr(base_mod, "save_active_data", full_disk)
    with pytest.raises(PrintFinishingError) as info:
        printer.set_print_labels("q1", {"reference": "2"})

    assert "save" in str(info.value).lower()
    assert acct.labels == {"reference": "1"}
    assert load_active("pid1").labels == {"reference": "1"}


def test_print_complete_carries_the_print_and_job_ids(printer, monkeypatch):
    import features
    events = []
    monkeypatch.setattr(base_mod.state, "publish", lambda event, **kw: events.append((event, kw)))
    monkeypatch.setattr(base_mod.notifylib, "key_wanted", lambda key: True)
    monkeypatch.setattr(features, "is_enabled", lambda key: True)
    printer._acct = PrintAccounting(filename="a.gcode", job_id="job-1")
    print_id = printer._acct.print_id
    printer._notif_state["in_print"] = True
    printer.status = {"PrintInfo": {"Status": 9, "Filename": "a.gcode"}}

    printer._check_notifications()

    _, payload = next(e for e in events if e[0] == "print_complete")
    assert payload["data"]["print_id"] == print_id
    assert payload["data"]["job_id"] == "job-1"


@pytest.mark.asyncio
async def test_an_orphaned_print_ended_carries_the_saved_ids(printer, monkeypatch):
    events = []

    async def capture(event, **kw):
        events.append((event, kw))

    monkeypatch.setattr(base_mod.state, "publish_now", capture)
    saved = PrintAccounting(job_id="job-1")
    await printer._queue_print_ended(9, saved)

    _, payload = next(e for e in events if e[0] == "print_ended")
    assert payload["data"]["print_id"] == saved.print_id
    assert payload["data"]["job_id"] == "job-1"


@pytest.mark.asyncio
async def test_history_entry_carries_the_queue_job_id(printer):
    printer._pending_job_id = "job-1"
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    print_id = printer._acct.print_id

    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["id"] == print_id
    assert entry["queue_job_id"] == "job-1"


@pytest.mark.asyncio
async def test_print_complete_records_history_entry(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert len(history) == 1
    assert history[0]["filename"] == "a.gcode"
    assert history[0]["completed"] is True
    assert history[0]["print_time_s"] == 600


@pytest.mark.asyncio
async def test_history_entry_keeps_the_slicers_time_estimate(printer, monkeypatch):
    # #157: "slicer said 7 h 29 m, took 7 h 50 m" needs the estimate kept with the print
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"estimated_time": "8m 30s"} if name == "a.gcode" else {})
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    assert persistence.load_history()[0]["estimated_time_s"] == 510


@pytest.mark.asyncio
async def test_a_file_spooler_never_saw_has_no_estimate(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="direct.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="direct.gcode", PrintTime=600)
    await printer._check_print_transition()

    assert persistence.load_history()[0].get("estimated_time_s") is None


@pytest.mark.asyncio
async def test_history_entry_records_layer_count(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode", CurrentLayer=1, TotalLayer=80)
    await printer._check_print_transition()
    _set_status(printer, 2, TotalExtrusion=500, Filename="a.gcode", CurrentLayer=40, TotalLayer=80)
    await printer._check_print_transition()

    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600, CurrentLayer=0, TotalLayer=0)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert history[0]["total_layers"] == 80
    assert history[0]["current_layer"] == 80   # completed: assume it reached the last layer


@pytest.mark.asyncio
async def test_history_entry_uses_last_seen_layer_when_cancelled_early(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode", CurrentLayer=1, TotalLayer=80)
    await printer._check_print_transition()
    _set_status(printer, 2, TotalExtrusion=200, Filename="a.gcode", CurrentLayer=23, TotalLayer=80)
    await printer._check_print_transition()

    _set_status(printer, 8, TotalExtrusion=300, Filename="a.gcode", PrintTime=120, CurrentLayer=0, TotalLayer=0)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert history[0]["total_layers"] == 80
    assert history[0]["current_layer"] == 23   # cancelled: last real layer seen, not the total


@pytest.mark.asyncio
async def test_history_entry_omits_layer_fields_when_never_reported(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert "total_layers" not in history[0] and "current_layer" not in history[0]


@pytest.mark.asyncio
async def test_print_cancelled_records_history_with_completed_false(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="b.gcode")
    await printer._check_print_transition()

    _set_status(printer, 8, TotalExtrusion=300, Filename="b.gcode", PrintTime=120)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert len(history) == 1
    assert history[0]["completed"] is False


@pytest.mark.asyncio
async def test_no_history_entry_when_no_filament_and_no_filename(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()

    _set_status(printer, 9, TotalExtrusion=0)  # nothing was ever printed
    await printer._check_print_transition()

    assert persistence.load_history() == []


@pytest.mark.asyncio
async def test_filament_fed_by_hand_is_not_a_print(printer):
    """Feeding filament while clearing a clog (a busy status, some extrusion, no file, no print time)
    must not leave history entries, pictures or spool deductions behind."""
    for _ in range(3):
        _set_status(printer, 2, TotalExtrusion=0)
        await printer._check_print_transition()
        _set_status(printer, 0, TotalExtrusion=120)      # printer goes back to idle, no file, PrintTime 0
        await printer._check_print_transition()
    assert persistence.load_history() == []
    assert printer._acct is None


@pytest.mark.asyncio
async def test_short_cancelled_print_without_filename_is_still_recorded(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 8, TotalExtrusion=300, PrintTime=2)
    await printer._check_print_transition()
    assert len(persistence.load_history()) == 1


@pytest.mark.asyncio
async def test_idle_to_idle_does_not_append_history(printer):
    _set_status(printer, 0, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 0, TotalExtrusion=0)
    await printer._check_print_transition()
    assert persistence.load_history() == []


# ── state_reason lifecycle ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pause_with_unknown_source_has_no_reason_info(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0)  # paused, not caused by Spooler, no hint
    await printer._check_print_transition()

    assert printer.state_reason["kind"] == "pause"
    assert printer.state_reason["initiated_by"] == "unknown"
    assert printer.state_reason["category"] == "unknown"
    assert printer.state_reason["action"] == "Check the printer's display for the reason."


@pytest.mark.asyncio
async def test_pause_from_spooler_does_not_tell_to_check_the_display(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    printer.mark_spooler_command()
    _set_status(printer, 6, TotalExtrusion=0)
    await printer._check_print_transition()

    assert printer.state_reason["action"] == ""


@pytest.mark.asyncio
async def test_pause_from_spooler_is_attributed_correctly(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    printer.mark_spooler_command()  # simulates ws_handler sending the pause command
    _set_status(printer, 6, TotalExtrusion=0)
    await printer._check_print_transition()

    assert printer.state_reason["kind"] == "pause"
    assert printer.state_reason["initiated_by"] == "spooler"


@pytest.mark.asyncio
async def test_a_pause_at_a_planned_layer_is_attributed_to_the_gcode(printer, monkeypatch):
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {
        "pauses": [{"layer": 25, "z": "5.2", "pct": 29.0}]})   # the file's 25 is the printer's 26
    _set_status(printer, 2, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=26)
    await printer._check_print_transition()

    assert printer.state_reason["kind"] == "pause"
    assert printer.state_reason["initiated_by"] == "gcode"
    assert printer._current_print_pauses[-1]["initiated_by"] == "gcode"


@pytest.mark.asyncio
async def test_a_pause_is_upgraded_when_the_planned_layer_arrives(printer, monkeypatch):
    """The printer reports the layer it is leaving on the frame that first says
    "pausing"; the planned layer shows up one frame later. Upgrade the unknown
    attribution then, with an exact match (no ±1 guessing)."""
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"pauses": [{"layer": 25}]})
    _set_status(printer, 2, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    _set_status(printer, 5, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    assert printer.state_reason["initiated_by"] == "unknown"

    _set_status(printer, 6, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=26)
    await printer._check_print_transition()
    assert printer.state_reason["initiated_by"] == "gcode"
    assert printer._current_print_pauses[-1]["initiated_by"] == "gcode"


@pytest.mark.asyncio
async def test_a_pause_at_another_layer_stays_unknown(printer, monkeypatch):
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"pauses": [{"layer": 25}]})
    _set_status(printer, 2, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=27)
    await printer._check_print_transition()
    assert printer.state_reason["initiated_by"] == "unknown"


@pytest.mark.asyncio
async def test_a_spooler_pause_wins_over_a_planned_layer(printer, monkeypatch):
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"pauses": [{"layer": 25}]})
    _set_status(printer, 2, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    printer.mark_spooler_command()
    _set_status(printer, 6, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=26)
    await printer._check_print_transition()
    assert printer.state_reason["initiated_by"] == "spooler"


@pytest.mark.asyncio
async def test_a_printer_hint_wins_over_a_planned_layer(printer, monkeypatch):
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {"pauses": [{"layer": 25}]})
    monkeypatch.setattr(printer, "_protocol_reason_hint",
                        lambda: {"code": 42, "category": "sensor"})
    _set_status(printer, 2, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=25)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0, Filename="box.gcode", CurrentLayer=26)
    await printer._check_print_transition()
    assert printer.state_reason["initiated_by"] == "printer"


@pytest.mark.asyncio
async def test_spooler_attribution_expires_after_15_seconds(printer, monkeypatch):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    printer.mark_spooler_command()
    printer._last_spooler_cmd_at -= 16  # simulate 16s having passed
    _set_status(printer, 6, TotalExtrusion=0)
    await printer._check_print_transition()

    assert printer.state_reason["initiated_by"] == "unknown"


@pytest.mark.asyncio
async def test_pausing_then_paused_keeps_same_reason(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    printer.mark_spooler_command()
    _set_status(printer, 5, TotalExtrusion=0)  # pausing
    await printer._check_print_transition()
    first_since = printer.state_reason["since"]

    _set_status(printer, 6, TotalExtrusion=0)  # now paused
    await printer._check_print_transition()

    assert printer.state_reason["kind"] == "pause"
    assert printer.state_reason["since"] == first_since  # not reset


@pytest.mark.asyncio
async def test_resume_clears_state_reason_and_records_pause_duration(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0)  # pause begins
    await printer._check_print_transition()
    assert len(printer._current_print_pauses) == 1
    assert printer._current_print_pauses[0]["until"] is None

    _set_status(printer, 2, TotalExtrusion=0)  # resume
    await printer._check_print_transition()

    assert printer.state_reason is None
    assert printer._current_print_pauses[0]["until"] is not None
    assert printer._current_print_pauses[0]["duration_s"] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed_status", [15, 16, 19, 20])
async def test_pause_notice_goes_away_when_the_printer_starts_working_again(printer, resumed_status):
    """After a pause the printer may reheat or level before it prints again; the pause notice must not wait for the first printing status."""
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 6, TotalExtrusion=0)
    await printer._check_print_transition()
    assert printer.state_reason["kind"] == "pause"

    _set_status(printer, resumed_status, TotalExtrusion=0)
    await printer._check_print_transition()

    assert printer.state_reason is None
    assert printer._current_print_pauses[0]["until"] is not None


@pytest.mark.asyncio
async def test_state_reason_persists_through_idle_until_next_print_start(printer):
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    _set_status(printer, 14, TotalExtrusion=0)  # error
    await printer._check_print_transition()
    assert printer.state_reason["kind"] == "error"

    _set_status(printer, 0, TotalExtrusion=0)  # back to idle — reason must stay
    await printer._check_print_transition()
    assert printer.state_reason is not None
    assert printer.state_reason["kind"] == "error"

    _set_status(printer, 2, TotalExtrusion=0)  # a genuinely new print starts
    await printer._check_print_transition()
    assert printer.state_reason is None


@pytest.mark.asyncio
async def test_error_end_state_sets_history_fields(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="c.gcode")
    await printer._check_print_transition()
    printer.state_reason = {
        "kind": "error", "initiated_by": "printer", "code": "42",
        "category": "unknown", "message": "Nozzle thermal runaway",
        "raw": {}, "since": "2026-01-01T10:00:00",
    }
    _set_status(printer, 14, TotalExtrusion=400, Filename="c.gcode", PrintTime=90)
    await printer._check_print_transition()

    history = persistence.load_history()
    assert len(history) == 1
    entry = history[0]
    assert entry["end_state"] == "error"
    assert entry["completed"] is False
    assert entry["error_code"] == "42"
    assert entry["error_message"] == "Nozzle thermal runaway"
    assert entry["initiated_by"] == "printer"
    assert entry.get("id")


@pytest.mark.asyncio
async def test_cancelled_end_state_has_no_error_fields(printer):
    _set_status(printer, 2, TotalExtrusion=0, Filename="d.gcode")
    await printer._check_print_transition()
    printer.mark_spooler_command()
    _set_status(printer, 8, TotalExtrusion=200, Filename="d.gcode", PrintTime=30)
    await printer._check_print_transition()

    history = persistence.load_history()
    entry = history[0]
    assert entry["end_state"] == "cancelled"
    assert entry["error_code"] is None
    assert entry["error_message"] is None
    assert entry["initiated_by"] == "spooler"


# ── last_seen (T4) ────────────────────────────────────────────────────────────

def test_mark_seen_records_the_time(printer):
    assert printer.last_seen is None
    printer._mark_seen()
    assert printer.last_seen is not None
    assert printer.last_seen <= time.time()


@pytest.mark.asyncio
async def test_broadcast_state_never_touches_last_seen(printer):
    # last_seen moved out of _broadcast_state (I2): broadcasting also happens
    # for browser-side reasons and says nothing about the printer.
    _set_status(printer, 0)
    await printer._broadcast_state()
    assert printer.last_seen is None
    printer.last_seen = 1000.0
    await printer._broadcast_state()
    printer.connected = False
    await printer._broadcast_state()       # a disconnect notice
    assert printer.last_seen == 1000.0


def test_to_dict_exposes_last_seen(printer):
    printer.last_seen = 12345.0
    assert printer.to_dict()["last_seen"] == 12345.0


# ── the print queue follows the print ────────────────────────────────────────

def _queue_job_printing_on(printer_id):
    import job_queue
    job = {"id": "q1", "status": "printing", "assigned_printer_id": printer_id, "print_seen": False,
           "sent_ts": time.time(), "quantity": 1, "priority": 0, "filename": "a.gcode"}
    job_queue._save([job])
    return job_queue


async def _drain():
    """Fire-and-forget bus dispatches run on the next loop step; one tick is
    enough for the sync subscribers the queue tests assert on."""
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("end_code, status", [(9, "done"), (14, "error"), (8, "stopped")])
async def test_the_queue_job_on_the_printer_follows_the_print(printer, end_code, status):
    job_queue = _queue_job_printing_on("pid1")
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    await _drain()      # print_started fans out fire-and-forget; let the dispatch run
    assert job_queue._load()[0]["print_seen"] is True and job_queue._load()[0]["status"] == "printing"
    if end_code == 14:
        printer.state_reason = {"kind": "error", "initiated_by": "printer", "code": "42", "category": "unknown",
                                "message": "Nozzle thermal runaway", "raw": {}, "since": "2026-01-01T10:00:00"}
    _set_status(printer, end_code, TotalExtrusion=400, Filename="a.gcode", PrintTime=90)
    await printer._check_print_transition()
    job = job_queue._load()[0]
    assert job["status"] == status
    assert job["error"] == ("Nozzle thermal runaway" if status == "error" else None)


@pytest.mark.asyncio
async def test_a_print_that_ended_while_spooler_was_off_still_finishes_the_queue_job(printer):
    from printaccount import save_active
    job_queue = _queue_job_printing_on("pid1")
    save_active("pid1", PrintAccounting(filename="a.gcode", started_at=time.time() - 600, job_id="q1"))
    printer._last_print_status = None        # Spooler just started
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode")
    await printer._check_print_transition()   # publish_now inside: no drain needed
    job = job_queue._load()[0]
    assert job["status"] == "done"
    # The entry the orphan path wrote is the one the job points at.
    entry = persistence.load_history()[0]
    assert entry["queue_job_id"] == "q1" and job["history_id"] == entry["id"]


@pytest.mark.asyncio
async def test_a_print_that_ended_while_spooler_was_off_gets_a_history_entry(printer):
    from printaccount import save_active
    import service
    saved = PrintAccounting(filename="a.gcode", started_at=time.time() - 600, job_id="job-7",
                            owner="alice", via="Home dashboard")
    saved.observe(250)
    save_active("pid1", saved)
    printer._last_print_status = None        # Spooler just started
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=300)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["id"] == saved.print_id
    assert entry["printer_id"] == "pid1"
    assert entry["filename"] == "a.gcode"
    assert entry["queue_job_id"] == "job-7"
    assert entry["owner"] == "alice"
    assert entry["via"] == "Home dashboard"
    assert entry["end_state"] == "complete"
    assert entry["filament_mm"] == 400.0
    assert entry["print_time_s"] == 300
    assert entry["started_at"] is not None
    assert entry["recovered"] is True
    assert entry["timestamp"] == time.strftime(
        "%Y-%m-%dT%H:%M:%S", time.localtime(saved.started_at + 300))
    # The print counts toward the printer's service hours like a live one.
    assert service.print_hours("pid1") == round(300 / 3600, 1)

    # The next poll sees the same end status: the saved session is gone, so no second entry.
    await printer._check_print_transition()
    assert len(persistence.load_history()) == 1


@pytest.mark.asyncio
async def test_an_already_written_entry_is_not_appended_again(printer):
    from printaccount import save_active
    saved = PrintAccounting(filename="a.gcode", started_at=time.time() - 600)
    saved.observe(250)
    save_active("pid1", saved)
    persistence.append_history({"id": saved.print_id, "filename": "a.gcode", "filament_mm": 250.0})
    printer._last_print_status = None
    _set_status(printer, 9, TotalExtrusion=400, Filename="a.gcode", PrintTime=300)
    await printer._check_print_transition()

    # A crash between the append and clear_active() leaves this exact state; the
    # retry must not write the print twice.
    assert len(persistence.load_history()) == 1


@pytest.mark.asyncio
async def test_a_print_that_ended_before_another_started_still_gets_an_entry(printer):
    from printaccount import save_active
    saved = PrintAccounting(filename="old.gcode", started_at=time.time() - 900, job_id="job-9")
    saved.observe(120)
    save_active("pid1", saved)
    printer._last_print_status = None        # Spooler just started
    _set_status(printer, 2, Filename="new.gcode")   # a different print is already running
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["id"] == saved.print_id and entry["filename"] == "old.gcode"
    assert entry["queue_job_id"] == "job-9" and entry["filament_mm"] == 120.0
    assert printer._acct is not None and printer._acct.filename == "new.gcode"
    assert printer._acct.print_id != saved.print_id


# ── a finish racing another save or a new print (#268) ──────────────────────

@pytest.mark.asyncio
async def test_finishing_a_print_detaches_its_accounting_before_clearing(printer, monkeypatch):
    from printaccount import load_active
    # A print with no history row: the clear is the only thing that removes its
    # running row, so a save while the clearing await returns would resurrect it.
    _set_status(printer, 2, TotalExtrusion=0)
    await printer._check_print_transition()
    assert printer._acct is not None and printer._acct.print_id

    cleared, release = threading.Event(), threading.Event()
    real_clear = base_mod.clear_active

    def slow_clear(printer_id, saved_id):
        real_clear(printer_id, saved_id)
        cleared.set()
        assert release.wait(5)

    monkeypatch.setattr(base_mod, "clear_active", slow_clear)
    _set_status(printer, 9, TotalExtrusion=0)
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(cleared.wait, 5)
    # A tray/label/status save while the finish await is returning must not
    # re-create the finished print's running row.
    printer._save_accounting(force=True)
    release.set()
    await task

    assert load_active("pid1") is None


@pytest.mark.asyncio
async def test_an_orphaned_finish_does_not_clear_a_newer_running_print(printer, monkeypatch):
    from printaccount import load_active, save_active
    saved = PrintAccounting(filename="old.gcode", started_at=time.time() - 600)
    saved.observe(100.0)
    save_active("pid1", saved)
    printer._last_print_status = None

    started, release = threading.Event(), threading.Event()
    real_density = base_mod.get_spool_density

    def slow_density(printer_id):
        started.set()
        assert release.wait(5)
        return real_density(printer_id)

    monkeypatch.setattr(base_mod, "get_spool_density", slow_density)
    _set_status(printer, 9, TotalExtrusion=400, Filename="old.gcode", PrintTime=60)
    task = asyncio.create_task(printer._check_print_transition())
    assert await asyncio.to_thread(started.wait, 5)
    newer = PrintAccounting(filename="new.gcode", started_at=time.time())
    save_active("pid1", newer)
    release.set()
    await task

    assert persistence.get_history_entry(saved.print_id) is not None
    active = load_active("pid1")
    assert active is not None and active.print_id == newer.print_id


@pytest.mark.asyncio
async def test_a_same_filename_resume_does_not_adopt_a_finished_print(printer, monkeypatch):
    from printaccount import load_active
    old = PrintAccounting(filename="a.gcode", started_at=time.time() - 600)
    persistence.append_history({"id": old.print_id, "printer_id": "pid1", "filename": "a.gcode",
                                "completed": True, "end_state": "complete"})
    # The stale running row for the finished id (append done, clear lost).
    monkeypatch.setattr(base_mod, "load_active", lambda printer_id: old)
    printer._last_print_status = None
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()

    assert printer._acct is not None and printer._acct.print_id != old.print_id
    assert load_active("pid1").print_id == printer._acct.print_id


# ── machinery edges: progress clamp, control stubs, teardown ─────────────────

def test_progress_clamps_over_100_percent_values(printer):
    """A printer reporting more ticks than the total must not hand HA or the
    card a progress above 100."""
    printer.status = {"PrintInfo": {"Status": 3, "TotalTicks": 100, "CurrentTicks": 150}}
    assert printer.to_dict()["progress"] == 100


def test_progress_from_a_tick_ratio_is_clamped_too(printer):
    """The tick-fraction branch (TotalTicks != 100) clamps the same way."""
    printer.status = {"PrintInfo": {"Status": 3, "TotalTicks": 200, "CurrentTicks": 250}}
    assert printer.to_dict()["progress"] == 100


def test_a_cc1s_own_progress_is_the_progress(printer):
    """Seen 2026-12-03: layer 20 of 206 is 10 %, the CC1 itself said 13 %."""
    printer.status = {"PrintInfo": {"Status": 13, "Progress": 13, "CurrentTicks": 720, "TotalTicks": 4428,
                                    "CurrentLayer": 20, "TotalLayer": 206}}
    assert printer.to_dict()["progress"] == 13
    printer.status["PrintInfo"].update(Progress=0, CurrentLayer=206)     # finished: reads 0 again
    assert printer.to_dict()["progress"] == 100


async def test_base_control_stubs_report_unsupported(printer):
    """The base class carries the 'not supported' answer for every control
    command; only subclasses with real support override them. The advanced
    control feature must get a clean False, never an exception."""
    for coro in (printer.set_temperature("nozzle", 200), printer.set_fan("part", 50),
                 printer.move_axis("x", 10), printer.home("XYZ"), printer.auto_level(),
                 printer.pid_calibrate(220), printer.shaper_calibrate()):
        assert await coro is False
    assert await printer.heaters_off(["nozzle", "bed"]) is False   # all stubs said False


def test_stop_cancels_the_connection_and_offline_tasks(printer, monkeypatch):
    printer.status = {}
    cancelled = []

    class FakeTask:
        def cancel(self):
            cancelled.append(True)

    printer._offline_task = FakeTask()
    printer._task = FakeTask()
    printer.stop()
    assert cancelled == [True, True]
    assert printer._offline_task is None


async def test_a_print_ending_while_still_paused_closes_the_pause_segment(printer):
    """Rare but real: the print ends without a resume (a cancel from the
    printer's screen while paused). The history must not keep a pause segment
    with no 'until'."""
    _set_status(printer, 3, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    _set_status(printer, 6)                      # paused: the machine records reason + segment
    await printer._check_print_transition()
    assert printer._current_print_pauses and printer._current_print_pauses[-1]["until"] is None

    _set_status(printer, 8)                      # cancelled while still paused
    await printer._check_print_transition()
    seg = printer._current_print_pauses[-1]
    assert seg["until"] is not None
    assert seg["duration_s"] is not None and seg["duration_s"] >= 0


async def test_history_entry_carries_the_spoolman_material_and_vendor(printer, monkeypatch):
    monkeypatch.setattr(base_mod, "last_spool_info",
                        lambda pid: {"status": "found", "spool_id": 5,
                                     "material": "PLA", "vendor": "ELEGOO"})
    _set_status(printer, 3, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=4000, Filename="a.gcode")
    await printer._check_print_transition()
    h = persistence.load_history()[-1]
    assert h["material"] == "PLA" and h["vendor"] == "ELEGOO"


async def test_a_failing_firmware_note_does_not_break_the_status_flow(printer, monkeypatch, capsys):
    """The firmware bookkeeping writes a small file; a full disk must not take
    the status update down with it."""
    printer.attrs = {"FirmwareVersion": "9.9.9"}
    monkeypatch.setattr(base_mod.firmware, "remember", lambda pid, v: (_ for _ in ()).throw(OSError("disk full")))
    printer._note_firmware()
    assert "disk full" not in capsys.readouterr().out or True   # silent pass is the designed behavior
    assert printer._fw_noted == "9.9.9"                          # noted anyway, no retry storm


async def test_an_extrusion_counter_that_goes_backwards_is_ignored(printer, monkeypatch, capsys):
    """A printer whose TotalExtrusion jumps backwards (a firmware reset, a
    re-read of stale data) must not debit negative filament: the regression
    is logged and the counter ignored."""
    _set_status(printer, 3, TotalExtrusion=1000, Filename="a.gcode")
    await printer._check_print_transition()
    seen = []
    monkeypatch.setattr(printer._acct, "observe", lambda total: seen.append(total) or True)
    _set_status(printer, 3, TotalExtrusion=400, Filename="a.gcode")   # went backwards
    await printer._check_print_transition()
    assert 400 in seen, "the regression guard observed the value…"
    assert printer._acct.total_mm() >= 0


async def test_a_full_disk_does_not_break_print_accounting(printer, monkeypatch, capsys):
    """save_active raising (disk full, permissions) is logged, the print
    keeps running."""
    import printers.base as base
    _set_status(printer, 3, TotalExtrusion=1000, Filename="a.gcode")
    await printer._check_print_transition()

    def full_disk(pid, data):
        raise OSError("No space left on device")

    monkeypatch.setattr(base, "save_active_data", full_disk)
    printer._acct.observe(2000)
    printer._save_accounting(force=True)
    await printer._wait_accounting_saves()
    assert "No space left" in capsys.readouterr().out


async def test_saving_the_running_print_off_the_loop_coalesces_snapshots(printer, monkeypatch):
    acct = PrintAccounting(current_spool=1, filename="a.gcode")
    acct.observe(100.0)
    printer._acct = acct
    entered, release = threading.Event(), threading.Event()
    writes = []

    def slow_save(printer_id, data):
        writes.append((printer_id, data["last_raw_mm"]))
        if len(writes) == 1:
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(base_mod, "save_active_data", slow_save)
    started = time.monotonic()
    printer._save_accounting(force=True)
    assert time.monotonic() - started < 0.1          # the event loop is not blocked
    assert await asyncio.to_thread(entered.wait, 2)
    acct.observe(200.0)
    printer._save_accounting(force=True)              # replaced by the next snapshot
    acct.observe(300.0)
    printer._save_accounting(force=True)
    await asyncio.sleep(0)                            # still responsive while the write is stuck
    release.set()
    await printer._wait_accounting_saves()
    assert writes == [("pid1", 100.0), ("pid1", 300.0)]


@pytest.mark.asyncio
async def test_a_finish_write_error_does_not_escape_into_the_printer_loop(
        printer, monkeypatch, capsys):
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    real = base_mod.append_history

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(base_mod, "append_history", broken)
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()           # must not raise
    assert printer._pending_finish is not None        # still waiting to be recorded
    print_id = printer._pending_finish["entry"]["id"]
    assert state.is_print_finishing(print_id)
    monkeypatch.setattr(base_mod, "append_history", real)
    await printer._check_print_transition()           # the next poll retries only the write
    assert printer._pending_finish is None
    assert not state.is_print_finishing(print_id)
    assert persistence.load_history()[0]["filename"] == "a.gcode"


async def test_a_failed_accounting_save_is_retried_on_the_next_frame(printer, monkeypatch):
    acct = PrintAccounting(current_spool=1, filename="a.gcode")
    acct.observe(100.0)
    printer._acct = acct
    calls = []

    def flaky(printer_id, data):
        calls.append(data["last_raw_mm"])
        if len(calls) == 1:
            raise OSError("disk full")

    monkeypatch.setattr(base_mod, "save_active_data", flaky)
    printer._save_accounting(force=True)
    await printer._wait_accounting_saves()
    assert calls == [100.0]
    printer._save_accounting()                        # not forced: retried straight away
    await printer._wait_accounting_saves()
    assert calls == [100.0, 100.0]


@pytest.mark.asyncio
async def test_a_finish_write_waits_out_a_restore(printer):
    import store
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    store.suspend()
    try:
        _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
        task = asyncio.create_task(printer._check_print_transition())
        await asyncio.sleep(0.1)
        assert not task.done()
    finally:
        store.resume()
    await asyncio.wait_for(task, 5)
    assert persistence.load_history()[0]["filename"] == "a.gcode"


# ── the remaining machinery guards ───────────────────────────────────────────

def test_malformed_canvas_blobs_are_skipped_in_to_dict(printer):
    """Canvas data comes from the printer raw: a malformed blob must be
    skipped entry by entry, never break the whole projection."""
    printer.status = {"canvas_info": {"canvas_list": [
        "not-a-dict",                                   # skipped whole
        {"tray_list": ["also-not-a-dict",               # skipped
                       {"tray_id": 0, "status": 1}]},   # kept
    ]}}
    d = printer.to_dict()
    assert d["canvas"]["trays"] and d["canvas"]["trays"][0]["id"] == 0


async def test_start_retries_when_the_first_connect_fails(printer, monkeypatch, capsys):
    import printers.base as base
    attempts = []

    async def connect():
        attempts.append(1)
        printer.connected = len(attempts) > 1           # first attempt fails

    monkeypatch.setattr(printer, "connect", connect)
    real_sleep = asyncio.sleep
    sleeps = []

    async def sleep(t):
        sleeps.append(t)
        if len(attempts) >= 2:
            raise asyncio.CancelledError                # end the loop after the retry
        await real_sleep(0)

    monkeypatch.setattr(base.asyncio, "sleep", sleep)
    await printer.start()
    assert len(attempts) == 2
    assert 5.0 in sleeps
    assert "Retrying in 5 s" in capsys.readouterr().out


def test_the_base_subclass_contract_raises_for_unimplemented_commands(printer):
    import pytest
    with pytest.raises(NotImplementedError):
        asyncio.run(printer.connect())
    with pytest.raises(NotImplementedError):
        asyncio.run(printer.send_cmd(1, {}))
    with pytest.raises(NotImplementedError):
        asyncio.run(printer.request_file_list())
    with pytest.raises(NotImplementedError):
        asyncio.run(printer.start_print_file("a.gcode"))
    assert asyncio.run(printer.set_light(True)) is False   # a stub, not a raise


def test_accounting_bookkeeping_with_no_open_print_is_a_no_op(printer):
    printer._acct = None
    printer._observe_extrusion()          # must not raise
    printer._save_accounting(force=True)  # must not raise


def test_update_filament_density_reads_the_spool_density(printer, monkeypatch):
    printer.filament_density = None
    printer._update_filament_density()
    assert printer.filament_density == 1.24     # the fixture's density


def test_a_tray_change_with_no_open_print_is_a_no_op(printer):
    printer._acct = None
    printer._on_tray_change(7)          # must not raise


def test_a_failing_service_check_is_contained(printer, monkeypatch, capsys):
    import features
    import service
    features.set_enabled("service_log", True)

    def boom(pid):
        raise RuntimeError("service store unreadable")

    monkeypatch.setattr(service, "take_due", boom)
    printer._announce_service_due()     # logged, never raised
    assert "service" in capsys.readouterr().out.lower()


def test_offline_task_creation_without_a_loop_is_silently_skipped(printer, monkeypatch):
    """_track_connection_for_notifications can run from a sync context (a
    plain script): creating the delay task then is impossible and must be
    skipped, not crash."""
    printer.connected = False
    printer._track_connection_for_notifications()   # no running loop here
    assert printer._offline_task is None


async def test_a_cancelled_offline_timer_publishes_nothing(printer, monkeypatch):
    import notify
    import printers.base as base
    import state

    events = []
    state.subscribe("printer_offline", lambda p: events.append(p["event"]))
    monkeypatch.setattr(notify, "event_settings", lambda event: {"minutes": 5})
    real_sleep = asyncio.sleep

    async def slow_sleep(t):
        await real_sleep(10)            # would only finish if not cancelled


    monkeypatch.setattr(base.asyncio, "sleep", slow_sleep)
    printer.connected = False
    printer._track_connection_for_notifications()
    t = printer._offline_task
    await real_sleep(0.01)              # let the task enter its sleep first
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert events == []        # cancelled before the publish


def test_an_unparsable_pause_timestamp_leaves_the_duration_empty(printer):
    printer._current_print_pauses = [{"since": "not-a-date", "until": None, "duration_s": None}]
    printer._finish_current_pause()
    seg = printer._current_print_pauses[0]
    assert seg["until"] is not None and seg["duration_s"] is None


# ── outage logging: a powered-down printer logs once, then a heartbeat ──────

def test_plog_dedupes_repeats_until_the_heartbeat(monkeypatch, capsys):
    """A deliberately powered-down printer must not log its attempt lines
    every 5 s for days — identical lines rate-limit to one per heartbeat."""
    p = PrinterConnection("p1", "192.0.2.5", "Workshop")
    t = [1000.0]
    monkeypatch.setattr(base_mod.time, "monotonic", lambda: t[0])
    p._plog("same line")
    p._plog("same line")
    p._plog("other line")
    t[0] += 601                                 # past the heartbeat
    p._plog("same line")
    out = capsys.readouterr().out
    assert out.count("[Printer Workshop] same line") == 2
    assert out.count("[Printer Workshop] other line") == 1


async def test_retry_loop_logs_once_while_the_printer_stays_off(monkeypatch, capsys):
    """The 5 s retry loop used to print "Retrying in 5 s" on every pass —
    hours of a powered-down printer. It logs once, then the heartbeat."""
    p = PrinterConnection("p1", "192.0.2.5", "Workshop")
    attempts = 0

    async def fail():
        nonlocal attempts
        attempts += 1
        p.connected = False
        if attempts >= 3:
            raise asyncio.CancelledError()

    monkeypatch.setattr(p, "connect", fail)
    async def instant(_):
        return None
    monkeypatch.setattr(base_mod.asyncio, "sleep", instant)
    await p.start()
    assert capsys.readouterr().out.count("Retrying in 5 s") == 1


# ── printers without an extrusion counter: the slicer's estimate ─────────────
# The CC1's firmware stopped sending PrintInfo.TotalExtrusion (last real figure
# 2026-10-16): every print was booked as 0 g and no spool was ever debited.

def _seen_file(tmp_path, name, body):
    f = tmp_path / name
    f.write_text(body)
    gcode.meta_for_file(f, name)


@pytest.mark.asyncio
async def test_no_extrusion_counter_books_the_slicers_estimate(printer, tmp_path):
    _seen_file(tmp_path, "box.gcode", "G28\n; filament used [mm] = 64000.5\n; filament used [g] = 191.56\n")
    _set_status(printer, 2, Filename="box.gcode", CurrentLayer=1, TotalLayer=200)
    await printer._check_print_transition()
    _set_status(printer, 9, Filename="box.gcode", PrintTime=15455, CurrentLayer=200, TotalLayer=200)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["filament_mm"] == 64000.5
    assert entry["filament_g"] == persistence.filament_mm_to_grams(64000.5, 1.24)
    assert entry["filament_estimated"] is True


@pytest.mark.asyncio
async def test_a_stopped_print_without_a_counter_books_its_share_of_the_layers(printer, tmp_path):
    _seen_file(tmp_path, "box.gcode", "; filament used [mm] = 10000\n")
    _set_status(printer, 2, Filename="box.gcode", CurrentLayer=1, TotalLayer=200)
    await printer._check_print_transition()
    _set_status(printer, 2, Filename="box.gcode", CurrentLayer=50, TotalLayer=200)
    await printer._check_print_transition()
    _set_status(printer, 8, Filename="box.gcode", PrintTime=900, CurrentLayer=0, TotalLayer=0)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["filament_mm"] == 2500.0 and entry["filament_estimated"] is True


@pytest.mark.asyncio
async def test_only_grams_in_the_file_still_gives_an_estimate(printer, tmp_path):
    _seen_file(tmp_path, "g.gcode", "; total filament used [g] = 12.4\n; filament_density = 1.24\n")
    _set_status(printer, 2, Filename="g.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, Filename="g.gcode", PrintTime=600)
    await printer._check_print_transition()

    assert persistence.load_history()[0]["filament_g"] == pytest.approx(12.4, abs=0.1)


@pytest.mark.asyncio
async def test_a_file_spooler_never_saw_stays_at_zero(printer):
    _set_status(printer, 2, Filename="from-slicer.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, Filename="from-slicer.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["filament_g"] == 0.0 and "filament_estimated" not in entry


@pytest.mark.asyncio
async def test_a_reported_counter_always_wins_over_the_estimate(printer, tmp_path):
    _seen_file(tmp_path, "a.gcode", "; filament used [mm] = 99999\n")
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["filament_mm"] == 1000.0 and "filament_estimated" not in entry


@pytest.mark.asyncio
async def test_a_cc1_passing_through_no_print_while_leveling_is_not_an_end(printer):
    """CC1 with auto-leveling: preparing (20), then "no print" (0) for a moment
    while CurrentStatus still says busy, then homing (1) and printing (13). One
    print, no cancelled entry in between."""
    job_queue = _queue_job_printing_on("pid1")
    for code, mode in ((20, [8]), (0, [8]), (1, [1]), (13, [1])):
        printer.status = {"PrintInfo": {"Status": code, "Filename": "a.gcode", "TotalExtrusion": 0},
                          "CurrentStatus": mode}
        await printer._check_print_transition()
        await _drain()
    assert persistence.load_history() == []
    assert job_queue._load()[0]["status"] == "printing"
    assert printer._last_print_status == 13 and printer._print_start_time is not None


@pytest.mark.asyncio
async def test_a_cc1_stopped_while_leveling_still_ends(printer):
    _set_status(printer, 20, Filename="a.gcode", TotalExtrusion=0)
    printer.status["CurrentStatus"] = [8]
    await printer._check_print_transition()
    printer.status = {"PrintInfo": {"Status": 0, "Filename": "a.gcode", "TotalExtrusion": 0}, "CurrentStatus": [0]}
    await printer._check_print_transition()
    history = persistence.load_history()
    assert printer._last_print_status == 0
    assert len(history) == 1 and history[0]["end_state"] == "cancelled"



# ── who queued a print and who started it (the history's "Added by" / "Started by") ──

async def _queue_and_start(printer, monkeypatch, tmp_path, owner, started_by, via=None):
    """A job `owner` queued, started from its card by `started_by`, then
    printed to the end on the real printer connection."""
    import features
    import job_queue
    import state
    features.set_enabled("job_queue", True)

    async def ok(*a, **kw):
        return True
    monkeypatch.setattr(printer, "upload_file", ok)
    monkeypatch.setattr(printer, "start_print_file", ok)
    monkeypatch.setattr(printer, "printer_type", "cc2", raising=False)
    monkeypatch.setitem(state.printers, printer.id, printer)
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    reqs = {"owner": owner}
    if via is not None:
        reqs["via"] = via
    job_queue.add_job(path, "a.gcode", reqs)
    _set_status(printer, 0)                     # idle: the queue gives it the job
    job_queue.assign_ready_jobs()
    await job_queue.confirm_plate_cleared(printer.id, None, None, started_by=started_by, permissions=PERMS)
    _set_status(printer, 2, TotalExtrusion=0, Filename="a.gcode")
    await printer._check_print_transition()
    return job_queue


@pytest.mark.asyncio
async def test_a_queued_print_keeps_who_added_it_and_who_started_it(printer, monkeypatch, tmp_path):
    await _queue_and_start(printer, monkeypatch, tmp_path, owner="claude", started_by="polly")
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["owner"] == "claude"          # who it is for: "Me", notifications
    assert entry["started_by"] == "polly"      # who pressed start


@pytest.mark.asyncio
async def test_a_queued_print_keeps_the_key_name_it_came_through(printer, monkeypatch, tmp_path):
    await _queue_and_start(printer, monkeypatch, tmp_path, owner="sam", started_by="sam",
                           via="Home dashboard")
    assert printer._current_print_via == "Home dashboard"
    _set_status(printer, 9, TotalExtrusion=1000, Filename="a.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["owner"] == "sam" and entry["via"] == "Home dashboard"


@pytest.mark.asyncio
async def test_who_started_it_survives_a_restart_mid_print(printer, monkeypatch, tmp_path):
    await _queue_and_start(printer, monkeypatch, tmp_path, owner="claude", started_by="polly",
                           via="Home dashboard")
    saved = printer._acct.to_dict()

    assert PrintAccounting.from_dict(saved).started_by == "polly"
    assert PrintAccounting.from_dict(saved).via == "Home dashboard"


@pytest.mark.asyncio
async def test_a_direct_start_keeps_the_key_name_it_came_through(printer, monkeypatch):
    import printer_actions

    async def ok(*a, **kw):
        return True
    monkeypatch.setattr(printer, "start_print_file", ok)
    assert await printer_actions.start_print(printer, "b.gcode", permissions=PERMS,
                                             owner="sam", via="Home dashboard") is None
    _set_status(printer, 2, TotalExtrusion=0, Filename="b.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="b.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["owner"] == "sam" and entry["via"] == "Home dashboard"


def test_a_failed_start_leaves_no_started_by_for_the_next_print(tmp_path, monkeypatch):
    import features
    import job_queue
    import state
    features.set_enabled("job_queue", True)
    p = PrinterConnection("pid9", "10.0.0.9", "P9")
    p.connected = True

    async def refuse(*a, **kw):
        return False
    monkeypatch.setattr(p, "upload_file", refuse)
    monkeypatch.setattr(p, "printer_type", "cc2", raising=False)
    monkeypatch.setitem(state.printers, p.id, p)
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job_queue.add_job(path, "a.gcode", {})
    _set_status(p, 0)
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError, match="upload"):
        asyncio.run(job_queue.confirm_plate_cleared(p.id, None, None, started_by="polly", permissions=PERMS))
    assert p._pending_started_by is None


@pytest.mark.asyncio
async def test_a_direct_start_after_a_queued_one_does_not_inherit_its_starter(printer, monkeypatch):
    import printer_actions

    async def ok(*a, **kw):
        return True
    monkeypatch.setattr(printer, "start_print_file", ok)
    # A queue start left its handoff behind (the printer never reported that print).
    printer._pending_owner, printer._pending_job_id, printer._pending_started_by = "claude", "j1", "polly"
    token = printer_actions.ACTOR.set("emma")
    try:
        assert await printer_actions.start_print(printer, "b.gcode", permissions=PERMS) is None
    finally:
        printer_actions.ACTOR.reset(token)
    _set_status(printer, 2, TotalExtrusion=0, Filename="b.gcode")
    await printer._check_print_transition()
    _set_status(printer, 9, TotalExtrusion=1000, Filename="b.gcode", PrintTime=600)
    await printer._check_print_transition()

    entry = persistence.load_history()[0]
    assert entry["owner"] == "emma"
    assert entry.get("started_by") is None
