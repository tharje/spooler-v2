"""I2: last_seen means "the printer itself said something", and the browser
compares it against the server's clock, not its own."""

import asyncio
import json
import time

import pytest

import persistence
import state
import ws_handler
from printers.base import PrinterConnection
from printers.cc1 import CC1Connection
from printers.cc2 import CC2Connection


@pytest.fixture(autouse=True)
def quiet_browsers(monkeypatch):
    async def nobody(msg):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)


def test_to_dict_carries_the_servers_clock():
    p = PrinterConnection("a", "10.0.0.1", "A")
    before = time.time()
    d = p.to_dict()
    assert before <= d["server_time"] <= time.time()


@pytest.mark.asyncio
async def test_broadcasting_state_does_not_count_as_hearing_from_the_printer():
    p = PrinterConnection("a", "10.0.0.1", "A")
    p.connected = True
    await p._broadcast_state()
    assert p.last_seen is None
    p._mark_seen()
    assert p.last_seen is not None


@pytest.mark.asyncio
async def test_renaming_or_readdressing_a_printer_leaves_last_seen_alone(monkeypatch):
    p = PrinterConnection("a", "10.0.0.1", "A")
    p.connected = True
    p.last_seen = 1000.0
    monkeypatch.setattr(state, "printers", {"a": p})
    monkeypatch.setattr(p, "start", lambda: asyncio.sleep(0))      # no real reconnect
    sent = []

    class WS:
        async def send(self, data):
            sent.append(data)
    await ws_handler.handle_browser_message(
        WS(), json.dumps({"action": "update_printer", "printer_id": "a", "name": "Renamed", "ip": "10.0.0.2"}))
    assert p.name == "Renamed" and p.ip == "10.0.0.2"
    assert p.last_seen == 1000.0


@pytest.mark.asyncio
async def test_cc1_message_marks_seen():
    p = CC1Connection("a", "10.0.0.1", "A")
    await p._handle_message(json.dumps({"Status": {"PrintInfo": {"Status": 0}}}))
    assert p.last_seen is not None


class _Msg:
    def __init__(self, topic, data=None):
        self.topic = topic
        self.payload = json.dumps(data or {}).encode()


@pytest.mark.asyncio
async def test_cc2_counts_printer_topics_but_not_our_own_echoes():
    p = CC2Connection("a", "10.0.0.1", "A")
    p._mqtt_serial = "SN1"
    await p._handle_mqtt_message(_Msg("elegoo/SN1/c1/api_request", {"method": 1002}))
    await p._handle_mqtt_message(_Msg("elegoo/SN1/api_register", {"client_id": "c1"}))
    assert p.last_seen is None
    await p._handle_mqtt_message(_Msg("elegoo/SN1/api_status", {"result": {"machine_status": {"status": 1}}}))
    assert p.last_seen is not None


@pytest.mark.asyncio
async def test_moonraker_and_prusa_mark_seen_on_a_successful_poll(monkeypatch):
    from printers.moonraker import MoonrakerConnection
    from printers.prusa import PrusaConnection
    import printers.moonraker as mr
    import printers.prusa as pr

    async def stop(*a):
        raise asyncio.CancelledError

    for cls, mod in ((MoonrakerConnection, mr), (PrusaConnection, pr)):
        p = cls("a", "10.0.0.1", "A")

        async def req(*a, **k):
            return {"result": {"status": {}}}
        p._req = req
        monkeypatch.setattr(mod.asyncio, "sleep", stop)
        monkeypatch.setattr(p, "_apply_status", lambda *a, **k: None)
        async def noop(*a, **k):
            pass
        monkeypatch.setattr(p, "_check_print_transition", noop)
        with pytest.raises(asyncio.CancelledError):
            await p.connect()
        assert p.last_seen is not None, cls.__name__


# ── history migration ───────────────────────────────────────────────────────

def test_migration_reads_and_writes_under_one_lock(monkeypatch):
    persistence.HISTORY_FILE.write_text(json.dumps([{"filename": "a"}, {"id": "x" * 32}]))
    held = []
    real = persistence.load_history

    def spying_load():
        held.append(persistence._HISTORY_LOCK.locked())
        return real()
    monkeypatch.setattr(persistence, "load_history", spying_load)
    persistence.migrate_history_ids()
    assert held == [True]
    h = real()
    assert len(h[0]["id"]) == 32 and h[1]["id"] == "x" * 32


def test_migration_is_a_noop_when_every_entry_has_an_id():
    persistence.append_history({"id": "a" * 32})
    before = persistence.HISTORY_FILE.read_text()
    persistence.migrate_history_ids()
    assert persistence.HISTORY_FILE.read_text() == before
