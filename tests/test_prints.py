"""The print registry seam: one record for the running print and the history."""

import sqlite3
import threading
import time

import pytest

import backup
import job_queue
import persistence
import printaccount
import prints
import state
import store
from printaccount import PrintAccounting
from printers.base import PrinterConnection


def _running_printer(printer_id="p1", job_id=None):
    p = PrinterConnection(printer_id, "192.0.2.5", "Workshop")
    p.connected = True
    p.status = {"PrintInfo": {"Status": 2, "Filename": "box.gcode",
                              "CurrentLayer": 5, "TotalLayer": 40, "TotalExtrusion": 123.0}}
    p._acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60, job_id=job_id)
    p._print_start_time = p._acct.started_at
    p._current_print_owner = "sam"
    state.printers[printer_id] = p
    return p


def test_current_returns_the_running_print_as_a_record():
    p = _running_printer(job_id="job-1")
    rec = prints.current("p1")
    assert rec["print_id"] == p._acct.print_id
    assert rec["job_id"] == "job-1"
    assert rec["printer_id"] == "p1" and rec["printer_name"] == "Workshop"
    assert rec["filename"] == "box.gcode" and rec["owner"] == "sam"
    assert rec["state"] == "printing" and rec["end_state"] is None
    assert rec["current_layer"] == 5 and rec["total_layers"] == 40
    assert rec["filament_mm"] == 123.0
    assert rec["ended_at"] is None


def test_a_direct_print_has_no_job_id():
    _running_printer(job_id=None)
    assert prints.current("p1")["job_id"] is None


def test_the_print_record_carries_the_key_via():
    p = _running_printer(job_id="job-1")
    p._current_print_via = "Home dashboard"
    assert prints.current("p1")["via"] == "Home dashboard"

    acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60,
                           owner="sam", via="Home dashboard")
    printaccount.save_active("p9", acct)
    assert prints.current("p9")["via"] == "Home dashboard"

    persistence.append_history({"id": "via-h1", "filename": "a.gcode", "via": "Home dashboard"})
    assert prints.get("via-h1")["via"] == "Home dashboard"


def test_a_running_record_carries_its_planned_labels():
    p = _running_printer(job_id="job-1")
    p._acct.labels = {"reference": "ORD-1", "project": "Lego", "note": "blue"}

    rec = prints.current("p1")

    assert (rec["reference"], rec["project"], rec["note"]) == ("ORD-1", "Lego", "blue")
    assert rec["verdict"] is None


def test_current_is_none_without_a_running_print():
    p = PrinterConnection("p1", "192.0.2.5", "Workshop")
    p.connected = True
    p.status = {"PrintInfo": {"Status": 0}}
    p._acct = PrintAccounting()          # a stale leftover, but no print is running
    state.printers["p1"] = p
    assert prints.current("p1") is None


def test_get_and_recent_read_the_history_newest_first():
    persistence.append_history({"id": "h1", "printer_id": "p1", "printer_name": "Workshop",
                                "filename": "a.gcode", "end_state": "complete",
                                "timestamp": "2026-12-09T10:00:00",
                                "started_at": "2026-12-09T09:00:00",
                                "filament_mm": 100.0, "filament_g": 3.0,
                                "pauses": [], "queue_job_id": "job-1"})
    persistence.append_history({"id": "h2", "printer_id": "p1", "filename": "b.gcode",
                                "end_state": "cancelled", "timestamp": "2026-12-09T11:00:00"})

    rec = prints.get("h1")
    assert rec["print_id"] == "h1" and rec["job_id"] == "job-1"
    assert rec["state"] == "finished" and rec["end_state"] == "complete"
    assert rec["filament_g"] == 3.0 and rec["started_at"] == "2026-12-09T09:00:00"
    assert rec["ended_at"] == "2026-12-09T10:00:00"

    assert [r["print_id"] for r in prints.recent(1)] == ["h2"]
    assert [r["print_id"] for r in prints.recent(5)] == ["h2", "h1"]


def test_query_returns_filtered_records():
    persistence.append_history({"id": "q1", "printer_id": "p1", "filename": "a.gcode",
                                "material": "PLA", "timestamp": "2026-12-09T10:00:00",
                                "end_state": "complete"})
    persistence.append_history({"id": "q2", "printer_id": "p2", "filename": "b.gcode",
                                "material": "PETG", "timestamp": "2026-12-09T11:00:00",
                                "end_state": "error"})

    records = prints.query(material="PLA")

    assert [r["print_id"] for r in records] == ["q1"]
    assert records[0]["ended_at"] == "2026-12-09T10:00:00"
    assert records[0]["state"] == "finished" and records[0]["end_state"] == "complete"
    assert [r["print_id"] for r in prints.query(result="error")] == ["q2"]


def test_an_old_history_entry_without_a_job_id_is_still_readable():
    persistence.append_history({"id": "old", "filename": "old.gcode"})
    rec = prints.get("old")
    assert rec["job_id"] is None and rec["end_state"] is None


def test_an_unreported_layer_is_null():
    p = _running_printer()
    p.status = {"PrintInfo": {"Status": 2, "Filename": "box.gcode"}}
    rec = prints.current("p1")
    assert rec["current_layer"] is None and rec["total_layers"] is None


def test_a_reported_zero_layer_stays_zero():
    p = _running_printer()
    p.status = {"PrintInfo": {"Status": 2, "Filename": "box.gcode",
                              "CurrentLayer": 0, "TotalLayer": 0}}
    rec = prints.current("p1")
    assert rec["current_layer"] == 0 and rec["total_layers"] == 0


def test_history_layer_fields_are_null_when_absent():
    persistence.append_history({"id": "h1", "filename": "a.gcode"})
    rec = prints.get("h1")
    assert rec["current_layer"] is None and rec["total_layers"] is None


def test_history_layer_fields_keep_a_reported_zero():
    persistence.append_history({"id": "h2", "filename": "a.gcode",
                                "current_layer": 0, "total_layers": 0})
    rec = prints.get("h2")
    assert rec["current_layer"] == 0 and rec["total_layers"] == 0


def test_current_falls_back_to_the_stored_running_print():
    p = PrinterConnection("p1", "192.0.2.5", "Workshop")
    p.connected = False
    p.status = {"PrintInfo": {"Status": 0}}          # nothing reported yet after a restart
    state.printers["p1"] = p
    acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60,
                           job_id="job-9", owner="sam")
    acct.observe(120.0)
    printaccount.save_active("p1", acct)

    rec = prints.current("p1")
    assert rec["print_id"] == acct.print_id and rec["job_id"] == "job-9"
    assert rec["printer_id"] == "p1" and rec["printer_name"] == "Workshop"
    assert rec["filename"] == "box.gcode" and rec["owner"] == "sam"
    assert rec["state"] is None and rec["end_state"] is None
    assert rec["current_layer"] is None and rec["total_layers"] is None
    assert rec["filament_mm"] == 120.0 and rec["filament_g"] > 0
    assert rec["started_at"] is not None and rec["ended_at"] is None


def test_current_without_the_printer_object_still_reads_the_store():
    acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60)
    printaccount.save_active("p9", acct)

    rec = prints.current("p9")
    assert rec["print_id"] == acct.print_id and rec["printer_id"] == "p9"
    assert rec["printer_name"] is None


def test_get_finds_the_stored_running_print():
    acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60)
    printaccount.save_active("p1", acct)

    rec = prints.get(acct.print_id)
    assert rec is not None and rec["print_id"] == acct.print_id and rec["state"] is None


def test_a_finished_print_is_not_returned_as_running():
    p = PrinterConnection("p1", "192.0.2.5", "Workshop")
    p.connected = True
    p.status = {"PrintInfo": {"Status": 0}}
    state.printers["p1"] = p
    acct = PrintAccounting(filename="box.gcode", started_at=time.time() - 60)
    printaccount.save_active("p1", acct)
    persistence.append_history({"id": acct.print_id, "printer_id": "p1",
                                "filename": "box.gcode", "end_state": "complete"})

    assert prints.current("p1") is None
    assert prints.get(acct.print_id)["state"] == "finished"


def test_a_subscriber_gets_the_ids_and_can_unsubscribe():
    seen = []
    unsubscribe = prints.subscribe(seen.append)
    prints.notify("p1", "h1")
    assert seen == [{"printer_id": "p1", "print_id": "h1"}]

    unsubscribe()
    prints.notify("p1", "h2")
    assert len(seen) == 1


def test_a_finished_record_carries_its_revision():
    persistence.append_history({"id": "h1", "filename": "a.gcode", "end_state": "complete"})
    assert prints.get("h1")["revision"] == 0
    persistence.update_history_entry("h1", {"reference": "7"})
    assert prints.get("h1")["revision"] == 1


# ── editing a print (one write path, #240 step 2) ───────────────────────────

def _job(tmp_path, **labels):
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    return job_queue.add_job(path, "a.gcode", labels)


def _finished(tmp_path, job_id, entry_id="e1", **extra):
    entry = {"id": entry_id, "printer_id": "p1", "filename": "a.gcode",
             "timestamp": "2026-12-09T10:00:00", "end_state": "complete",
             "queue_job_id": job_id, **extra}
    persistence.append_history(entry)
    job_queue.link_print(entry_id, job_id)
    return entry


def test_edit_a_finished_print_writes_the_record_and_the_jobs_mirror(tmp_path):
    job = _job(tmp_path, note="old", project="Old", reference="1")
    _finished(tmp_path, job["id"])

    record = prints.edit("e1", {"reference": " 042 ", "project": "Lego",
                                "note": "blue", "verdict": "ok"})

    entry = persistence.get_history_entry("e1")
    assert (entry["reference"], entry["project"], entry["note"], entry["verdict"]) == \
        ("042", "Lego", "blue", "ok")
    assert record["reference"] == "042" and record["verdict"] == "ok"
    assert [e["id"] for e in persistence.query_history(reference="042")] == ["e1"]
    mirror = job_queue.get_job(job["id"])
    assert (mirror["reference"], mirror["project"], mirror["note"], mirror["result"]) == \
        ("042", "Lego", "blue", "ok")


def test_edit_a_running_print_reaches_the_record_and_the_job(tmp_path):
    job = _job(tmp_path, reference="1", note="old")
    p = _running_printer(job_id=job["id"])
    print_id = prints.current("p1")["print_id"]

    prints.edit(print_id, {"reference": "2", "note": ""})

    mirror = job_queue.get_job(job["id"])
    assert mirror["reference"] == "2" and mirror["note"] is None
    assert p._acct.labels == {"reference": "2"}       # cleared labels leave the record


def test_a_running_edit_reaches_the_printers_record_before_it_returns(tmp_path):
    job = _job(tmp_path, reference="1")
    p = _running_printer(job_id=job["id"])
    print_id = prints.current("p1")["print_id"]

    prints.edit(print_id, {"reference": "2"})

    assert p._acct.labels == {"reference": "2"}


def test_two_concurrent_edits_of_a_finished_print_leave_the_row_and_job_in_step(
        tmp_path, monkeypatch):
    job = _job(tmp_path, reference="0")
    _finished(tmp_path, job["id"])
    real = persistence.update_history_entry
    first_wrote = threading.Event()
    release = threading.Event()
    second_wrote = threading.Event()

    def slow(entry_id, fields):
        result = real(entry_id, fields)
        if fields.get("reference") == "A":
            first_wrote.set()
            assert release.wait(5)
        elif fields.get("reference") == "B":
            second_wrote.set()
        return result

    monkeypatch.setattr(persistence, "update_history_entry", slow)
    errors: list[BaseException] = []

    def run(fields):
        try:
            prints.edit("e1", fields)
        except BaseException as e:      # surface a thread failure in the test
            errors.append(e)

    first = threading.Thread(target=run, args=({"reference": "A"},))
    first.start()
    assert first_wrote.wait(5)
    second = threading.Thread(target=run, args=({"reference": "B"},))
    second.start()
    # With one actor for the print's fields B waits until A has mirrored too;
    # without it B writes the row and its mirror while A is in between.
    wrote_early = second_wrote.wait(0.2)
    release.set()
    first.join(5)
    second.join(5)

    assert not wrote_early
    assert not errors and not first.is_alive() and not second.is_alive()
    assert persistence.get_history_entry("e1")["reference"] == \
        job_queue.get_job(job["id"])["reference"]


def test_edit_refuses_an_unknown_field_and_a_verdict_before_the_end(tmp_path):
    job = _job(tmp_path, note="old")
    p = _running_printer(job_id=job["id"])
    print_id = prints.current("p1")["print_id"]

    with pytest.raises(prints.PrintEditError):
        prints.edit(print_id, {"filename": "hacked"})
    with pytest.raises(prints.PrintEditError):
        prints.edit(print_id, {"verdict": "ok"})

    with pytest.raises(prints.PrintEditError) as info:
        prints.edit("no-such-print", {"note": "x"})
    assert info.value.not_found


def test_edit_refuses_a_bad_value(tmp_path):
    job = _job(tmp_path)
    _finished(tmp_path, job["id"])

    with pytest.raises(prints.PrintEditError):
        prints.edit("e1", {"reference": "x" * 41})
    with pytest.raises(prints.PrintEditError):
        prints.edit("e1", {"verdict": "maybe"})
    assert (persistence.get_history_entry("e1").get("reference") or "") == ""


# ── the one-time label repair (#240 step 3) ─────────────────────────────────

def test_repair_fills_the_labels_a_finished_print_lacks_from_its_job(tmp_path):
    job = _job(tmp_path, reference="042", project="Lego", note="blue")
    job_queue.mirror_labels(job["id"], {"verdict": "ok"})
    _finished(tmp_path, job["id"])

    assert prints.repair_labels() == 1

    entry = persistence.get_history_entry("e1")
    assert (entry["reference"], entry["project"], entry["note"], entry["verdict"]) == \
        ("042", "Lego", "blue", "ok")
    assert entry["revision"] == 1
    assert [e["id"] for e in persistence.query_history(reference="042")] == ["e1"]


def test_repair_leaves_a_labelled_print_alone_but_puts_its_jobs_copy_in_step(tmp_path):
    job = _job(tmp_path, reference="042", note="job note")
    _finished(tmp_path, job["id"], reference="042", note="print note", verdict="failed")

    assert prints.repair_labels() == 0

    entry = persistence.get_history_entry("e1")
    assert entry["revision"] == 0                    # the print itself is not rewritten
    assert entry["note"] == "print note" and entry["verdict"] == "failed"
    mirror = job_queue.get_job(job["id"])
    assert mirror["note"] == "print note" and mirror["result"] == "failed"


def test_repair_leaves_a_print_whose_job_is_gone_alone(tmp_path):
    _finished(tmp_path, "no-such-job")

    assert prints.repair_labels() == 0
    assert persistence.get_history_entry("e1")["revision"] == 0


def test_repair_leaves_a_row_from_before_prints_carried_a_job_id_alone(tmp_path):
    # 2.4 and older wrote no queue id on the print, so there is nothing to repair from.
    persistence.append_history({"id": "old", "printer_id": "p1", "filename": "a.gcode",
                                "timestamp": "2026-12-09T10:00:00", "end_state": "complete"})

    assert prints.repair_labels() == 0
    assert persistence.get_history_entry("old")["revision"] == 0


def test_repair_keeps_what_the_print_says_and_refreshes_the_jobs_copy(tmp_path):
    job = _job(tmp_path, reference="042", note="job note")
    _finished(tmp_path, job["id"], note="print note")

    assert prints.repair_labels() == 1

    entry = persistence.get_history_entry("e1")
    assert entry["note"] == "print note" and entry["reference"] == "042"
    mirror = job_queue.get_job(job["id"])
    assert mirror["note"] == "print note" and mirror["reference"] == "042"


def test_repair_runs_once_so_a_later_row_is_left_alone(tmp_path):
    job = _job(tmp_path, reference="042")
    _finished(tmp_path, job["id"])
    assert prints.repair_labels() == 1

    _finished(tmp_path, job["id"], entry_id="e2")
    assert prints.repair_labels() == 0
    assert persistence.get_history_entry("e2")["revision"] == 0


def test_repair_backs_up_the_store_before_the_first_write(tmp_path):
    job = _job(tmp_path, reference="042")
    _finished(tmp_path, job["id"])

    assert prints.repair_labels() == 1

    copies = list(backup.BACKUP_DIR.glob("pre-repair-*.db"))
    assert len(copies) == 1
    with sqlite3.connect(copies[0]) as conn:
        (data,) = conn.execute("SELECT data FROM prints WHERE id = 'e1'").fetchone()
    assert "042" not in data                 # the copy predates the repair


def test_repair_does_not_run_when_the_backup_fails(tmp_path, monkeypatch):
    job = _job(tmp_path, reference="042")
    _finished(tmp_path, job["id"])
    real_backup = store.backup_to

    def broken(*args, **kwargs):
        raise OSError("no space left")
    monkeypatch.setattr(store, "backup_to", broken)

    assert prints.repair_labels() == 0
    assert persistence.get_history_entry("e1")["revision"] == 0

    monkeypatch.setattr(store, "backup_to", real_backup)
    assert prints.repair_labels() == 1
    assert persistence.get_history_entry("e1")["reference"] == "042"


def test_a_failed_write_leaves_the_pass_to_run_again(tmp_path, monkeypatch):
    first = _job(tmp_path, reference="1")
    second = _job(tmp_path, reference="2")
    _finished(tmp_path, first["id"])
    _finished(tmp_path, second["id"], entry_id="e2")
    real_write = persistence.update_history_entry

    def flaky(entry_id, fields):
        if entry_id == "e2":
            raise OSError("database is locked")
        return real_write(entry_id, fields)
    monkeypatch.setattr(persistence, "update_history_entry", flaky)

    assert prints.repair_labels() == 1
    assert persistence.get_history_entry("e2")["revision"] == 0

    monkeypatch.setattr(persistence, "update_history_entry", real_write)
    assert prints.repair_labels() == 1
    assert persistence.get_history_entry("e2")["reference"] == "2"
    assert len(list(backup.BACKUP_DIR.glob("pre-repair-*.db"))) == 1   # only the newest


def test_a_failed_mirror_write_is_finished_on_the_next_start(tmp_path, monkeypatch):
    job = _job(tmp_path, reference="042")
    _finished(tmp_path, job["id"])
    real_mirror = job_queue.mirror_labels
    calls = []

    def flaky(job_id, fields):
        calls.append(job_id)
        if len(calls) == 1:
            raise OSError("queue.json is unwritable")
        return real_mirror(job_id, fields)
    monkeypatch.setattr(job_queue, "mirror_labels", flaky)

    assert prints.repair_labels() == 0               # the print was written, the copy failed
    assert persistence.get_history_entry("e1")["reference"] == "042"
    assert persistence.labels_repaired() is False

    assert prints.repair_labels() == 0               # only the job's copy was out of step
    assert persistence.labels_repaired() is True
    assert job_queue.get_job(job["id"])["reference"] == "042"
    assert persistence.get_history_entry("e1")["revision"] == 1
