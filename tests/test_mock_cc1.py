"""scripts/mock/cc1.py -- the made-up CC1 answers the real CC1Connection.

The mock is only useful if Spooler's own driver can't tell it from a printer,
so these drive printers/cc1.py against it over a real WebSocket on 127.0.0.1.
"""

import asyncio
import socket

import pytest

import state
from printers import cc1 as cc1_mod
from printers.cc1 import CC1Connection
from printers.protocol import CMD_DELETE_FILES
from scripts.mock.cc1 import MockCC1, MockFile

FILES = [
    MockFile("dragon_0.2mm_PLA_6h12m.gcode", size=14_100_000, layers=412, filament_mm=49_000),
    MockFile("bike-hook_x6.gcode", size=3_200_000, layers=120, filament_mm=9_000),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _until(check, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


@pytest.fixture
async def rig(monkeypatch):
    """A mock CC1 on a free local port and the real driver connected to it."""
    sent = []

    async def browsers(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", browsers)
    port = _free_port()
    monkeypatch.setattr(cc1_mod, "PRINTER_PORT", port)
    mock = MockCC1(files=list(FILES), print_seconds=0.6, tick=0.05)
    server = await mock.serve("127.0.0.1", port)
    p = CC1Connection("mock-cc1", "127.0.0.1", "Mock CC1")
    task = asyncio.create_task(p.connect())
    await _until(lambda: p.connected and p.attrs.get("FirmwareVersion"))
    yield mock, p, sent
    server.close()
    await server.wait_closed()
    # The driver's own timers (offline delay, bridge) go with the test.
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in others:
        t.cancel()
    await asyncio.gather(*others, return_exceptions=True)


async def test_the_driver_connects_and_reads_an_idle_printer(rig):
    mock, p, _ = rig
    await _until(lambda: p.status.get("PrintInfo") is not None)
    d = p.to_dict()
    assert d["connected"] and d["state"] == "idle"
    assert p.attrs["MainboardID"] == "mock-cc1"


async def test_the_canvas_trays_come_through(rig):
    mock, p, _ = rig
    await p.send_cmd(cc1_mod.CMD_CANVAS, {})
    await _until(lambda: p.status.get("canvas_info"))
    trays = p.status["canvas_info"]["canvas_list"][0]["tray_list"]
    assert [t["filament_type"] for t in trays] == ["PLA", "PETG", "PLA", ""]


async def test_the_file_list_reaches_the_browsers(rig):
    mock, p, sent = rig
    await p.send_cmd(cc1_mod.CMD_LIST_FILES, {"Url": "/local"})
    await _until(lambda: any(m.get("type") == "file_list" for m in sent))
    files = next(m for m in sent if m.get("type") == "file_list")["files"]
    assert [f["name"] for f in files] == ["dragon_0.2mm_PLA_6h12m.gcode", "bike-hook_x6.gcode"]
    assert files[0]["layers"] == 412 and files[0]["print_time"] == 6 * 3600 + 12 * 60


async def test_a_started_print_runs_to_complete(rig):
    mock, p, _ = rig
    assert await p.start_print_file("bike-hook_x6.gcode") is True
    await _until(lambda: p.to_dict()["state"] == "printing")
    await _until(lambda: p.to_dict()["state"] == "complete")
    assert p.to_dict()["progress"] == 100


async def test_pause_resume_and_stop(rig):
    mock, p, _ = rig
    mock.print_seconds = 30
    await p.start_print_file("dragon_0.2mm_PLA_6h12m.gcode")
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc1_mod.CMD_PAUSE, {})
    await _until(lambda: p.to_dict()["state"] == "paused")
    await p.send_cmd(cc1_mod.CMD_RESUME, {})
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc1_mod.CMD_STOP, {})
    await _until(lambda: p.to_dict()["state"] == "cancelled")


async def test_a_file_the_printer_does_not_have_is_refused(rig, monkeypatch):
    mock, p, sent = rig
    monkeypatch.setattr(cc1_mod, "START_RETRIES", 0)
    assert await p.start_print_file("not-there.gcode") is False
    assert any("wasn't found" in m.get("message", "") for m in sent)


async def test_the_light_and_deleting_a_file(rig):
    mock, p, _ = rig
    assert await p.set_light(True)
    await _until(lambda: mock.status["LightStatus"]["SecondLight"] is True)
    await p.send_cmd(CMD_DELETE_FILES, {"FileList": ["/local/bike-hook_x6.gcode"]})
    await _until(lambda: [f.name for f in mock.files] == ["dragon_0.2mm_PLA_6h12m.gcode"])
