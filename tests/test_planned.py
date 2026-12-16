"""#313: a print planned to start at a set time, or so it finishes by one."""

import pytest

import planned
import state


NOW = 1_800_000_000.0


def _plan(**kw):
    base = dict(printer_id="p1", filename="a.gcode", job_id=None, print_opts={"leveling": True},
                start_at=NOW + 3600, finish_at=NOW + 7200, by="emma")
    return planned.Plan(**{**base, **kw})


# ── when the time comes (pure) ──────────────────────────────────────────────

@pytest.mark.parametrize("now,printer,expected", [
    (NOW, {"connected": True, "state": "idle"}, "wait"),
    (NOW + 3600, {"connected": True, "state": "idle"}, "start"),
    (NOW + 3600, {"connected": True, "state": "complete"}, "start"),    # the plate was confirmed clear
    (NOW + 3600 + 299, {"connected": True, "state": "cancelled"}, "start"),
    (NOW + 3600 + 301, {"connected": True, "state": "idle"}, "late"),   # Spooler was down: never late
    (NOW + 3600, {"connected": False, "state": "offline"}, "offline"),
    (NOW + 3600, {"connected": True, "state": "error"}, "error"),
    (NOW, {"connected": True, "state": "printing"}, "busy"),            # used for something else meanwhile
    (NOW + 3600, {"connected": True, "state": "preparing"}, "busy"),
    (NOW, {"connected": False, "state": "offline"}, "wait"),            # offline is only judged at the time
])
def test_what_a_plan_does(now, printer, expected):
    assert planned.decide(_plan(), now, printer) == expected


# ── kept across a restart ───────────────────────────────────────────────────

def test_a_plan_is_kept_and_one_printer_has_one():
    planned.add(_plan())
    assert planned.get("p1").filename == "a.gcode"
    with pytest.raises(planned.PlanError):
        planned.add(_plan(filename="b.gcode"))
    planned.remove("p1")
    assert planned.get("p1") is None


def test_a_start_in_the_past_is_refused():
    with pytest.raises(planned.PlanError):
        planned.validate(_plan(start_at=NOW - 10), NOW)


def test_a_start_more_than_a_week_ahead_is_refused():
    with pytest.raises(planned.PlanError):
        planned.validate(_plan(start_at=NOW + 8 * 86400), NOW)


# ── the loop ────────────────────────────────────────────────────────────────

class FakePrinter:
    def __init__(self, st="idle", connected=True):
        self.id, self.name, self.connected, self._st = "p1", "CC1", connected, st

    def to_dict(self):
        return {"state": self._st, "connected": self.connected}


@pytest.fixture
def world(monkeypatch):
    started, events = [], []
    p = FakePrinter()
    monkeypatch.setattr(state, "printers", {"p1": p})

    async def fake_start(plan):
        started.append(plan.filename)
        return None

    monkeypatch.setattr(planned, "_start", fake_start)
    monkeypatch.setattr(planned, "_allowed", lambda plan: True)
    monkeypatch.setattr(state, "publish", lambda event, **kw: events.append((event, kw.get("data", {}))))
    return p, started, events


@pytest.mark.asyncio
async def test_the_plan_starts_the_print_at_its_time_and_is_gone(world):
    p, started, events = world
    planned.add(_plan())
    await planned.tick(NOW)
    assert started == [] and planned.get("p1") is not None
    await planned.tick(NOW + 3600)
    assert started == ["a.gcode"] and planned.get("p1") is None
    assert not [e for e in events if e[0] == "planned_start_cancelled"]


@pytest.mark.asyncio
async def test_a_plan_that_cannot_start_is_called_off_with_a_notice(world):
    p, started, events = world
    p.connected, p._st = False, "offline"
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    assert started == [] and planned.get("p1") is None
    assert events[-1][0] == "planned_start_cancelled"
    assert "offline" in events[-1][1]["reason"]


@pytest.mark.asyncio
async def test_a_plan_whose_user_lost_the_right_is_called_off(world, monkeypatch):
    p, started, events = world
    monkeypatch.setattr(planned, "_allowed", lambda plan: False)
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    assert started == [] and events[-1][0] == "planned_start_cancelled"


@pytest.mark.asyncio
async def test_a_failed_start_is_called_off_with_the_reason(world, monkeypatch):
    p, started, events = world

    async def refuse(plan):
        return "Could not start print"
    monkeypatch.setattr(planned, "_start", refuse)
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    assert planned.get("p1") is None
    assert events[-1][1]["reason"] == "Could not start print"


@pytest.mark.asyncio
async def test_another_print_on_the_printer_calls_the_plan_off(world):
    p, started, events = world
    planned.add(_plan())
    await planned.on_print_started({"printer_id": "p1", "data": {"filename": "other.gcode"}})
    assert planned.get("p1") is None
    assert events[-1][0] == "planned_start_cancelled"


@pytest.mark.asyncio
async def test_the_plans_own_start_does_not_call_anything_off(world, monkeypatch):
    p, started, events = world

    async def start_and_report(plan):
        await planned.on_print_started({"printer_id": "p1", "data": {"filename": plan.filename}})
        return None
    monkeypatch.setattr(planned, "_start", start_and_report)
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    assert not [e for e in events if e[0] == "planned_start_cancelled"]


def test_the_printer_state_shows_the_plan():
    planned.add(_plan())
    assert planned.view("p1") == {"start_at": NOW + 3600, "finish_at": NOW + 7200,
                                  "filename": "a.gcode", "job_id": None, "by": "emma"}
    assert planned.view("p2") is None


# ── over HTTP ───────────────────────────────────────────────────────────────

import io
import json
import time as _time

import auth
import http_handler
import users


def _call(method, path, cookie=None, body=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Content-Length": str(len(raw))}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    _, _, payload = out.partition(b"\r\n\r\n")
    return int(out.split(b" ")[1]), json.loads(payload or b"null")


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    users.create_user("gran", "secret1", "viewer")
    monkeypatch.setattr(state, "printers", {"p1": FakePrinter()})
    yield {"kid": auth._create_session("kid"), "gran": auth._create_session("gran")}
    auth._sessions.clear()


def test_a_start_is_planned_and_called_off_over_http(people):
    at = _time.time() + 3600
    status, data = _call("POST", "/api/planned/p1", people["kid"],
                         {"filename": "a.gcode", "print_opts": {"leveling": True}, "start_at": at,
                          "finish_at": at + 3000})
    assert status == 200, data
    plan = planned.get("p1")
    assert (plan.filename, plan.by, plan.print_opts["leveling"], plan.start_at) == ("a.gcode", "kid", True, at)

    status, _ = _call("DELETE", "/api/planned/p1", people["kid"])
    assert status == 200 and planned.get("p1") is None


def test_planning_needs_the_right_to_start_prints(people):
    status, _ = _call("POST", "/api/planned/p1", people["gran"],
                      {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 403 and planned.get("p1") is None


def test_a_busy_printer_or_a_bad_time_is_refused(people):
    state.printers["p1"]._st = "printing"
    status, data = _call("POST", "/api/planned/p1", people["kid"],
                         {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 400 and "busy" in data["error"]
    state.printers["p1"]._st = "idle"
    status, data = _call("POST", "/api/planned/p1", people["kid"],
                         {"filename": "a.gcode", "start_at": _time.time() - 60})
    assert status == 400 and "passed" in data["error"]
    status, _ = _call("POST", "/api/planned/nope", people["kid"],
                      {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 404


def test_a_called_off_plan_reads_as_a_notification():
    import notify
    title, body = notify._render("planned_start_cancelled", "CC1",
                                 {"filename": "a.gcode", "reason": planned.REASONS["offline"]})
    assert title == "CC1 — Planned print not started"
    assert body == "a.gcode: The printer was offline at the planned time."
    assert notify.EVENT_SETTING["planned_start_cancelled"] == "started"


def test_the_real_printer_state_carries_the_plan():
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "10.0.0.5", "Test Printer")
    assert p.to_dict()["planned"] is None
    planned.add(_plan())
    assert p.to_dict()["planned"]["start_at"] == NOW + 3600


@pytest.mark.asyncio
async def test_the_notice_names_the_file_without_the_printers_folder(world):
    p, started, events = world
    p.connected, p._st = False, "offline"
    planned.add(_plan(filename="/local/a.gcode"))
    await planned.tick(NOW + 3600)
    assert events[-1][1]["filename"] == "a.gcode"
