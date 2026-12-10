"""T13: one picture per finished print -- storage, trimming, orphan cleanup, capture."""

import asyncio
import uuid

import pytest

import features
import persistence
import printers.base as base
from printers.base import PrinterConnection

JPEG = b"\xff\xd8" + b"x" * 100 + b"\xff\xd9"


def _id():
    return uuid.uuid4().hex


def test_snapshot_path_accepts_only_plain_history_ids(tmp_path):
    good = _id()
    assert persistence.snapshot_path(good) == tmp_path / "snapshots" / f"{good}.jpg"
    for bad in ("../x", "a/b", "..", "", "ABC", good + "0", good[:-1], None, 5):
        assert persistence.snapshot_path(bad) is None


def test_save_and_delete_round_trip(tmp_path):
    i = _id()
    assert persistence.save_snapshot(i, JPEG)
    assert persistence.snapshot_path(i).read_bytes() == JPEG
    persistence.delete_snapshots([i, "not-an-id", None])
    assert not persistence.snapshot_path(i).exists()
    assert not persistence.save_snapshot("../evil", JPEG) and not persistence.save_snapshot(i, b"")


def test_trimming_history_deletes_the_pictures_that_fall_off(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    ids = [_id() for _ in range(3)]
    for i in ids[:2]:
        persistence.save_snapshot(i, JPEG)
        persistence.append_history({"id": i, "snapshot": True})
    persistence.append_history({"id": ids[2]})          # pushes ids[0] out
    assert not persistence.snapshot_path(ids[0]).exists()
    assert persistence.snapshot_path(ids[1]).exists()


def test_orphans_removed_at_startup_but_kept_pictures_stay(tmp_path):
    keep, gone = _id(), _id()
    persistence.append_history({"id": keep, "snapshot": True})
    persistence.save_snapshot(keep, JPEG)
    persistence.save_snapshot(gone, JPEG)
    (tmp_path / "snapshots" / ".leftover.tmp").write_bytes(b"x")
    assert persistence.cleanup_orphan_snapshots() == 2
    assert persistence.snapshot_path(keep).exists() and not persistence.snapshot_path(gone).exists()
    assert persistence.cleanup_orphan_snapshots() == 0


def test_cleanup_without_folder_is_a_noop():
    assert persistence.cleanup_orphan_snapshots() == 0


def test_update_history_entry():
    i = _id()
    persistence.append_history({"id": i, "filename": "a.gcode"})
    assert persistence.update_history_entry(i, {"snapshot": True})
    assert persistence.load_history()[0]["snapshot"] is True
    assert not persistence.update_history_entry(_id(), {"snapshot": True})


def test_atomic_write_accepts_bytes(tmp_path):
    persistence._atomic_write(tmp_path / "b.bin", b"\x00\xff")
    assert (tmp_path / "b.bin").read_bytes() == b"\x00\xff"


def test_feature_registered_and_endpoint_gated():
    assert features.FEATURES["print_snapshot"].requires == ("camera",)
    import http_handler
    assert http_handler.SPHandler._handle_snapshot._feature_gate == "print_snapshot"


# ── capture ──────────────────────────────────────────────────────────────────

@pytest.fixture
def printer(monkeypatch):
    p = PrinterConnection("pid1", "10.0.0.5", "Bench")
    p.connected = True
    p.camera_url = "http://cam/"
    sent = []

    async def fake_broadcast(msg):
        sent.append(msg)
    monkeypatch.setattr(base.state, "broadcast_to_browsers", fake_broadcast)
    monkeypatch.setattr(base, "PRINT_PICTURE_DELAY_S", 0)
    p.broadcasts = sent
    return p


@pytest.mark.asyncio
async def test_picture_saved_and_history_flagged(printer, monkeypatch):
    monkeypatch.setattr(base, "grab_jpeg", lambda url: JPEG)
    i = _id()
    persistence.append_history({"id": i})
    await printer._save_print_picture(i)
    assert persistence.snapshot_path(i).read_bytes() == JPEG
    assert persistence.load_history()[0]["snapshot"] is True
    assert {"type": "history_snapshot", "id": i, "printer_id": "pid1"} in printer.broadcasts


@pytest.mark.asyncio
async def test_light_turned_on_for_a_dark_picture_then_back_off(printer, monkeypatch):
    monkeypatch.setattr(base, "grab_jpeg", lambda url: JPEG)
    printer.capabilities = frozenset({"light"})
    printer.auto_light = False          # must work even when the user never asked for light management
    printer.status = {"LightStatus": {"SecondLight": False}}
    calls = []
    async def set_light(on):
        calls.append(on)
        printer.status = {"LightStatus": {"SecondLight": on}}
        return True
    printer.set_light = set_light
    i = _id()
    persistence.append_history({"id": i})
    await printer._save_print_picture(i)
    assert calls == [True, False]
    assert persistence.snapshot_path(i).read_bytes() == JPEG


@pytest.mark.asyncio
async def test_light_already_on_is_left_alone(printer, monkeypatch):
    monkeypatch.setattr(base, "grab_jpeg", lambda url: JPEG)
    printer.capabilities = frozenset({"light"})
    printer.status = {"LightStatus": {"SecondLight": True}}
    calls = []
    async def set_light(on):
        calls.append(on)
        return True
    printer.set_light = set_light
    i = _id()
    persistence.append_history({"id": i})
    await printer._save_print_picture(i)
    assert calls == []      # already on: nothing to turn on, nothing of ours to turn back off


@pytest.mark.asyncio
async def test_no_camera_or_failed_grab_leaves_no_trace(printer, monkeypatch):
    i = _id()
    persistence.append_history({"id": i})
    printer.camera_url = None
    await printer._save_print_picture(i)
    printer.camera_url = "http://cam/"
    monkeypatch.setattr(base, "grab_jpeg", lambda url: None)
    await printer._save_print_picture(i)
    assert not persistence.snapshot_path(i).exists()
    assert "snapshot" not in persistence.load_history()[0] and printer.broadcasts == []


@pytest.mark.asyncio
async def test_offline_printer_takes_no_picture(printer, monkeypatch):
    called = []
    monkeypatch.setattr(base, "grab_jpeg", lambda url: called.append(url) or JPEG)
    printer.connected = False
    await printer._save_print_picture(_id())
    assert called == []


@pytest.mark.asyncio
async def test_feature_off_takes_no_picture(printer, monkeypatch):
    called = []
    monkeypatch.setattr(base, "grab_jpeg", lambda url: called.append(url) or JPEG)
    features.set_enabled("print_snapshot", False)
    await printer._save_print_picture(_id())
    assert called == []
    features.set_enabled("print_snapshot", True)
    features.set_enabled("camera", False)      # print_snapshot requires camera
    await printer._save_print_picture(_id())
    assert called == []


@pytest.mark.asyncio
async def test_entry_trimmed_before_picture_arrives_leaves_no_orphan(printer, monkeypatch):
    monkeypatch.setattr(base, "grab_jpeg", lambda url: JPEG)
    i = _id()                                  # never added to history
    await printer._save_print_picture(i)
    assert not persistence.snapshot_path(i).exists()


@pytest.mark.asyncio
async def test_one_grab_is_shared_between_picture_and_notification(printer, monkeypatch):
    calls = []
    monkeypatch.setattr(base, "grab_jpeg", lambda url: calls.append(1) or JPEG)
    a = await printer._camera_picture()
    b = await printer._camera_picture()
    assert a == b == JPEG and len(calls) == 1


@pytest.mark.asyncio
async def test_camera_picture_force_skips_the_cache(printer, monkeypatch):
    frames = [JPEG, b"a different frame"]
    monkeypatch.setattr(base, "grab_jpeg", lambda url: frames.pop(0))
    a = await printer._camera_picture()
    b = await printer._camera_picture(force=True)
    assert a == JPEG and b == b"a different frame"


@pytest.mark.asyncio
async def test_save_print_picture_waits_then_grabs_a_fresh_frame_ignoring_the_cache(printer, monkeypatch):
    monkeypatch.setattr(base, "PRINT_PICTURE_DELAY_S", 0.01)
    slept = []
    real_sleep = asyncio.sleep
    async def fake_sleep(s):
        slept.append(s)
        await real_sleep(0)
    monkeypatch.setattr(base.asyncio, "sleep", fake_sleep)

    frames = [b"too early, shows the toolhead", b"after the delay, shows the model"]
    monkeypatch.setattr(base, "grab_jpeg", lambda url: frames.pop(0))
    i = _id()
    persistence.append_history({"id": i})

    await printer._camera_picture()      # simulates the notification's early grab, now cached
    await printer._save_print_picture(i)

    assert slept == [0.01]
    assert persistence.snapshot_path(i).read_bytes() == b"after the delay, shows the model"


@pytest.mark.asyncio
async def test_a_broken_light_does_not_cost_the_picture(printer, monkeypatch, capsys):
    """The light is a courtesy: if it refuses to switch, the picture is still
    taken (and the failure logged), and the light-off in the finally is
    equally non-fatal."""
    monkeypatch.setattr(base, "grab_jpeg", lambda url: JPEG)
    turns = []

    async def broken_light(on):
        turns.append(on)
        raise RuntimeError("light bus wedged")

    p = printer
    p.capabilities = frozenset({"light"})
    p.auto_light = True
    p.status = {"LightStatus": {"SecondLight": False}}       # light reported off → turn on
    p.set_light = broken_light
    i = _id()
    persistence.append_history({"id": i})

    await p._save_print_picture(i)

    assert turns == [True, False]                            # both attempts were made
    assert persistence.snapshot_path(i).read_bytes() == JPEG # picture saved anyway
    out = capsys.readouterr().out
    assert "Could not turn the light on" in out
    assert "Could not turn the light back off" in out


@pytest.mark.asyncio
async def test_an_empty_grab_leaves_the_history_entry_without_a_snapshot(printer, monkeypatch):
    monkeypatch.setattr(base, "grab_jpeg", lambda url: None)
    i = _id()
    persistence.append_history({"id": i})

    await printer._save_print_picture(i)

    assert persistence.snapshot_path(i) is None or not persistence.snapshot_path(i).exists()


@pytest.mark.asyncio
async def test_a_camera_failure_is_contained_and_logged(printer, monkeypatch, capsys):
    """The end-of-print choreography must never take the print cycle down:
    a grab that explodes is logged, nothing else breaks."""
    async def broken_picture(force=False, max_age_s=None):
        raise RuntimeError("camera http 500")

    printer._camera_picture = broken_picture
    i = _id()
    persistence.append_history({"id": i})

    await printer._save_print_picture(i)

    assert "Print picture skipped" in capsys.readouterr().out
