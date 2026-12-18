"""T20: the print queue -- add/list/update/delete, assignment to a matching
idle printer, and confirm_plate_cleared's upload+start."""

import asyncio
import threading
import time

import pytest

import features
import job_queue
import state
import users

PERMS = frozenset(users.PERMISSION_KEYS)


class FakePrinter:
    def __init__(self, id, printer_type="cc2", state_="idle", connected=True, tray_spool=None):
        self.id = id
        self.name = f"Printer {id}"
        self.printer_type = printer_type
        self.connected = connected
        self._state = state_
        self._tray = tray_spool
        self.uploaded = None
        self.started = None
        self.upload_result = True
        self.start_result = True
        self._pending_job_id = None
        self._pending_owner = None
        self._pending_labels = None
        self.label_edits = []

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None, leveling=None):
        self._pending_started_by = started_by
        self._pending_leveling = leveling
        self._pending_owner, self._pending_job_id = owner, job_id
        self._pending_labels = dict(labels) if labels else None

    def set_print_labels(self, job_id, labels):
        if self._pending_job_id == job_id:
            self._pending_labels = dict(labels)
        self.label_edits.append((job_id, dict(labels)))
        return True

    def print_context(self):
        return {"print_id": None, "job_id": self._pending_job_id}

    def clear_pending_print(self):
        self._pending_started_by = None
        self._pending_owner = self._pending_job_id = self._pending_labels = None

    def to_dict(self):
        return {"state": self._state}

    def _tray_spool(self):
        return self._tray

    async def upload_file(self, local_path, remote_name, start_after=False):
        self.uploaded = (local_path, remote_name, start_after)
        return self.upload_result

    async def start_print_file(self, filename, print_opts=None):
        self.started = filename
        self.started_opts = print_opts
        return self.start_result


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    monkeypatch.setattr(state, "warmups", {})
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    yield


def _gcode(tmp_path, name="a.gcode", printer_model=None, estimate=None):
    path = tmp_path / name
    head = ""
    if printer_model:
        head += f"; printer_model = {printer_model}\n"
    if estimate:
        head += f"; estimated printing time (normal mode) = {estimate}\n"
    path.write_bytes(head.encode() + b"x" * 100)
    return path


def test_add_job_stores_file_and_requirements(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode",
                             {"printer_type": "cc2", "material": "PLA", "quantity": 2, "priority": 5})
    assert job["status"] == "queued" and job["quantity"] == 2 and job["priority"] == 2    # held to Urgent
    assert job["material"] == "PLA"
    assert (job_queue.QUEUE_DIR / f"{job['id']}.gcode").exists()
    assert job_queue.list_jobs() == [dict(job, ready_on=None)]    # ready_on: only in the list


def test_add_job_rejects_unknown_specific_printer(tmp_path):
    with pytest.raises(job_queue.QueueError):
        job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_id": "does-not-exist"})


def test_add_job_reads_the_gcode_printer_model(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path, printer_model="centauri carbon 2"), "a.gcode", {})
    assert job["gcode_printer_model"] == "centauri carbon 2"


def test_list_jobs_sorts_active_first_by_priority_then_age(tmp_path):
    low = job_queue.add_job(_gcode(tmp_path, "low.gcode"), "low.gcode", {"priority": 1})
    high = job_queue.add_job(_gcode(tmp_path, "high.gcode"), "high.gcode", {"priority": 9})
    jobs = job_queue.list_jobs()
    assert [j["id"] for j in jobs] == [high["id"], low["id"]]


def test_list_jobs_puts_the_job_ready_on_a_printer_first(tmp_path):
    ready = job_queue.add_job(_gcode(tmp_path, "ready.gcode"), "ready.gcode", {})
    waiting = job_queue.add_job(_gcode(tmp_path, "waiting.gcode"), "waiting.gcode", {})
    jobs = job_queue._load()
    jobs[0]["status"] = "assigned"
    job_queue._save(jobs)
    assert [j["id"] for j in job_queue.list_jobs()] == [ready["id"], waiting["id"]]


def _queued_names():
    return [j["filename"] for j in job_queue.list_jobs() if j["status"] == "queued"]


def test_waiting_jobs_go_oldest_first_and_can_be_moved(tmp_path):
    for n in ("a", "b", "c"):
        job_queue.add_job(_gcode(tmp_path, f"{n}.gcode"), f"{n}.gcode", {})
    ids = {j["filename"]: j["id"] for j in job_queue.list_jobs()}
    assert _queued_names() == ["a.gcode", "b.gcode", "c.gcode"]
    job_queue.update_job(ids["c.gcode"], {"move": "up"})
    assert _queued_names() == ["a.gcode", "c.gcode", "b.gcode"]
    job_queue.update_job(ids["a.gcode"], {"move": "down"})
    assert _queued_names() == ["c.gcode", "a.gcode", "b.gcode"]
    job_queue.update_job(ids["c.gcode"], {"move": "up"})       # already first: nothing changes
    assert _queued_names() == ["c.gcode", "a.gcode", "b.gcode"]


def test_moving_past_a_higher_priority_job_sticks(tmp_path):
    job_queue.add_job(_gcode(tmp_path, "low.gcode"), "low.gcode", {})
    high = job_queue.add_job(_gcode(tmp_path, "high.gcode"), "high.gcode", {"priority": 9})
    assert _queued_names() == ["high.gcode", "low.gcode"]
    job_queue.update_job(high["id"], {"move": "down"})
    assert _queued_names() == ["low.gcode", "high.gcode"]
    # a new job with no priority still goes last
    job_queue.add_job(_gcode(tmp_path, "new.gcode"), "new.gcode", {})
    assert _queued_names() == ["low.gcode", "high.gcode", "new.gcode"]


def test_a_new_job_with_priority_goes_before_lower_ones(tmp_path):
    job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.add_job(_gcode(tmp_path, "rush.gcode"), "rush.gcode", {"priority": 5})
    assert _queued_names() == ["rush.gcode", "a.gcode", "b.gcode"]


def test_a_free_printer_gets_the_job_at_the_top(tmp_path):
    state.printers["p1"] = FakePrinter("p1")
    job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.update_job(b["id"], {"move": "up"})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(b["id"])["status"] == "assigned"
    assert _queued_names() == ["a.gcode"]


def test_moving_the_ready_job_down_gives_its_printer_the_next_one(tmp_path):
    state.printers["p1"] = FakePrinter("p1")
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(a["id"])["status"] == "assigned"
    job_queue.update_job(a["id"], {"move": "down"})
    assert job_queue.get_job(b["id"])["assigned_printer_id"] == "p1"
    assert job_queue.get_job(a["id"])["status"] == "queued"
    assert [j["filename"] for j in job_queue.list_jobs()] == ["b.gcode", "a.gcode"]


def test_moving_a_job_up_past_the_ready_one_takes_its_printer(tmp_path):
    state.printers["p1"] = FakePrinter("p1")
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.assign_ready_jobs()
    job_queue.update_job(b["id"], {"move": "up"})
    assert job_queue.get_job(b["id"])["assigned_printer_id"] == "p1"
    assert job_queue.get_job(a["id"])["status"] == "queued"


def test_a_ready_job_moved_down_gets_its_printer_back_if_the_next_cant_use_it(tmp_path):
    state.printers["p1"] = FakePrinter("p1", printer_type="cc1")
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {"printer_type": "cc2"})
    job_queue.assign_ready_jobs()
    job_queue.update_job(a["id"], {"move": "down"})
    assert job_queue.get_job(a["id"])["assigned_printer_id"] == "p1"
    assert job_queue.get_job(b["id"])["status"] == "queued"


def test_a_job_further_down_starts_on_the_free_printer_and_the_ready_one_waits_again(tmp_path):
    printer = FakePrinter("p1", state_="complete")
    state.printers["p1"] = printer
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(a["id"])["assigned_printer_id"] == "p1"
    run(job_queue.confirm_plate_cleared("p1", None, b["id"], permissions=PERMS))
    assert printer.uploaded[1] == "b.gcode"
    assert job_queue.get_job(b["id"])["status"] == "printing"
    waiting = job_queue.get_job(a["id"])
    assert waiting["status"] == "queued" and waiting["assigned_printer_id"] is None
    job_queue.assign_ready_jobs()       # the printer is busy with b now
    assert job_queue.get_job(a["id"])["status"] == "queued"


def test_the_job_shown_in_the_dialog_starts_even_if_the_queue_was_reordered(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.assign_ready_jobs()
    job_queue.update_job(b["id"], {"move": "up"})      # someone reorders while the dialog is open
    run(job_queue.confirm_plate_cleared("p1", None, a["id"], permissions=PERMS))
    assert printer.uploaded[1] == "a.gcode"
    assert job_queue.get_job(b["id"])["status"] == "queued"


def test_a_job_for_another_printer_is_not_started_here(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    state.printers["p2"] = FakePrinter("p2", state_="printing")
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {"printer_id": "p2"})
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("p1", None, b["id"], permissions=PERMS))
    assert not printer.uploaded
    assert job_queue.get_job(a["id"])["status"] == "assigned"
    assert job_queue.get_job(b["id"])["status"] == "queued"


def test_a_job_that_is_not_waiting_is_not_started(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.update_job(b["id"], {"status": "cancelled"})
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("p1", None, b["id"], permissions=PERMS))
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("p1", None, "nope", permissions=PERMS))
    assert not printer.uploaded


def test_only_jobs_in_the_queue_can_be_moved(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"move": "up"})
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job("nope", {"move": "up"})
    other = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(other["id"], {"move": "sideways"})


def test_update_job_changes_priority_and_quantity(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    updated = job_queue.update_job(job["id"], {"priority": 1, "quantity": 3})
    assert updated["priority"] == 1 and updated["quantity"] == 3
    assert job_queue.update_job(job["id"], {"priority": -9})["priority"] == -1      # held to Low
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"priority": "high"})


def test_update_job_can_cancel_a_queued_job(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    cancelled = job_queue.update_job(job["id"], {"status": "cancelled"})
    assert cancelled["status"] == "cancelled"


def test_a_job_keeps_its_note_trimmed_and_cut_to_length(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"note": "  support in the tunnel\r\nstart after the flow test  "})
    assert job["note"] == "support in the tunnel\nstart after the flow test"
    long = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {"note": "x" * 900})
    assert len(long["note"]) == job_queue.NOTE_MAX
    assert job_queue.add_job(_gcode(tmp_path, "c.gcode"), "c.gcode", {"note": "   "})["note"] is None


def test_a_note_can_be_written_also_after_the_job_has_printed(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    assert job_queue.update_job(job["id"], {"note": "printed fine at 250 °C"})["note"] == "printed fine at 250 °C"
    assert job_queue.update_job(job["id"], {"note": ""})["note"] is None
    with pytest.raises(job_queue.QueueError):          # anything else still needs the job in the queue
        job_queue.update_job(job["id"], {"note": "x", "priority": 3})


def test_a_job_keeps_its_project_on_one_line(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"project": "  Kalibrering\n  CC1  "})
    assert job["project"] == "Kalibrering CC1"
    assert len(job_queue.clean_project("p" * 99)) == job_queue.PROJECT_MAX
    assert job_queue.clean_project(" ") is None


def test_project_and_note_can_be_changed_together_after_printing(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"project": "Borreguide"})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    changed = job_queue.update_job(job["id"], {"project": "Kalibrering", "note": "ok"})
    assert changed["project"] == "Kalibrering" and changed["note"] == "ok"
    assert job_queue.list_jobs()[0]["project"] == "Kalibrering"


def test_a_job_takes_an_order_number_by_the_historys_rules(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"reference": " 4711 "})
    assert job["reference"] == "4711"
    assert job_queue.update_job(job["id"], {"reference": ""})["reference"] is None
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"reference": "x" * 41})


def test_a_finished_print_can_be_marked_ok_or_failed(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    with pytest.raises(job_queue.QueueError):              # not printed yet
        job_queue.update_job(job["id"], {"result": "ok"})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    assert job_queue.update_job(job["id"], {"result": "failed"})["result"] == "failed"
    assert job_queue.update_job(job["id"], {"result": None})["result"] is None
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"result": "meh"})


def test_print_again_queues_the_same_file_with_its_labels(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode",
                             {"material": "PETG", "project": "Garmin", "reference": "ORD-7", "note": "tree", "owner": "anna"})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    again = job_queue.print_again(job["id"], owner="bob")
    assert again["id"] != job["id"] and again["status"] == "queued" and again["filename"] == "a.gcode"
    assert (again["material"], again["project"], again["reference"], again["note"]) == ("PETG", "Garmin", "ORD-7", "tree")
    assert again["owner"] == "bob" and again.get("result") is None
    assert (job_queue.QUEUE_DIR / f"{again['id']}.gcode").read_bytes() == (job_queue.QUEUE_DIR / f"{job['id']}.gcode").read_bytes()
    assert not list(job_queue.QUEUE_DIR.glob("again-*"))
    assert job_queue.get_job(job["id"])["status"] == "cancelled"       # the old one is left as it was


def test_print_again_keeps_the_due_date(tmp_path):
    due = 4_000_000_000.0
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"due": due})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    assert job_queue.print_again(job["id"])["due"] == due


def test_print_again_refuses_a_job_still_in_the_queue_or_without_its_file(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    with pytest.raises(job_queue.QueueError):
        job_queue.print_again(job["id"])
    job_queue.update_job(job["id"], {"status": "cancelled"})
    (job_queue.QUEUE_DIR / f"{job['id']}.gcode").unlink()
    with pytest.raises(job_queue.QueueError, match="no longer kept"):
        job_queue.print_again(job["id"])


def test_a_job_can_be_moved_straight_to_a_place(tmp_path):
    ids = [job_queue.add_job(_gcode(tmp_path, f"{n}.gcode"), f"{n}.gcode", {})["id"] for n in "abcd"]
    job_queue.update_job(ids[3], {"move_to": 0})
    assert [j["id"] for j in job_queue.list_jobs()] == [ids[3], ids[0], ids[1], ids[2]]
    job_queue.update_job(ids[3], {"move_to": 99})                      # past the end: last
    assert [j["id"] for j in job_queue.list_jobs()] == [ids[0], ids[1], ids[2], ids[3]]
    job_queue.update_job(ids[0], {"move_to": 2})
    assert [j["id"] for j in job_queue.list_jobs()] == [ids[1], ids[2], ids[0], ids[3]]
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(ids[0], {"move_to": "top"})


def test_a_waiting_job_can_be_tied_to_a_printer_and_back(tmp_path):
    state.printers["a"] = FakePrinter("a", "cc1", state_="printing")
    state.printers["b"] = FakePrinter("b", "cc1")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_type": "cc1"})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["assigned_printer_id"] == "b"
    moved = job_queue.update_job(job["id"], {"printer_id": "a"})        # a is busy: it waits for a
    assert moved["printer_id"] == "a" and moved["status"] == "queued" and moved["assigned_printer_id"] is None
    again = job_queue.update_job(job["id"], {"printer_id": ""})          # any printer again: b takes it
    assert again["printer_id"] is None and again["assigned_printer_id"] == "b"
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"printer_id": "nope"})


def test_raising_a_jobs_priority_puts_it_first_and_lowering_it_last(tmp_path):
    ids = [job_queue.add_job(_gcode(tmp_path, f"{n}.gcode"), f"{n}.gcode", {})["id"] for n in "abc"]
    job_queue.update_job(ids[2], {"priority": 2})          # Urgent
    job_queue.update_job(ids[0], {"priority": -1})         # Low
    assert [j["id"] for j in job_queue.list_jobs()] == [ids[2], ids[1], ids[0]]


def test_due_priority_follows_the_slack_left():
    day = 24 * 3600
    job = {"due": 1_000_000.0 + 10 * day, "print_info": {"print_time": 2 * 3600}, "quantity": 1}
    assert job_queue.due_priority(job, 1_000_000.0) == 0                     # 10 days: Normal
    assert job_queue.due_priority(job, 1_000_000.0 + 8 * day) == 1           # 2 days left: High
    assert job_queue.due_priority(job, 1_000_000.0 + 9 * day) == 2           # under a day once printed: Urgent
    assert job_queue.due_priority(job, 1_000_000.0 + 11 * day) == 2          # late: still Urgent
    assert job_queue.due_priority(job, 1_000_000.0 - 10 * day) == -1         # three weeks: Low
    assert job_queue.due_priority({"due": None}, 0) is None
    copies = dict(job, quantity=24)                                          # 24 x 2 h = 2 days of printing
    assert job_queue.due_priority(copies, 1_000_000.0 + 6 * day) == 1        # 4 days left, 2 of printing
    assert job_queue.due_priority(copies, 1_000_000.0 + 7.5 * day) == 2


def test_a_due_date_sets_and_keeps_the_priority(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {"due": now[0] + 5 * 24 * 3600})
    assert b["priority"] == 0 and b["due"] == now[0] + 5 * 24 * 3600
    now[0] += 3 * 24 * 3600                                                 # two days left now
    assert job_queue.apply_due_priorities() is True
    assert [j["id"] for j in job_queue.list_jobs()] == [b["id"], a["id"]]    # High goes first
    assert job_queue.apply_due_priorities() is False                         # nothing more to change
    assert job_queue.update_job(b["id"], {"due": None})["due"] is None
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(b["id"], {"due": "tomorrow"})


def test_update_job_refuses_unknown_job():
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job("nope", {"priority": 1})


def test_delete_job_removes_record_and_file(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    path = job_queue.QUEUE_DIR / f"{job['id']}.gcode"
    assert path.exists()
    job_queue.delete_job(job["id"])
    assert job_queue.list_jobs() == [] and not path.exists()
    with pytest.raises(job_queue.QueueError):
        job_queue.delete_job(job["id"])


def test_assign_ready_jobs_matches_idle_printer_by_type(tmp_path):
    state.printers["p1"] = FakePrinter("p1", printer_type="cc2")
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_type": "cc2"})
    job_queue.assign_ready_jobs()
    jobs = job_queue.list_jobs()
    assert jobs[0]["status"] == "assigned" and jobs[0]["assigned_printer_id"] == "p1"


def test_assign_ready_jobs_skips_disconnected_or_busy_printers(tmp_path):
    state.printers["p1"] = FakePrinter("p1", connected=False)
    state.printers["p2"] = FakePrinter("p2", state_="printing")
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.assign_ready_jobs()
    assert job_queue.list_jobs()[0]["status"] == "queued"


def test_assign_ready_jobs_does_nothing_when_feature_off(tmp_path):
    features.set_enabled("job_queue", False)
    state.printers["p1"] = FakePrinter("p1")
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.assign_ready_jobs()
    assert job_queue.list_jobs()[0]["status"] == "queued"


def test_assign_ready_jobs_prefers_material_match(tmp_path, monkeypatch):
    monkeypatch.setattr(job_queue, "_spool_material", lambda p: {"p1": "PETG", "p2": "PLA"}.get(p.id))
    state.printers["p1"] = FakePrinter("p1")
    state.printers["p2"] = FakePrinter("p2")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"material": "PLA"})
    job_queue.assign_ready_jobs()
    assigned = job_queue.list_jobs()[0]
    assert assigned["assigned_printer_id"] == "p2"


def test_assign_ready_jobs_rejects_a_clearly_wrong_printer_model(tmp_path):
    state.printers["p1"] = FakePrinter("p1", printer_type="cc1")
    job_queue.add_job(_gcode(tmp_path, printer_model="centauri carbon 2"), "a.gcode", {})
    job_queue.assign_ready_jobs()
    assert job_queue.list_jobs()[0]["status"] == "queued"


def test_confirm_plate_cleared_uploads_and_starts_then_consumes_one_unit(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {"quantity": 2})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    assert printer.uploaded[2] is True  # start_after
    printing, job = job_queue.list_jobs()
    assert job["quantity"] == 1 and job["status"] == "queued" and job["assigned_printer_id"] is None
    # the copy now on the printer has its own entry
    assert printing["status"] == "printing" and printing["assigned_printer_id"] == "p1"
    assert printing["quantity"] == 1 and printing["run_of"] == job["id"] and printing["id"] != job["id"]


def test_confirm_plate_cleared_leaves_the_job_printing_not_done(tmp_path):
    state.printers["p1"] = FakePrinter("p1")
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {"quantity": 1})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    job = job_queue.list_jobs()[0]
    assert job["status"] == "printing" and job["assigned_printer_id"] == "p1"


def test_confirm_plate_cleared_hands_the_job_labels_to_the_print(tmp_path):
    """The planned labels ride on the print from the start, so the history entry
    it becomes needs no copy from the job after the write (#240)."""
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode",
                      {"reference": "ORD-7", "project": "Garmin", "note": "tree support"})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    assert printer._pending_labels == {"reference": "ORD-7", "project": "Garmin",
                                       "note": "tree support"}


def _printing_on_p1(tmp_path, quantity=1):
    state.printers["p1"] = FakePrinter("p1")
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {"quantity": quantity})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))


@pytest.mark.parametrize("end_state, status", [("complete", "done"), ("error", "error"), ("cancelled", "stopped")])
def test_the_printing_job_follows_how_the_print_ended(tmp_path, end_state, status):
    _printing_on_p1(tmp_path)
    job_queue.print_started("p1")
    job_queue.print_ended("p1", end_state, "Nozzle clog" if end_state == "error" else None)
    job = job_queue.list_jobs()[0]
    assert job["status"] == status and job["finished_at"]
    assert job["error"] == ("Nozzle clog" if status == "error" else None)


def test_a_print_ending_on_another_printer_leaves_the_job_alone(tmp_path):
    _printing_on_p1(tmp_path)
    job_queue.print_ended("p2", "complete")
    assert job_queue.list_jobs()[0]["status"] == "printing"


def test_editing_a_printing_jobs_labels_reaches_its_print(tmp_path):
    """A label edited while the print runs goes to the print record, so the entry
    written at the end carries it: the record is the one owner (#240). Updated
    directly under the print-fields actor (#292)."""
    _printing_on_p1(tmp_path)
    job = job_queue.list_jobs()[0]
    job_queue.update_job(job["id"], {"reference": "ORD-9", "note": "stop at layer 40"})
    assert state.printers["p1"].label_edits == [
        (job["id"], {"reference": "ORD-9", "note": "stop at layer 40"})]


def test_a_printer_error_during_a_label_edit_rolls_the_job_back(tmp_path):
    """Anything raised by the printer handoff rolls the saved job back, so a
    failure other than a refusal cannot leave the job and print labelled apart."""
    _printing_on_p1(tmp_path)
    job = job_queue.list_jobs()[0]
    printer = state.printers["p1"]

    def boom(job_id, labels):
        raise RuntimeError("handoff exploded")

    printer.set_print_labels = boom
    with pytest.raises(RuntimeError, match="handoff exploded"):
        job_queue.update_job(job["id"], {"reference": "ORD-9"})
    assert job_queue.get_job(job["id"])["reference"] is None


def test_editing_a_printing_jobs_labels_is_refused_while_its_print_is_ending(tmp_path):
    _printing_on_p1(tmp_path)
    job = job_queue.list_jobs()[0]
    printer = state.printers["p1"]
    state.mark_print_finishing("run-1")
    printer.print_context = lambda: {"print_id": "run-1", "job_id": job["id"]}
    try:
        with pytest.raises(job_queue.QueueError) as info:
            job_queue.update_job(job["id"], {"reference": "ORD-9"})
    finally:
        state.clear_print_finishing("run-1")
    assert "finish" in str(info.value).lower()
    assert job_queue.get_job(job["id"])["reference"] is None
    assert printer.label_edits == []


def test_editing_a_printing_jobs_labels_is_refused_while_its_orphaned_print_is_ending(tmp_path):
    """The orphaned print has no live accounting on the printer; the stored
    running row still tells the queue that its print is ending."""
    from printaccount import PrintAccounting, save_active
    _printing_on_p1(tmp_path)
    job = job_queue.list_jobs()[0]
    printer = state.printers["p1"]
    save_active("p1", PrintAccounting(print_id="run-orphan", filename="a.gcode",
                                      job_id=job["id"]))
    state.mark_print_finishing("run-orphan")
    try:
        with pytest.raises(job_queue.QueueError) as info:
            job_queue.update_job(job["id"], {"reference": "ORD-9"})
    finally:
        state.clear_print_finishing("run-orphan")
    assert "finish" in str(info.value).lower()
    assert job_queue.get_job(job["id"])["reference"] is None
    assert printer.label_edits == []


def test_the_printing_copy_carries_its_own_id_to_the_printer(tmp_path):
    """With copies left, the print is the run copy, not the queued parent: the
    printer must carry the id the record and the label edits will point at."""
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {"quantity": 2})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    printing = next(j for j in job_queue.list_jobs() if j["status"] == "printing")
    assert printing["quantity"] == 1 and printing["run_of"]
    assert printer._pending_job_id == printing["id"]


def test_a_copy_that_printed_is_linked_not_the_queued_parent(tmp_path):
    _printing_on_p1(tmp_path, quantity=2)
    listed = job_queue.list_jobs()
    printing = next(j for j in listed if j["status"] == "printing")
    parent = next(j for j in listed if j["id"] != printing["id"])
    job_queue.link_print("h1", printing["id"])
    by_id = {j["id"]: j for j in job_queue.list_jobs()}
    assert by_id[printing["id"]]["history_id"] == "h1"
    assert "history_id" not in by_id[parent["id"]]


def test_linking_a_finished_print_records_its_history_id(tmp_path):
    """The queue learns which row its job became from the finished-record event,
    which is only sent after the append."""
    _printing_on_p1(tmp_path)
    job = job_queue.list_jobs()[0]
    job_queue.link_print("h1", job["id"])
    assert job_queue.list_jobs()[0]["history_id"] == "h1"


def test_linking_an_unknown_job_changes_nothing(tmp_path):
    _printing_on_p1(tmp_path)
    job_queue.link_print("h1", "nope")
    assert "history_id" not in job_queue.list_jobs()[0]


def test_only_the_copy_that_printed_is_done(tmp_path):
    _printing_on_p1(tmp_path, quantity=2)
    job_queue.print_started("p1")
    job_queue.print_ended("p1", "complete")
    by_status = {j["status"]: j for j in job_queue.list_jobs()}
    assert set(by_status) == {"done", "queued"} and by_status["queued"]["quantity"] == 1


def test_a_printer_just_sent_a_job_gets_no_new_one_until_it_reports_printing(tmp_path):
    _printing_on_p1(tmp_path, quantity=2)
    job_queue.assign_ready_jobs()     # p1 still says idle: the start hasn't shown up yet
    assert [j["status"] for j in job_queue.list_jobs()] == ["printing", "queued"]
    job_queue.print_started("p1")
    job_queue.print_ended("p1", "complete")
    job_queue.assign_ready_jobs()
    assert job_queue.list_jobs()[0]["status"] == "assigned"


def test_a_job_the_printer_never_started_is_given_up_on(tmp_path):
    import time
    _printing_on_p1(tmp_path)
    job_queue.expire_unstarted(time.time() + 60)
    assert job_queue.list_jobs()[0]["status"] == "printing"
    job_queue.expire_unstarted(time.time() + job_queue.START_TIMEOUT_S + 1)
    job = job_queue.list_jobs()[0]
    assert job["status"] == "error" and "never started" in job["error"]


def test_a_job_that_did_start_is_not_given_up_on(tmp_path):
    import time
    _printing_on_p1(tmp_path)
    job_queue.print_started("p1")
    job_queue.expire_unstarted(time.time() + job_queue.START_TIMEOUT_S + 1)
    assert job_queue.list_jobs()[0]["status"] == "printing"


def test_finished_jobs_are_listed_newest_first(tmp_path):
    a = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    b = job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {})
    job_queue.update_job(a["id"], {"status": "cancelled"})
    jobs = job_queue._load()
    for j in jobs:
        j["finished_at"] = "2026-11-18T10:00:00" if j["id"] == a["id"] else "2026-11-18T11:00:00"
        j["status"] = "done" if j["id"] == b["id"] else j["status"]
    job_queue._save(jobs)
    assert [j["id"] for j in job_queue.list_jobs()] == [b["id"], a["id"]]


def test_confirm_plate_cleared_refuses_without_an_assigned_job(tmp_path):
    state.printers["p1"] = FakePrinter("p1")
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))


def test_confirm_plate_cleared_refuses_unknown_printer():
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("nope", permissions=PERMS))


def test_add_existing_job_ties_to_that_printer_and_needs_no_file():
    state.printers["p1"] = FakePrinter("p1", printer_type="cc2")
    job = job_queue.add_existing_job("p1", "/local/benchy.gcode", {"quantity": 2})
    assert job["source"] == "printer_file"
    assert job["printer_id"] == "p1" and job["printer_type"] == "cc2"
    assert job["filename"] == "/local/benchy.gcode"
    assert not (job_queue.QUEUE_DIR / f"{job['id']}.gcode").exists()


def test_add_existing_job_refuses_unknown_printer():
    with pytest.raises(job_queue.QueueError):
        job_queue.add_existing_job("nope", "/local/a.gcode", {})


def test_confirm_plate_cleared_starts_an_existing_printer_file_without_uploading():
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_existing_job("p1", "/local/benchy.gcode", {"quantity": 1})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    assert printer.uploaded is None  # never uploaded, only started
    assert printer.started == "/local/benchy.gcode"
    assert job_queue.list_jobs()[0]["status"] == "printing"


def test_confirm_plate_cleared_hands_the_levelling_choice_to_the_print():
    # #315: what the start dialog chose rides on print_started to the warm-up.
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_existing_job("p1", "/local/benchy.gcode", {"quantity": 1})
    job_queue.assign_ready_jobs()
    run(job_queue.confirm_plate_cleared("p1", {"leveling": True}, permissions=PERMS))
    assert printer._pending_leveling is True


def test_confirm_plate_cleared_leaves_job_assigned_when_start_fails(tmp_path):
    printer = FakePrinter("p1")
    printer.upload_result = False
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError):
        run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    job = job_queue.list_jobs()[0]
    assert job["status"] == "assigned" and job["error"]
    assert printer._pending_job_id is None and printer._pending_owner is None
    assert printer._pending_labels is None
    assert printer._pending_leveling is None


def test_confirm_clears_the_pending_ids_on_an_unexpected_error(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.assign_ready_jobs()

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    printer.upload_file = boom
    with pytest.raises(RuntimeError):
        run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    assert printer._pending_job_id is None and printer._pending_owner is None
    assert printer._pending_labels is None


def test_expire_clears_the_pending_ids_of_a_print_that_never_started(tmp_path):
    _printing_on_p1(tmp_path)
    printer = state.printers["p1"]
    job = job_queue.list_jobs()[0]
    assert printer._pending_job_id == job["id"]

    job_queue.expire_unstarted(now=time.time() + job_queue.START_TIMEOUT_S + 1)

    assert job_queue.list_jobs()[0]["status"] == "error"
    assert printer._pending_job_id is None and printer._pending_owner is None
    assert printer._pending_labels is None


def test_queued_file_keeps_its_print_info_for_the_start_dialog(tmp_path):
    path = tmp_path / "two.gcode"
    path.write_bytes(b"; estimated printing time (normal mode) = 1h 8m 44s\n; filament used [g] = 36.21\n"
                     b"; filament_colour = #F2754E;#000000\n; filament_type = PETG;PLA\n" + b"x" * 100)
    job_queue.add_job(path, "two.gcode", {})
    info = job_queue.list_jobs()[0]["print_info"]
    assert info == {"version": job_queue.PRINT_INFO_VERSION, "print_time": 4124, "filament_g": 36.21,
                    "filament_m": None, "layers": None, "layer_height": None, "height_mm": None,
                    "color_map": [{"t": 0, "color": "#F2754E", "name": "PETG"},
                                  {"t": 1, "color": "#000000", "name": "PLA"}]}


def test_jobs_queued_before_print_info_get_it_when_listed(tmp_path):
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    jobs = job_queue._load()
    del jobs[0]["print_info"]
    job_queue._save(jobs)
    info = job_queue.list_jobs()[0]["print_info"]
    assert info["print_time"] is None and info["color_map"] == []
    assert info["version"] == job_queue.PRINT_INFO_VERSION
    assert "print_info" in job_queue._load()[0]


def test_clean_print_opts_keeps_only_the_start_dialog_choices():
    assert job_queue.clean_print_opts(None) is None
    assert job_queue.clean_print_opts({"leveling": 1, "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 2}], "rm": "-rf"}) == {
        "leveling": True, "timelapse": False, "smooth_plate": False, "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 2}]}
    assert "slot_map" not in job_queue.clean_print_opts({"slot_map": "all"})


def test_confirm_plate_cleared_starts_with_the_dialog_choices(tmp_path):
    printer = FakePrinter("p1")
    state.printers["p1"] = printer
    job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    job_queue.assign_ready_jobs()
    opts = {"leveling": True, "timelapse": False, "smooth_plate": False, "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 1}]}
    run(job_queue.confirm_plate_cleared("p1", opts, permissions=PERMS))
    assert printer.uploaded[2] is False   # uploaded, then started with the options
    assert printer.started == "a.gcode" and printer.started_opts == opts
    assert job_queue.list_jobs()[0]["status"] == "printing"


def test_confirm_route_passes_the_dialog_choices(monkeypatch):
    import http_admin
    import http_handler
    h = http_handler.SPHandler.__new__(http_handler.SPHandler)
    h.path = "/api/queue/p1/confirm"
    h._can_see_printer = lambda pid: True
    h._read_body = lambda: b'{"print_opts": {"leveling": true}}'
    h.headers = {}
    got = []
    h._json = lambda body, code=200: got.append((code, body))

    kwargs_seen = {}

    async def confirm(printer_id, print_opts=None, job_id=None, **kwargs):
        kwargs_seen.update(kwargs)
        return {"printer": printer_id, "opts": print_opts, "started_by": kwargs.get("started_by")}
    monkeypatch.setattr(job_queue, "confirm_plate_cleared", confirm)
    monkeypatch.setattr(http_admin, "current_user", lambda handler: "polly")    # who pressed start
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    monkeypatch.setattr(http_admin.http_common, "ws_loop", lambda: loop)
    h._handle_queue_confirm()
    loop.call_soon_threadsafe(loop.stop)
    assert got == [(200, {"ok": True, "job": {"printer": "p1", "started_by": "polly",
                                              "opts": {"leveling": True, "timelapse": False, "smooth_plate": False}}})]
    assert "permissions" in kwargs_seen


def test_confirm_route_answers_503_before_the_ws_loop_exists(monkeypatch):
    """Startup: the asyncio loop is not adopted yet. Handing None to
    run_coroutine_threadsafe used to fall through to the generic handler and
    answer 500; say "Server not ready" and start nothing instead."""
    import http_admin
    import http_handler
    h = http_handler.SPHandler.__new__(http_handler.SPHandler)
    h.path = "/api/queue/p1/confirm"
    h._can_see_printer = lambda pid: True
    h._read_body = lambda: b'{"print_opts": {"leveling": true}}'
    got = []
    h._json = lambda body, code=200: got.append((code, body))
    started = []

    async def confirm(*args, **kwargs):
        started.append(args)
    monkeypatch.setattr(job_queue, "confirm_plate_cleared", confirm)
    monkeypatch.setattr(http_admin.http_common, "ws_loop", lambda: None)
    h._handle_queue_confirm()
    assert got == [(503, {"error": "Server not ready"})]
    assert started == []


def test_queue_upload_route_takes_its_query():
    """The app posts files to /api/queue/upload?name=...&printer_id=...: the route must match
    with the query on, or every upload answers 404 Not found."""
    import http_handler
    h = http_handler.SPHandler.__new__(http_handler.SPHandler)
    h.path = "/api/queue/upload?name=part.gcode&printer_id=abc&quantity=1"
    calls = []
    h._check_auth = lambda: True
    h._require = lambda perm: calls.append(perm) or True
    h._handle_queue_upload = lambda: calls.append("upload")
    h._json = lambda body, code=200: calls.append((code, body))
    h.do_POST()
    assert calls == ["print.queue", "upload"]


def test_jobs_keep_their_owner_in_the_list(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"owner": "anna"})
    assert [j["owner"] for j in job_queue.list_jobs() if j["id"] == job["id"]] == ["anna"]


# ── error branches (G3: every failure mode pinned) ───────────────────────────

def test_add_job_gives_a_readable_error_for_an_unreadable_gcode(tmp_path, monkeypatch):
    bad = tmp_path / "bad.gcode"
    bad.write_bytes(b"not really gcode")
    monkeypatch.setattr(job_queue, "meta_for_file", lambda path, name: (_ for _ in ()).throw(RuntimeError("decode boom")))
    with pytest.raises(job_queue.QueueError, match="Could not read the g-code file: RuntimeError"):
        job_queue.add_job(bad, "bad.gcode", {})


def test_list_jobs_survives_an_unreadable_gcode_meta(tmp_path, monkeypatch):
    import json
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    qf = job_queue.QUEUE_FILE
    jobs = json.loads(qf.read_text())
    for j in jobs:
        j.pop("print_info", None)
    qf.write_text(json.dumps(jobs))
    monkeypatch.setattr(job_queue, "meta_for_file", lambda path, name: (_ for _ in ()).throw(RuntimeError("boom")))
    assert job_queue.list_jobs()[0]["print_info"] == {"version": job_queue.PRINT_INFO_VERSION}   # not read again


def test_the_spool_material_is_none_when_spoolman_is_off():
    import features
    features.set_enabled("spoolman", False)
    assert job_queue._spool_material(FakePrinter("p1", tray_spool=5)) is None


def test_the_spool_material_is_none_without_a_linked_tray():
    assert job_queue._spool_material(FakePrinter("p1", tray_spool=None)) is None


def test_the_spool_material_is_none_when_spoolman_is_broken(monkeypatch):
    import features
    features.set_enabled("spoolman", True)
    p = FakePrinter("p1", tray_spool=5)

    def boom():
        raise RuntimeError("spoolman down")

    p._tray_spool = boom
    assert job_queue._spool_material(p) is None      # "can't tell", not a crash


def test_updating_a_job_that_left_the_queue_is_refused(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    jobs = job_queue._load()
    jobs[0]["status"] = "done"
    job_queue._save(jobs)
    with pytest.raises(job_queue.QueueError, match="no longer in the queue"):
        job_queue.update_job(job["id"], {"priority": 3})
    # the one exception: cancelling is still possible
    job_queue.update_job(job["id"], {"status": "cancelled"})
    assert job_queue.list_jobs()[0]["status"] == "cancelled"


def test_a_model_mismatch_on_confirm_refuses_the_send(tmp_path):
    """Defense in depth: the model is checked at assignment, but a printer
    type can change between assignment and the confirm press (UI edit)."""
    import state
    state.printers["p1"] = FakePrinter("p1", printer_type="cc1")
    job = job_queue.add_job(_gcode(tmp_path, printer_model="centauri carbon 2"), "a.gcode", {})
    jobs = job_queue._load()
    jobs[0]["status"] = "assigned"
    jobs[0]["assigned_printer_id"] = "p1"
    job_queue._save(jobs)
    with pytest.raises(job_queue.QueueError, match="does not look compatible"):
        run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))
    assert job_queue.list_jobs()[0]["status"] == "assigned"


def test_a_missing_queue_file_refuses_the_send(tmp_path):
    import state
    state.printers["p1"] = FakePrinter("p1")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()
    (job_queue.QUEUE_DIR / f"{job['id']}.gcode").unlink()
    with pytest.raises(job_queue.QueueError, match="missing"):
        run(job_queue.confirm_plate_cleared("p1", permissions=PERMS))


async def test_upload_with_options_uploads_then_starts_separately(tmp_path):
    import state
    state.printers["p1"] = FakePrinter("p1")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()
    opts = {"leveling": True}
    await job_queue.confirm_plate_cleared("p1", opts, permissions=PERMS)
    p = state.printers["p1"]
    assert p.uploaded is not None and p.uploaded[2] is False     # uploaded without start_after
    assert p.started_opts == opts                                # started separately, options passed


async def test_upload_failing_leaves_the_job_assigned(tmp_path):
    import state
    p = FakePrinter("p1")
    p.upload_result = False
    state.printers["p1"] = p
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError, match=r"Could not upload the file to the printer\."):
        await job_queue.confirm_plate_cleared("p1", permissions=PERMS)     # was: "upload succeeded but starting failed" — a lie
    assert job_queue.list_jobs()[0]["status"] == "assigned"
    assert p.started is None


async def test_start_failing_after_a_good_upload_says_so(tmp_path):
    import state
    p = FakePrinter("p1")
    p.start_result = False
    state.printers["p1"] = p
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()
    with pytest.raises(job_queue.QueueError, match=r"Upload succeeded but starting the print failed\."):
        await job_queue.confirm_plate_cleared("p1", {"leveling": False}, permissions=PERMS)
    assert job_queue.list_jobs()[0]["status"] == "assigned"
    assert p.uploaded is not None and p.started is not None


async def test_the_assign_loop_survives_a_failing_cycle(capsys, monkeypatch):
    """The periodic loop must never die on one bad cycle: the failure is
    logged and the next cycle still runs."""
    calls = [0]
    real_sleep = asyncio.sleep

    async def sleep(t):
        calls[0] += 1
        if calls[0] >= 2:
            raise asyncio.CancelledError                # end the loop after two cycles
        await real_sleep(0)

    monkeypatch.setattr(job_queue.asyncio, "sleep", sleep)

    def fail_once(now=None):
        if calls[0] < 2:
            raise RuntimeError("queue store unreadable")

    monkeypatch.setattr(job_queue, "expire_unstarted", fail_once)
    with pytest.raises(asyncio.CancelledError):
        await job_queue.assign_loop()
    assert calls[0] == 2, "the loop kept cycling past the failure"
    assert "RuntimeError" in capsys.readouterr().out


def test_the_spool_material_resolves_through_the_spoolman_index(monkeypatch):
    import features
    import spoolman
    features.set_enabled("spoolman", True)
    monkeypatch.setattr(spoolman, "get_spool_index", lambda: {5: {"material": "PLA"}})
    assert job_queue._spool_material(FakePrinter("p1", tray_spool=5)) == "PLA"


def test_model_matching_benefit_of_the_doubt_and_mismatches():
    assert job_queue._model_matches(None, "cc1") is True            # nothing to compare
    assert job_queue._model_matches("super slicer output", "cc2") is True   # unknown model: can't tell
    assert job_queue._model_matches("centauri carbon", "cc1") is True
    assert job_queue._model_matches("centauri carbon", "cc2") is False  # the prefix trap: longest hint wins


def test_job_matching_filters_by_printer_id_and_type():
    p1 = FakePrinter("p1", printer_type="cc2")
    assert job_queue._matches({"printer_id": "p1", "printer_type": None, "gcode_printer_model": None}, p1)
    assert not job_queue._matches({"printer_id": "p2", "printer_type": None, "gcode_printer_model": None}, p1)
    assert not job_queue._matches({"printer_id": "p1", "printer_type": "cc1", "gcode_printer_model": None}, p1)


def test_assigned_job_for_returns_the_printer_one():
    import json
    job = {"id": "abc", "status": "assigned", "assigned_printer_id": "p1"}
    job_queue.QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
    job_queue.QUEUE_FILE.write_text(json.dumps([job]))
    assert job_queue.assigned_job_for("p1")["id"] == "abc"
    assert job_queue.assigned_job_for("p2") is None


# ── what the queue page shows: more slicer figures and the preview picture ──

_PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)


def _with_picture(tmp_path, name="pic.gcode", png=_PNG):
    import base64
    b64 = base64.b64encode(png).decode()
    lines = "\n".join(f"; {b64[i:i + 78]}" for i in range(0, len(b64), 78))
    path = tmp_path / name
    path.write_text("; HEADER_BLOCK_START\n; total layer number: 200\n; HEADER_BLOCK_END\n\n"
                    f"; THUMBNAIL_BLOCK_START\n; thumbnail begin 144x144 {len(b64)}\n{lines}\n"
                    "; thumbnail end\n; THUMBNAIL_BLOCK_END\nG28\n"
                    "; filament used [mm] = 9020.5\n; layer_height = 0.2\n; max_z_height: 40.00\n")
    return path


def test_a_queued_file_keeps_its_picture_and_figures(tmp_path):
    job = job_queue.add_job(_with_picture(tmp_path), "pic.gcode", {})
    assert job["thumbnail"] == "image/png"
    path, mime = job_queue.thumbnail(job["id"])
    assert mime == "image/png" and path.read_bytes() == _PNG
    info = job["print_info"]
    assert info["layers"] == 200 and info["layer_height"] == 0.2
    assert info["filament_m"] == 9.02 and info["height_mm"] == 40.0


def test_a_file_without_a_picture_has_none(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    assert job["thumbnail"] is None and job_queue.thumbnail(job["id"]) is None


def test_deleting_a_job_removes_its_picture(tmp_path):
    job = job_queue.add_job(_with_picture(tmp_path), "pic.gcode", {})
    job_queue.delete_job(job["id"])
    assert job_queue.thumbnail(job["id"]) is None
    assert not list(job_queue.QUEUE_DIR.glob(f"{job['id']}*"))


def test_jobs_from_before_get_figures_and_picture_once(tmp_path, monkeypatch):
    job = job_queue.add_job(_with_picture(tmp_path), "pic.gcode", {})
    for p in job_queue.QUEUE_DIR.glob("*.thumb.*"):
        p.unlink()
    jobs = job_queue._load()
    jobs[0]["print_info"] = {"print_time": None, "filament_g": None, "color_map": []}   # the old shape
    jobs[0].pop("thumbnail")
    job_queue._save(jobs)
    listed = job_queue.list_jobs()[0]
    assert listed["thumbnail"] == "image/png" and listed["print_info"]["layers"] == 200
    assert job_queue.thumbnail(job["id"]) is not None
    reads = []
    monkeypatch.setattr(job_queue, "meta_for_file", lambda *a: reads.append(a) or {})
    job_queue.list_jobs()
    assert reads == []                                                    # only once


def test_a_multicolour_file_keeps_grams_per_filament(tmp_path):
    path = tmp_path / "multi.gcode"
    path.write_bytes(b"; filament used [g] = 40.10, 22.30, 0.00\n; total filament used [g] = 62.40\n"
                     b"; filament_colour = #F2754E;#FFFFFF;#000000\n; filament_type = PLA;PLA;PETG\n")
    info = job_queue.add_job(path, "multi.gcode", {})["print_info"]
    assert info["filament_g"] == 62.4
    assert [(t["color"], t["name"], t["g"]) for t in info["color_map"]] == [
        ("#F2754E", "PLA", 40.1), ("#FFFFFF", "PLA", 22.3), ("#000000", "PETG", 0.0)]   # all kept for the start dialog


def test_one_filament_gets_no_grams_per_tool(tmp_path):
    path = tmp_path / "one.gcode"
    path.write_bytes(b"; filament used [g] = 12.3\n; filament_colour = #F2754E\n; filament_type = PETG\n")
    assert "g" not in job_queue.add_job(path, "one.gcode", {})["print_info"]["color_map"][0]


# ── filament check ───────────────────────────────────────────────────────────

def _job(material=None, g=46.0, tools=None, gcode_type="PETG"):
    return {"id": "j", "status": "queued", "material": material, "gcode_filament_type": gcode_type,
            "printer_id": None, "printer_type": None, "assigned_printer_id": None, "gcode_printer_model": None,
            "print_info": {"filament_g": g, "color_map": tools or []}}


def test_filament_problem_names_the_wrong_material():
    msg = job_queue.filament_problem(_job(), "CC1", [{"name": "Elegoo PLA", "material": "PLA", "remaining_g": 900}])
    assert msg == "CC1 has PLA loaded, the job needs PETG."


def test_filament_problem_treats_variants_as_the_same_material():
    spools = [{"name": "Elegoo RAPID PETG", "material": "PETG HF", "remaining_g": 500}]
    assert job_queue.filament_problem(_job(material="PETG"), "CC1", spools) is None


def test_filament_problem_says_when_the_spool_is_too_light():
    spools = [{"name": "Elegoo PETG", "material": "PETG", "remaining_g": 40}]
    assert job_queue.filament_problem(_job(g=46), "CC1", spools) == (
        "Too little filament: Elegoo PETG in CC1 has 40 g left, the job needs 46 g.")
    # within the margin is still too little; a second spool with enough is fine
    assert job_queue.filament_problem(_job(g=39), "CC1", spools) is not None
    spools.append({"name": "Elegoo PETG", "material": "PETG", "remaining_g": 300})
    assert job_queue.filament_problem(_job(g=46), "CC2", spools) is None


def test_filament_problem_cannot_tell_without_spools_or_weights():
    assert job_queue.filament_problem(_job(), "CC1", []) is None
    assert job_queue.filament_problem(_job(), "CC1", [{"material": "PETG", "remaining_g": None}]) is None


def test_filament_problem_checks_each_material_of_a_multicolour_print():
    tools = [{"name": "PLA", "g": 10}, {"name": "TPU", "g": 2}, {"name": "PETG", "g": 0}]
    spools = [{"material": "PLA", "remaining_g": 5}]
    assert job_queue.filament_problem(_job(tools=tools), "CC2", spools) == "CC2 has PLA loaded, the job needs TPU."
    spools.append({"material": "TPU", "remaining_g": 1})
    assert job_queue.filament_problem(_job(tools=tools), "CC2", spools) is None   # amounts: the start dialog's job


def test_filament_warnings_warn_only_when_no_possible_printer_has_it(tmp_path, monkeypatch):
    state.printers["a"] = FakePrinter("a", "cc1")
    state.printers["b"] = FakePrinter("b", "cc1")
    loaded = {"a": [{"material": "PLA", "remaining_g": 900}], "b": [{"material": "PETG", "remaining_g": 900}]}
    monkeypatch.setattr(job_queue, "loaded_spools", lambda p: loaded[p.id])
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"printer_type": "cc1", "material": "PETG"})
    assert job_queue.filament_warnings(job_queue.list_jobs()) == {}
    loaded["b"] = [{"material": "PLA", "remaining_g": 900}]
    assert job_queue.filament_warnings(job_queue.list_jobs()) == {job["id"]: "Printer a has PLA loaded, the job needs PETG."}
    job_queue.update_job(job["id"], {"status": "cancelled"})
    assert job_queue.filament_warnings(job_queue.list_jobs()) == {}       # finished jobs aren't checked


def test_loaded_spools_uses_the_slots_or_else_the_spools_location(monkeypatch):
    import spoolman
    index = {5: {"name": "Black PETG", "material": "PETG", "remaining_g": 508, "location": "Printer a", "archived": False},
             6: {"name": "Grey PETG", "material": "PETG", "remaining_g": 74, "location": None, "archived": False}}
    monkeypatch.setattr(spoolman, "get_spool_index", lambda: index)
    features.set_enabled("spoolman", True)
    monkeypatch.setattr(state, "tray_map", {"b": {"0": 6, "1": None}})
    assert [s["id"] for s in job_queue.loaded_spools(FakePrinter("a"))] == [5]
    assert [s["id"] for s in job_queue.loaded_spools(FakePrinter("b"))] == [6]


def test_print_labels_reads_the_jobs_copy_in_print_field_names():
    job = {"reference": "042", "project": "Lego", "note": None, "result": "ok"}
    assert job_queue.print_labels(job) == {"reference": "042", "project": "Lego",
                                           "verdict": "ok"}
    # A hand-edited queue.json cannot hand on a verdict outside ok/failed.
    assert job_queue.print_labels({"result": "complete"}) == {}


def test_the_list_says_which_free_printer_a_waiting_job_can_start_on(tmp_path):
    state.printers["p1"] = FakePrinter("p1", printer_type="cc1", state_="complete")
    state.printers["p2"] = FakePrinter("p2", printer_type="cc2")
    job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {"printer_id": "p1"})
    job_queue.add_job(_gcode(tmp_path, "b.gcode"), "b.gcode", {"printer_id": "p2"})
    c1 = job_queue.add_job(_gcode(tmp_path, "c.gcode", "centauri carbon"), "c.gcode", {})
    c2 = job_queue.add_job(_gcode(tmp_path, "d.gcode", "centauri carbon 2"), "d.gcode", {})
    job_queue.assign_ready_jobs()
    ready_on = {j["filename"]: j.get("ready_on") for j in job_queue.list_jobs()}
    assert ready_on["c.gcode"] == "p1"          # a cc1 file: not the free cc2
    assert ready_on["d.gcode"] == "p2"
    assert ready_on["a.gcode"] is None          # already the ready one
    assert job_queue.get_job(c1["id"]).get("ready_on") is None    # not stored
    assert c2["id"]


def test_confirm_route_returns_a_plugin_block_as_400(monkeypatch):
    import http_admin
    import http_handler
    h = http_handler.SPHandler.__new__(http_handler.SPHandler)
    h.path = "/api/queue/p1/confirm"
    h._can_see_printer = lambda pid: True
    h._read_body = lambda: b'{}'
    h.headers = {}
    got = []
    h._json = lambda body, code=200: got.append((code, body))

    async def confirm(*args, **kwargs):
        raise job_queue.QueueError("Plate not clear")
    monkeypatch.setattr(job_queue, "confirm_plate_cleared", confirm)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    monkeypatch.setattr(http_admin.http_common, "ws_loop", lambda: loop)
    h._handle_queue_confirm()
    loop.call_soon_threadsafe(loop.stop)
    assert got == [(400, {"error": "Plate not clear"})]


# ── queue job time windows (#327) ──────────────────────────────────────────

class WarmPrinter(FakePrinter):
    def __init__(self, id, warmup=300, overrun_pct=None, **kw):
        super().__init__(id, **kw)
        self.warmup = warmup
        self.overrun_pct = overrun_pct
        state.warmups[id] = {"any": warmup, "overrun_pct": overrun_pct}

    def to_dict(self):
        return {"state": self._state, "warmup": {"any": self.warmup,
                                                 "overrun_pct": self.overrun_pct,
                                                 "levelled": None, "plain": None,
                                                 "left_s": None, "finish_in_s": None}}


def _edit_job(job_id, **fields):
    with job_queue._lock:
        jobs = job_queue._load()
        job = next(j for j in jobs if j["id"] == job_id)
        job.update(fields)
        job_queue._save(jobs)


def test_a_job_has_optional_time_bounds_that_are_null_when_unset(tmp_path):
    plain = job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode", {})
    assert plain["not_before"] is None and plain["finish_by"] is None
    start, finish = 2_000_000_000.0, 2_000_003_600.0
    timed = job_queue.add_job(_gcode(tmp_path, "b.gcode", estimate="1h 0m 0s"), "b.gcode",
                              {"not_before": start, "finish_by": finish})
    assert timed["not_before"] == start and timed["finish_by"] == finish
    assert job_queue.list_jobs()[1]["not_before"] == start
    assert job_queue.update_job(timed["id"], {"not_before": "", "finish_by": None})["not_before"] is None
    for bad in ("soon", float("nan"), float("inf"), 1.0):
        with pytest.raises(job_queue.QueueError):
            job_queue.add_job(_gcode(tmp_path, "bad.gcode"), "bad.gcode", {"not_before": bad})


def test_an_older_job_without_the_time_fields_reads_them_as_null(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    with job_queue._lock:
        jobs = job_queue._load()
        jobs[0].pop("not_before")
        jobs[0].pop("finish_by")
        job_queue._save(jobs)
    listed = job_queue.list_jobs()[0]
    assert listed["not_before"] is None and listed["finish_by"] is None


def test_assign_ready_jobs_waits_for_not_before(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    state.printers["p1"] = FakePrinter("p1")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"not_before": now[0] + 100})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "queued"
    now[0] += 100
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "assigned"


def test_finish_by_holds_a_job_until_its_latest_start_with_the_printers_warmup(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    state.printers["p1"] = WarmPrinter("p1", warmup=300)
    finish = now[0] + 4000
    job = job_queue.add_job(_gcode(tmp_path, estimate="1h 0m 0s"), "a.gcode", {"finish_by": finish})
    # 1 h print + 5 min getting ready = 65 min; latest start is finish - 3900 s.
    assert job_queue.start_after(job_queue.get_job(job["id"]), state.printers["p1"]) == finish - 3900
    now[0] = finish - 3901
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "queued"
    now[0] = finish - 3900
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "assigned"


def test_start_after_takes_the_later_of_both_bounds_and_counts_each_copy(tmp_path):
    state.printers["p1"] = WarmPrinter("p1", warmup=60)
    base = {"print_info": {"print_time": 600}, "quantity": 2, "not_before": 1000.0}
    # two copies x (600 + 60) = 1320 s after a 5000 s finish-by -> 3680; not-before 1000 loses.
    p = state.printers["p1"]
    assert job_queue.start_after(dict(base, finish_by=5000.0), p) == 5000 - 1320
    assert job_queue.start_after(dict(base, finish_by=5000.0, not_before=4000.0), p) == 4000
    assert job_queue.start_after(dict(base, finish_by=None), p) == 1000.0
    assert job_queue.start_after(dict(base, finish_by=None, not_before=None), p) is None


def test_a_waiting_job_held_back_is_not_offered_as_ready_on_a_free_printer(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    state.printers["p1"] = FakePrinter("p1")
    assigned = job_queue.add_job(_gcode(tmp_path, "ready.gcode"), "ready.gcode", {})
    held = job_queue.add_job(_gcode(tmp_path, "held.gcode"), "held.gcode",
                             {"not_before": now[0] + 100})
    job_queue.assign_ready_jobs()             # ready gets p1; held waits
    assert job_queue.get_job(assigned["id"])["status"] == "assigned"
    jobs = job_queue.list_jobs()
    assert next(j for j in jobs if j["id"] == held["id"])["ready_on"] is None
    now[0] += 100
    jobs = job_queue.list_jobs()
    assert next(j for j in jobs if j["id"] == held["id"])["ready_on"] == "p1"


def test_update_job_can_set_and_clear_the_time_bounds_and_reassigns(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    state.printers["p1"] = FakePrinter("p1")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {"not_before": now[0] + 100})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "queued"
    updated = job_queue.update_job(job["id"], {"not_before": None})
    assert updated["not_before"] is None and updated["status"] == "assigned"
    moved = job_queue.update_job(job["id"], {"not_before": now[0] + 100})
    assert moved["status"] == "queued" and moved["assigned_printer_id"] is None




def test_finish_by_needs_an_estimate_and_a_feasible_deadline(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    with pytest.raises(job_queue.QueueError, match="no time estimate"):
        job_queue.add_job(_gcode(tmp_path, "a.gcode"), "a.gcode",
                          {"finish_by": now[0] + 7200})
    state.printers["p1"] = WarmPrinter("p1", warmup=300, overrun_pct=10)
    with pytest.raises(job_queue.QueueError, match="Too soon"):
        job_queue.add_job(_gcode(tmp_path, "b.gcode", estimate="1h 0m 0s"), "b.gcode",
                          {"finish_by": now[0] + 3960 + 300 + 30})
    assert job_queue.list_jobs() == []
    assert not list(job_queue.QUEUE_DIR.glob("*.gcode"))
    # 1 h plus 10 % = 66 min, plus 5 min getting ready: exactly now + 71 min makes it.
    job = job_queue.add_job(_gcode(tmp_path, "c.gcode", estimate="1h 0m 0s"), "c.gcode",
                            {"finish_by": now[0] + 3960 + 300 + 60})
    assert job["finish_by"] == now[0] + 3960 + 300 + 60
    with pytest.raises(job_queue.QueueError, match="no time estimate"):
        job_queue.add_existing_job("p1", "/local/a.gcode", {"finish_by": now[0] + 9000})


def test_clean_job_time_refuses_nonsense_and_update_refuses_while_printing_or_late(tmp_path, monkeypatch):
    now = [2_000_000_000.0]
    monkeypatch.setattr(job_queue.time, "time", lambda: now[0])
    for bad in ("soon", float("nan"), float("inf"), 1.0):
        with pytest.raises(job_queue.QueueError, match=r"not a sensible date|must be a time"):
            job_queue.clean_job_time(bad, "finish-by")
    state.printers["p1"] = WarmPrinter("p1", warmup=0)
    job = job_queue.add_job(_gcode(tmp_path, estimate="1h 0m 0s"), "a.gcode", {})
    with pytest.raises(job_queue.QueueError, match="Too soon"):
        job_queue.update_job(job["id"], {"finish_by": now[0] + 30})
    assert job_queue.get_job(job["id"])["finish_by"] is None
    job_queue.update_job(job["id"], {"finish_by": now[0] + 3600 + 60})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    with pytest.raises(job_queue.QueueError, match="only be changed while"):
        job_queue.update_job(job["id"], {"not_before": now[0] + 100})
    with pytest.raises(job_queue.QueueError, match="only be changed while"):
        job_queue.update_job(job["id"], {"finish_by": None})


def test_finish_by_counts_the_printers_usual_overrun():
    state.printers["p1"] = WarmPrinter("p1", warmup=300, overrun_pct=10)
    job = {"print_info": {"print_time": 3600}, "quantity": 2}
    # 1 h + 10 % = 3960 s, plus 300 s getting ready; two copies.
    assert job_queue.job_seconds(job, state.printers["p1"]) == 2 * (3960 + 300)
    assert job_queue.start_after(dict(job, finish_by=20_000.0), state.printers["p1"]) == 20_000 - 2 * 4260
    state.printers["p2"] = WarmPrinter("p2", warmup=300, overrun_pct=-8)
    assert job_queue.job_seconds(job, state.printers["p2"]) == 2 * (3600 + 300)


def test_print_again_drops_the_time_bounds(tmp_path, monkeypatch):
    now = time.time()
    job = job_queue.add_job(_gcode(tmp_path, estimate="1h 0m 0s"), "a.gcode",
                            {"not_before": now + 60, "finish_by": now + 7200})
    job_queue.update_job(job["id"], {"status": "cancelled"})
    again = job_queue.print_again(job["id"])
    assert again["not_before"] is None and again["finish_by"] is None


def test_the_queue_schedule_respects_time_bounds():
    printers = [{"id": "p1", "printer_type": "cc1", "state": "idle",
                 "warmup": {"any": 100}}]
    held = {"id": "a", "status": "queued", "printer_type": "cc1", "printer_id": None,
            "assigned_printer_id": None, "print_info": {"print_time": 100}, "quantity": 1,
            "not_before": 500.0, "finish_by": None}
    out = job_queue.schedule([held], printers, now=100.0)
    assert out["a"]["start"] == 500.0
    assert out["a"]["end"] == 700.0
    by = dict(held, not_before=None, finish_by=900.0)
    out = job_queue.schedule([by], printers, now=100.0)
    # 100 s print + 100 s warm-up: latest start 700, end 900.
    assert out["a"]["start"] == 700.0 and out["a"]["end"] == 900.0


def test_the_queue_schedule_counts_overrun_too():
    printers = [{"id": "p1", "printer_type": "cc1", "state": "idle",
                 "warmup": {"any": 100, "overrun_pct": 10}}]
    by = {"id": "a", "status": "queued", "printer_type": "cc1", "printer_id": None,
          "assigned_printer_id": None, "print_info": {"print_time": 100}, "quantity": 1,
          "finish_by": 1000.0, "not_before": None}
    out = job_queue.schedule([by], printers, now=100.0)
    # 100 s + 10 % = 110 s printing, plus 100 s warm-up = 210 s.
    assert out["a"]["start"] == 790.0 and out["a"]["end"] == 1000.0
