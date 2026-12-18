"""scripts/mock/cc2.py -- the made-up CC2 answers the real CC2Connection.

The driver talks MQTT to the printer's own broker; here that is the mock's
broker on a free port on 127.0.0.1, and the driver is printers/cc2.py as is.
"""

import asyncio
import socket

import aiomqtt
import pytest

import state
from printers import cc2 as cc2_mod
from printers.cc2 import CC2Connection
from scripts.mock.cc1 import MockFile
from scripts.mock.cc2 import MockCC2
from scripts.mock.mqtt import matches

FILES = [
    MockFile("dragon_0.2mm_PLA_6h12m.gcode", size=14_100_000, layers=412, filament_mm=49_000),
    MockFile("bike-hook_x6.gcode", size=3_200_000, layers=120, filament_mm=9_000),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _until(check, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("pattern,topic,expected", [
    ("elegoo/#", "elegoo/SN1/api_status", True),
    ("elegoo/+/+/register_response", "elegoo/SN1/cli1/register_response", True),
    ("elegoo/+/api_status", "elegoo/SN1/cli1/api_response", False),
    ("elegoo/SN1/api_status", "elegoo/SN1/api_status", True),
])
def test_topic_filters(pattern, topic, expected):
    assert matches(pattern, topic) is expected


async def _rig(monkeypatch, access_code=None, password=""):
    sent = []

    async def browsers(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", browsers)
    port = _free_port()

    class _Client(aiomqtt.Client):          # the driver's port 1883, moved to the free one
        def __init__(self, *a, **k):
            super().__init__(*a, **{**k, "port": port})

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Client)
    mock = MockCC2(files=list(FILES), access_code=access_code, print_seconds=0.6, tick=0.05,
                   push_interval=0.05)
    server = await mock.serve("127.0.0.1", port)
    p = CC2Connection("mock-cc2", "127.0.0.1", "Mock CC2", access_code=password)
    return mock, server, p, sent


async def _teardown(mock, server):
    mock.stop()
    server.close()
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in others:
        t.cancel()
    await asyncio.gather(*others, return_exceptions=True)


@pytest.fixture
async def rig(monkeypatch):
    mock, server, p, sent = await _rig(monkeypatch)
    task = asyncio.create_task(p.connect())
    await _until(lambda: p._mqtt_registered and p.attrs.get("FirmwareVersion"))
    yield mock, p, sent
    task.cancel()
    await _teardown(mock, server)


async def test_the_driver_finds_the_serial_registers_and_reads_the_printer(rig):
    mock, p, _ = rig
    await _until(lambda: p.status.get("canvas_info"))
    d = p.to_dict()
    assert d["connected"] and d["state"] == "idle"
    assert p.attrs["MainboardID"] == "MOCKCC2000001" and p.attrs["FirmwareVersion"] == "02.01.01.13"
    trays = p.status["canvas_info"]["canvas_list"][0]["tray_list"]
    assert [t["filament_type"] for t in trays] == ["PLA", "PETG", "PLA", ""]


async def test_the_file_list_and_a_file_s_details_reach_the_browsers(rig):
    mock, p, sent = rig
    await p.request_file_list()
    await _until(lambda: any(m.get("type") == "file_list" for m in sent))
    files = next(m for m in sent if m.get("type") == "file_list")["files"]
    assert [f["name"] for f in files] == ["dragon_0.2mm_PLA_6h12m.gcode", "bike-hook_x6.gcode"]
    await p.fetch_file_info("dragon_0.2mm_PLA_6h12m.gcode")
    info = next(m for m in sent if m.get("type") == "file_info")
    assert info["layers"] == 412 and info["thumbnail_b64"] and len(info["color_map"]) == 2


async def test_a_started_print_heats_prints_and_completes(rig):
    mock, p, _ = rig
    seen = set()
    assert await p.start_print_file("bike-hook_x6.gcode", {"slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 0}]})

    def note():
        seen.add(p.to_dict()["state"])
        return "complete" in seen
    await _until(note)
    assert {"preparing", "printing", "complete"} <= seen


async def test_pause_resume_and_stop(rig):
    mock, p, _ = rig
    mock.print_seconds = 3
    await p.start_print_file("dragon_0.2mm_PLA_6h12m.gcode",
                             {"slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 0}]})
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc2_mod.CMD_PAUSE, {})
    await _until(lambda: p.to_dict()["state"] == "paused")
    await p.send_cmd(cc2_mod.CMD_RESUME, {})
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc2_mod.CMD_STOP, {})
    await _until(lambda: p.to_dict()["state"] == "cancelled")


async def test_the_light_and_deleting_a_file(rig):
    mock, p, _ = rig
    assert await p.set_light(True)
    await _until(lambda: mock.state["led"]["status"] == 1)
    await p.delete_files(["bike-hook_x6.gcode"])
    await _until(lambda: [f.name for f in mock.files] == ["dragon_0.2mm_PLA_6h12m.gcode"])


async def test_a_wrong_access_code_is_refused_as_a_real_cc2_does(monkeypatch):
    """CONNACK 5 (not authorised), as the printer's own broker answers a wrong code."""
    mock, server, p, _ = await _rig(monkeypatch, access_code="right", password="wrong")
    try:
        with pytest.raises(aiomqtt.MqttCodeError) as caught:
            async with aiomqtt.Client("127.0.0.1", username="elegoo", password="wrong"):
                pass
        assert str(caught.value.rc) == "Not authorized"
    finally:
        await _teardown(mock, server)
