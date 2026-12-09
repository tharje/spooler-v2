"""Per-printer option: light on when a print starts, off when it ends."""

import asyncio

import pytest

import persistence
import printers.base as base
import state
from printers.base import PrinterConnection
from printers.cc1 import CC1Connection
from printers.cc2 import CC2Connection


@pytest.fixture
def printer(monkeypatch):
    p = PrinterConnection("pid1", "10.0.0.5", "Bench")
    p.connected = True
    p.capabilities = frozenset({"light"})
    p.auto_light = True
    calls = []

    async def set_light(on):
        calls.append(on)
        return True
    p.set_light = set_light
    p.calls = calls
    # the light-ON side arrives via the bus, which looks printers up here
    monkeypatch.setattr(state, "printers", {"pid1": p})
    return p


@pytest.mark.asyncio
async def test_switches_on_then_off(printer):
    await printer._auto_light(True)
    await printer._auto_light(False)
    assert printer.calls == [True, False]


@pytest.mark.asyncio
async def test_option_off_or_unsupported_or_offline_does_nothing(printer):
    printer.auto_light = False
    await printer._auto_light(True)
    printer.auto_light = True
    printer.capabilities = frozenset()          # the printer cannot switch the light
    await printer._auto_light(True)
    printer.capabilities = frozenset({"light"})
    printer.connected = False
    await printer._auto_light(True)
    assert printer.calls == []


@pytest.mark.asyncio
async def test_no_command_when_light_is_already_in_the_wanted_state(printer):
    printer.status = {"LightStatus": {"SecondLight": 1}}
    await printer._auto_light(True)
    assert printer.calls == []
    await printer._auto_light(False)
    assert printer.calls == [False]


@pytest.mark.asyncio
async def test_a_failing_light_never_raises(printer):
    async def boom(on):
        raise RuntimeError("x")
    printer.set_light = boom
    await printer._auto_light(True)


@pytest.mark.asyncio
async def test_end_picture_is_taken_before_the_light_goes_off(printer, monkeypatch):
    order = []

    async def picture(entry_id):
        order.append("picture")
    printer._save_print_picture = picture
    printer.set_light = lambda on: _record(order, on)
    await printer._finish_print_extras("a" * 32)
    assert order == ["picture", False]


async def _record(order, on):
    order.append(on)
    return True


@pytest.mark.asyncio
async def test_light_goes_off_even_when_the_picture_step_fails(printer):
    async def picture(entry_id):
        raise RuntimeError("camera")
    printer._save_print_picture = picture
    with pytest.raises(RuntimeError):
        await printer._finish_print_extras("a" * 32)
    assert printer.calls == [False]


@pytest.mark.asyncio
async def test_print_start_and_end_drive_the_light(printer, monkeypatch):
    monkeypatch.setattr(base, "get_spool_density", lambda pid: 1.24)

    async def noop(msg):
        pass
    monkeypatch.setattr(base.state, "broadcast_to_browsers", noop)
    printer._save_print_picture = lambda eid: asyncio.sleep(0)

    printer.status = {"PrintInfo": {"Status": 0}}
    await printer._check_print_transition()
    printer.status = {"PrintInfo": {"Status": 13, "Filename": "a.gcode"}}
    await printer._check_print_transition()
    await asyncio.sleep(0.05)
    assert printer.calls == [True]
    printer.status = {"PrintInfo": {"Status": 9, "Filename": "a.gcode", "TotalExtrusion": 100}}
    await printer._check_print_transition()
    await asyncio.sleep(0.05)
    assert printer.calls == [True, False]


def test_only_the_centauri_carbons_support_it():
    assert "light" in CC1Connection.capabilities and "light" in CC2Connection.capabilities
    assert "light" not in PrinterConnection.capabilities
    from printers.moonraker import MoonrakerConnection
    from printers.prusa import PrusaConnection
    assert "light" not in MoonrakerConnection.capabilities and "light" not in PrusaConnection.capabilities


def test_exposed_and_persisted():
    p = CC1Connection("pid1", "10.0.0.5", "Bench")
    assert p.to_dict()["supports_light"] is True and p.to_dict()["auto_light"] is False
    p.auto_light = True
    assert p.to_dict()["auto_light"] is True
    persistence.save_printers({"pid1": p})
    assert persistence.load_printers()[0]["auto_light"] is True
    from printers.prusa import PrusaConnection
    q = PrusaConnection("pid2", "10.0.0.6", "Prusa")
    q.auto_light = True          # can't be honoured, so it isn't reported as on
    assert q.to_dict()["auto_light"] is False


@pytest.mark.asyncio
async def test_cc1_and_cc2_light_commands(monkeypatch):
    sent = []
    p1 = CC1Connection("a", "10.0.0.5", "A")
    async def send1(cmd, data): sent.append(("cc1", cmd, data)); return True
    p1.send_cmd = send1
    await p1.set_light(True)
    p2 = CC2Connection("b", "10.0.0.6", "B")
    async def send2(cmd, data=None): sent.append(("cc2", cmd, data)); return True
    p2.send_cmd = send2
    await p2.set_light(False)
    assert sent[0][2]["LightStatus"]["SecondLight"] is True
    assert sent[1][2] == {"LightStatus": {"SecondLight": False}}


# ── a picture someone asked for (Telegram /status, /picture) ─────────────────

def _with_camera(printer, light_on, jpeg=b"JPEG"):
    printer.camera_url = "http://cam"
    printer._light_state = lambda: light_on
    grabs = []

    async def picture(max_age_s=20.0, force=False):
        grabs.append((printer.calls[:], force))
        return jpeg
    printer._camera_picture = picture
    return grabs


@pytest.mark.asyncio
async def test_asked_picture_switches_a_dark_light_on_and_off_again(printer):
    grabs = _with_camera(printer, light_on=False)
    assert await printer.picture_with_light(settle_s=0) == b"JPEG"
    assert grabs == [([True], True)]          # taken with the light on, never a cached dark one
    assert printer.calls == [True, False]


@pytest.mark.asyncio
async def test_asked_picture_leaves_a_light_that_is_on_alone(printer):
    grabs = _with_camera(printer, light_on=True)
    await printer.picture_with_light(settle_s=0)
    assert printer.calls == [] and grabs == [([], False)]


@pytest.mark.asyncio
async def test_asked_picture_turns_the_light_off_even_when_the_grab_fails(printer):
    _with_camera(printer, light_on=False)

    async def boom(max_age_s=20.0, force=False):
        raise RuntimeError("camera gone")
    printer._camera_picture = boom
    with pytest.raises(RuntimeError):
        await printer.picture_with_light(settle_s=0)
    assert printer.calls == [True, False]


@pytest.mark.asyncio
async def test_asked_picture_without_light_or_camera(printer):
    grabs = _with_camera(printer, light_on=None)       # light state unknown: leave it
    printer.capabilities = frozenset()
    await printer.picture_with_light(settle_s=0)
    assert printer.calls == [] and len(grabs) == 1
    printer.camera_url = ""
    assert await printer.picture_with_light(settle_s=0) is None
