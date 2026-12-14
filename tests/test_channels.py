"""channels.py — the event-bus wiring.

Each channel attachment is tested through publish → observed side effect,
never by calling the channel's internals — the core publishes, channels
subscribe.
"""

import asyncio
import json

import pytest

import channels
import dataset
import features
import persistence
import prints
import state


@pytest.fixture(autouse=True)
def wired():
    state.reset_subscriptions()
    channels.wire()
    yield
    state.reset_subscriptions()


async def _wait_for(cond, timeout=2.0):
    async def _poll():
        while not cond():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_poll(), timeout)


class DatasetPrinter:
    """Minimal stand-in registered in state.printers. The dataset channel
    needs a camera picture and a to_dict() carrying the decoded PrintInfo —
    the canonical shape it now reads from the event envelope."""

    id = "p1"
    name = "My Printer/1"
    printer_type = "cc2"

    def __init__(self):
        self.jpeg = b"jpeg"
        self.info = {"Status": 2, "Filename": "benchy.gcode", "Progress": 42,
                     "CurrentLayer": 7, "TotalLayer": 100}

    async def _camera_picture(self, max_age_s=20.0, force=False):
        return self.jpeg

    def to_dict(self):
        return {"id": "p1", "name": self.name, "status": {"PrintInfo": self.info}}


# ── dataset ──────────────────────────────────────────────────────────────────

async def test_print_started_triggers_the_before_print_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(dataset, "dataset_dir", lambda: tmp_path)
    monkeypatch.setattr(dataset, "_jobs", {})
    features.set_enabled("dataset_collection", True)
    features.set_enabled("camera", True)
    p = DatasetPrinter()
    monkeypatch.setattr(state, "printers", {"p1": p})

    state.publish("print_started", printer_id="p1", printer=p.to_dict(),
                  data={"filename": "benchy.gcode"})
    await _wait_for(lambda: dataset._jobs.get("p1") is not None)

    (folder,) = [d for d in tmp_path.glob("*/*") if d.is_dir()]
    lines = [json.loads(x) for x in (folder / "pictures.jsonl").read_text().splitlines()]
    assert [x["label"] for x in lines] == ["before"]
    assert json.loads((folder / "job.json").read_text())["file"] == "benchy.gcode"


# ── job_queue ────────────────────────────────────────────────────────────────

class QueuePrinter:
    """The shape job_queue needs from a printer (tests/test_job_queue.py
    keeps the full fake; only what print_started/ended touch lives here)."""

    def __init__(self, printer_id="p1"):
        self.id = printer_id
        self.name = f"Printer {printer_id}"
        self.printer_type = "cc2"
        self.connected = True
        self._state = "idle"

    def to_dict(self):
        return {"state": self._state}

    def print_context(self):
        return {"print_id": None, "job_id": None, "started_at": None, "owner": None,
                "current_layer": None, "total_layers": None, "pauses": []}

    def _tray_spool(self):
        return None

    def set_pending_print(self, owner=None, job_id=None, labels=None):
        self.pending = (owner, job_id, labels)

    def clear_pending_print(self):
        self.pending = None

    def set_print_labels(self, job_id, labels):
        self.label_edits = (job_id, labels)

    async def upload_file(self, local_path, remote_name, start_after=False):
        return True

    async def start_print_file(self, filename, print_opts=None):
        return True


def _queued_printing_job(tmp_path, printer_id="p1"):
    """A job confirmed onto a printer and printing — the sequence
    test_job_queue.py's helper uses."""
    from job_queue import add_job, assign_ready_jobs, confirm_plate_cleared
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    state.printers[printer_id] = QueuePrinter(printer_id)
    add_job(path, "a.gcode", {"quantity": 1})
    assign_ready_jobs()
    return confirm_plate_cleared(printer_id)      # awaited by the caller


async def test_a_print_event_notifies_the_print_registry():
    import prints
    seen = []
    unsubscribe = prints.subscribe(seen.append)
    state.publish("print_started", printer_id="p1",
                  data={"filename": "a.gcode", "print_id": "h1"})
    await _wait_for(lambda: seen)
    assert seen == [{"printer_id": "p1", "print_id": "h1"}]
    unsubscribe()


async def test_print_started_marks_the_queued_job_as_printing(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    state.publish("print_started", printer_id="p1", data={"filename": "a.gcode"})
    await _wait_for(lambda: job_queue.list_jobs()[0].get("print_seen"))
    assert job_queue.list_jobs()[0]["status"] == "printing"


async def test_print_started_gives_the_job_its_print_id(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    state.publish("print_started", printer_id="p1",
                  data={"filename": "a.gcode", "print_id": "print-9"})
    await _wait_for(lambda: job_queue.list_jobs()[0].get("print_id"))

    assert job_queue.list_jobs()[0]["print_id"] == "print-9"


@pytest.mark.parametrize("end_state,status", [("complete", "done"), ("error", "error"), ("cancelled", "stopped")])
async def test_print_ended_closes_the_queued_job_with_its_end_state(tmp_path, end_state, status):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    state.publish("print_started", printer_id="p1", data={"filename": "a.gcode"})
    await state.publish_now("print_ended", printer_id="p1",
                            data={"end_state": end_state, "error": "Nozzle clog" if end_state == "error" else None})
    job = job_queue.list_jobs()[0]
    assert job["status"] == status and job["finished_at"]
    assert job["error"] == ("Nozzle clog" if status == "error" else None)


async def test_a_finished_print_is_linked_to_the_job_that_started_it(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    job_id = job_queue.list_jobs()[0]["id"]
    state.publish("print_started", printer_id="p1", data={"filename": "a.gcode", "job_id": job_id})
    await state.publish_now("print_ended", printer_id="p1",
                            data={"end_state": "complete", "error": None})

    persistence.append_history({"id": "h1", "filename": "a.gcode", "queue_job_id": job_id})
    await state.publish_now("print_record_changed", printer_id="p1",
                            data={"print_id": "h1", "job_id": job_id})

    assert job_queue.list_jobs()[0]["history_id"] == "h1"

    # a later change goes through the print's one write path (#240 step 2)
    prints.edit("h1", {"reference": "ORD-1043"})
    assert persistence.load_history()[0]["reference"] == "ORD-1043"
    assert job_queue.get_job(job_id)["reference"] == "ORD-1043"      # the card's mirror
    prints.edit("h1", {"verdict": "failed"})                         # the person's own verdict too
    assert persistence.load_history()[0]["verdict"] == "failed"


async def test_a_finished_record_event_without_a_job_links_nothing(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)

    persistence.append_history({"id": "h1", "filename": "a.gcode"})
    await state.publish_now("print_record_changed", printer_id="p1", data={"print_id": "h1"})

    assert "history_id" not in job_queue.list_jobs()[0]


async def test_a_print_without_a_history_row_does_not_leave_a_dangling_id(tmp_path):
    """A queue print stopped before anything was written has no entry and no
    finished-record event, so the job must not point at an id no page can open."""
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    job_id = job_queue.list_jobs()[0]["id"]
    state.publish("print_started", printer_id="p1", data={"filename": "", "job_id": job_id})
    await state.publish_now("print_ended", printer_id="p1",
                            data={"end_state": "cancelled", "error": None})

    assert "history_id" not in job_queue.list_jobs()[0]
    assert persistence.load_history() == []


async def test_linking_the_same_print_twice_keeps_the_job_as_it_is(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    job_id = job_queue.list_jobs()[0]["id"]
    persistence.append_history({"id": "h1", "filename": "a.gcode", "queue_job_id": job_id})

    await state.publish_now("print_record_changed", printer_id="p1",
                            data={"print_id": "h1", "job_id": job_id})
    once = job_queue.list_jobs()[0]
    await state.publish_now("print_record_changed", printer_id="p1",
                            data={"print_id": "h1", "job_id": job_id})

    assert job_queue.list_jobs()[0] == once


async def test_the_entry_base_builds_is_labeled_and_announced(tmp_path, monkeypatch):
    """The entry base.py writes itself carries the job's labels from the start,
    and the finished record is announced only after the append (so a re-read
    finds it)."""
    import job_queue
    from printers.base import PrinterConnection
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    features.set_enabled("spoolman", False)
    await _queued_printing_job(tmp_path)
    job_id = job_queue.list_jobs()[0]["id"]
    job_queue.update_job(job_id, {"reference": "ORD-1042"})
    job = job_queue.get_job(job_id)

    monkeypatch.setattr("printers.base.get_spool_density", lambda printer_id: 1.24)
    sent = []

    async def fake_broadcast(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", fake_broadcast)
    seen = []
    off = prints.subscribe(lambda payload: seen.append(
        (payload["print_id"], [e["id"] for e in persistence.load_history()])))

    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p._pending_job_id = job_id
    p._pending_labels = job_queue.planned_labels(job)
    p.status = {"PrintInfo": {"Status": 2, "Filename": "a.gcode"}}
    await p._check_print_transition()
    p.status = {"PrintInfo": {"Status": 9, "Filename": "a.gcode",
                              "TotalExtrusion": 1000, "PrintTime": 60}}
    await p._check_print_transition()
    # The announcement is a fire-and-forget event; let its handler run before
    # checking what the re-read saw.
    await _wait_for(lambda: seen and seen[-1][0] in seen[-1][1])
    off()

    entry = persistence.load_history()[0]
    assert entry["queue_job_id"] == job_id
    assert entry["reference"] == "ORD-1042"
    assert job_queue.list_jobs()[0]["history_id"] == entry["id"]
    assert seen[-1][0] == entry["id"] and entry["id"] in seen[-1][1]
    # The browser gets the stored record, already carrying the labels.
    broadcast = next(m for m in sent if m["type"] == "history_entry")
    assert broadcast["entry"]["reference"] == "ORD-1042"


async def test_a_runout_notifies_the_print_registry():
    seen = []
    off = prints.subscribe(seen.append)
    state.publish("filament_runout", printer_id="p1", data={"print_id": "h1", "reason": {}})
    await _wait_for(lambda: seen)
    assert seen[-1] == {"printer_id": "p1", "print_id": "h1"}
    off()


async def test_a_print_not_from_the_queue_is_not_linked(tmp_path):
    import job_queue
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    await _queued_printing_job(tmp_path)
    persistence.append_history({"id": "h2", "filename": "manual.gcode"})
    await state.publish_now("print_record_changed", printer_id="p9",
                            data={"print_id": "h2", "job_id": None})
    assert persistence.load_history() == [
        {"id": "h2", "filename": "manual.gcode", "revision": 0}]
    assert "history_id" not in job_queue.list_jobs()[0]


async def test_a_label_edit_reaches_the_print_on_the_printers_loop(monkeypatch):
    """The queue publishes the edit; the printer applies it on its own loop,
    which is the only writer of the running record."""
    import printaccount
    from printaccount import PrintAccounting
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p._acct = PrintAccounting(filename="a.gcode", job_id="q1")
    monkeypatch.setattr(state, "printers", {"p1": p})

    state.publish("print_labels_changed", printer_id="p1",
                  data={"job_id": "q1", "labels": {"reference": "ORD-9"}})
    await _wait_for(lambda: p._acct.labels == {"reference": "ORD-9"})

    assert printaccount.load_active("p1").labels == {"reference": "ORD-9"}


# ── auto-light ───────────────────────────────────────────────────────────────
# Only the light-ON side migrates: light-off is sequenced with the
# end-of-print picture inside the machine (it must stay on for the shot),
# so it stays inline in the printer's state machine.

async def test_print_started_turns_the_auto_light_on(monkeypatch):
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "192.0.2.5", "Light")
    p.auto_light, p.connected = True, True
    p.capabilities = frozenset({"light"})
    light_calls = []

    async def set_light(on):
        light_calls.append(on)
    p.set_light = set_light                     # observe without a real printer
    monkeypatch.setattr(state, "printers", {"p1": p})

    state.publish("print_started", printer_id="p1")
    await _wait_for(lambda: light_calls == [True])


async def test_print_started_leaves_the_light_alone_when_auto_light_is_off(monkeypatch):
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "192.0.2.5", "Light")
    p.auto_light, p.connected = False, True
    p.capabilities = frozenset({"light"})
    light_calls = []

    async def set_light(on):
        light_calls.append(on)
    p.set_light = set_light
    monkeypatch.setattr(state, "printers", {"p1": p})

    state.publish("print_started", printer_id="p1")
    await asyncio.sleep(0.05)
    assert light_calls == []


async def test_a_config_change_from_a_sync_context_with_no_remembered_loop_still_schedules(monkeypatch):
    """No running loop and no remembered loop (a plain thread before server
    startup): the schedule() fallback chain must not drop the poke — it runs
    the lifecycle sync to completion inline on a throwaway loop."""
    import asyncio
    import config
    import mqtt_bridge
    import state

    ran = []

    async def stub():
        ran.append(True)

    monkeypatch.setattr(mqtt_bridge, "sync_lifecycle", stub)
    monkeypatch.setattr(state, "_main_loop", None)

    def change():
        config.set("mqtt.home_assistant", True)    # any mqtt.* change pokes

    await asyncio.to_thread(change)
    assert ran == [True]


async def test_a_config_change_from_a_foreign_thread_schedules_on_the_remembered_loop(monkeypatch):
    """The production poke path: an HTTP handler thread saves a config field;
    schedule() must hand the lifecycle sync to the remembered main loop —
    never drop it. This is the path a UI save takes while a print runs."""
    import asyncio
    import config
    import mqtt_bridge
    import state

    ran = []

    async def stub():
        ran.append(True)

    monkeypatch.setattr(mqtt_bridge, "sync_lifecycle", stub)
    state.remember_loop()                      # what server startup does

    def change():
        config.set("mqtt.home_assistant", False)

    await asyncio.to_thread(change)
    await asyncio.sleep(0.02)                  # the handoff is fire-and-forget
    assert ran == [True]
