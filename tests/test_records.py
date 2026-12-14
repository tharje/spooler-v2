"""Structured records: the bounded ring, redaction, and the bus-fed events."""

import asyncio
import io

import diagnostics
import http_handler
import records
import state


async def _wait_for(cond, timeout=2.0):
    async def _poll():
        while not cond():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_poll(), timeout)


def test_the_ring_keeps_only_the_newest_records():
    diagnostics.clear_records()
    for i in range(diagnostics.RECORD_LIMIT + 5):
        diagnostics.record("test", f"code{i}", f"message {i}")

    kept = diagnostics.recent_records()

    assert len(kept) == diagnostics.RECORD_LIMIT
    assert kept[0]["code"] == "code5"
    assert kept[-1]["code"] == f"code{diagnostics.RECORD_LIMIT + 4}"


def test_a_recorded_message_is_redacted_before_it_is_kept():
    diagnostics.clear_records()
    diagnostics.record("http", "500", "connect to 10.0.0.5 with token abcdefghijklmnopqrstuvwxyz0123")

    message = diagnostics.recent_records()[-1]["message"]

    assert "10.0.0.5" not in message and "<ip>" in message
    assert "abcdefghijklmnopqrstuvwxyz0123" not in message and "<token>" in message


def test_a_record_never_carries_a_known_printer_secret(monkeypatch):
    from printers.cc2 import CC2Connection

    p = CC2Connection("p1", "192.0.2.10", "My Secret Printer",
                      mainboard_id="F013B3B8WZZ9K11", access_code="hunter2code")
    monkeypatch.setattr(state, "printers", {"p1": p})
    diagnostics.clear_records()

    diagnostics.record("driver", "disconnected",
                       "Disconnected: hunter2code at 192.0.2.10 My Secret Printer F013B3B8WZZ9K11")

    message = diagnostics.recent_records()[-1]["message"]
    for secret in ("hunter2code", "192.0.2.10", "My Secret Printer", "F013B3B8WZZ9K11"):
        assert secret not in message


def test_the_report_lists_the_records():
    diagnostics.clear_records()
    diagnostics.record("print", "started", "Print started: benchy.gcode", "p1")

    report = diagnostics.build_report()

    assert "Recent records" in report
    assert "p1" in report and "benchy.gcode" in report and "print/started" in report


def test_a_single_printer_report_lists_its_records_and_the_global_ones():
    diagnostics.clear_records()
    diagnostics.record("print", "started", "Print started: benchy.gcode", "p1")
    diagnostics.record("print", "started", "Print started: cube.gcode", "p2")
    diagnostics.record("http", "500", "POST /api/setup")

    report = diagnostics.build_report("p1")

    assert "benchy.gcode" in report and "/api/setup" in report
    assert "cube.gcode" not in report


async def test_the_print_lifecycle_reaches_the_records():
    records.reset()
    state.publish("print_started", printer_id="p1",
                  data={"filename": "benchy.gcode", "print_id": "h1"})
    state.publish("print_paused", printer_id="p1",
                  data={"reason": {"category": "filament_runout"}})
    state.publish("print_complete", printer_id="p1", data={"filename": "benchy.gcode"})
    state.publish("print_cancelled", printer_id="p1",
                  data={"filename": "benchy.gcode", "initiated_by": "spooler"})
    state.publish("print_error", printer_id="p1",
                  data={"reason": {"category": "thermal", "code": "205",
                                   "message": "Chamber temperature sensor disconnected."}})
    state.publish("filament_runout", printer_id="p1",
                  data={"reason": {"category": "filament_runout"}})

    await _wait_for(lambda: len(diagnostics.recent_records()) == 6)
    got = diagnostics.recent_records()

    assert [(r["subsystem"], r["code"], r["printer_id"]) for r in got] == [
        ("print", "started", "p1"),
        ("print", "paused", "p1"),
        ("print", "complete", "p1"),
        ("print", "cancelled", "p1"),
        ("print", "error", "p1"),
        ("print", "runout", "p1"),
    ]
    assert "h1" in got[0]["message"] and "benchy.gcode" not in got[0]["message"]
    assert "filament_runout" in got[1]["message"]
    assert "initiated_by=spooler" in got[3]["message"]
    assert "thermal" in got[4]["message"] and "205" in got[4]["message"]
    assert "Chamber temperature sensor disconnected." in got[4]["message"]


async def test_a_record_does_not_carry_the_print_filename():
    records.reset()
    state.publish("print_started", printer_id="p1",
                  data={"filename": "private-project.gcode", "print_id": "a" * 32})

    await _wait_for(lambda: len(diagnostics.recent_records()) == 1)
    message = diagnostics.recent_records()[0]["message"]

    assert "private-project.gcode" not in message
    assert "print aaaaaaaa" in message


def _handler():
    """A real SPHandler with the socket writes stubbed out."""
    h = object.__new__(http_handler.SPHandler)
    h.command = "POST"
    h.path = "/api/setup?token=abcdefghijklmnopqrstuvwxyz0123"
    h.wfile = io.BytesIO()
    h.code = None
    h.send_response = lambda code: setattr(h, "code", code)
    h.send_header = lambda *args: None
    h.end_headers = lambda: None
    return h


def test_a_5xx_response_is_recorded_but_a_4xx_is_not():
    records.reset()
    h = _handler()

    h._json({"error": "boom"}, 500)
    h._json({"error": "not found"}, 404)

    got = diagnostics.recent_records()
    assert len(got) == 1
    assert (got[0]["subsystem"], got[0]["code"]) == ("http", "500")
    assert "POST /api/setup" in got[0]["message"]
    assert "abcdefghijklmnopqrstuvwxyz0123" not in got[0]["message"]


def test_repeated_5xx_responses_collapse_and_keep_the_earlier_records():
    records.reset()
    diagnostics.record("print", "started", "Print started", "p1")
    h = _handler()

    for _ in range(300):
        h._json({"error": "boom"}, 502)

    got = diagnostics.recent_records()
    assert [(r["subsystem"], r["code"]) for r in got] == [("print", "started"), ("http", "502")]
    assert got[1]["count"] == 300
    assert "x300" in diagnostics.build_report()


async def test_driver_connection_transitions_reach_the_records():
    records.reset()
    from_printer = {"connected": True, "ip": "10.0.0.5"}
    state.publish("status_update", printer_id="p1", printer=from_printer)
    await _wait_for(lambda: len(diagnostics.recent_records()) == 1)
    state.publish("status_update", printer_id="p1", printer=from_printer)   # same state: no record
    await asyncio.sleep(0.02)

    state.publish("status_update", printer_id="p1",
                  printer={"connected": False, "ip": "10.0.0.5", "offline_reason": "timeout"})
    await _wait_for(lambda: len(diagnostics.recent_records()) == 2)
    state.publish("status_update", printer_id="p1",                          # retry: no record
                  printer={"connected": False, "ip": "10.0.0.5", "offline_reason": "timeout"})
    await asyncio.sleep(0.02)

    state.publish("status_update", printer_id="p1", printer=from_printer)
    await _wait_for(lambda: len(diagnostics.recent_records()) == 3)
    got = diagnostics.recent_records()

    assert [r["code"] for r in got] == ["connected", "disconnected", "reconnected"]
    assert "timeout" in got[1]["message"]
    assert all("10.0.0.5" not in r["message"] for r in got)
