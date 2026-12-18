"""#313: a print planned to start at a set time, or so it finishes by one.

planned.py is a consumer on the bus: these tests wire it with channels.wire()
and drive it with state.publish(), and check people with the real users module."""

import asyncio
import io
import json
import time as _time

import pytest

import auth
from notify import channels
import http_handler
import persistence
import planned
import state
import users


NOW = 1_800_000_000.0


def _plan(**kw):
    base = dict(printer_id="p1", filename="a.gcode", job_id=None, print_opts={"leveling": True},
                start_at=NOW + 3600, finish_at=NOW + 7200, by="kid")
    return planned.Plan(**{**base, **kw})


# ── when the time comes (pure) ──────────────────────────────────────────────

@pytest.mark.parametrize("now,printer,expected", [
    (NOW, {"connected": True, "state": "idle"}, "wait"),
    (NOW + 3600, {"connected": True, "state": "idle"}, "start"),
    (NOW + 3600, {"connected": True, "state": "complete"}, "start"),    # the plate was confirmed clear
    (NOW + 3600 + 299, {"connected": True, "state": "cancelled"}, "start"),
    (NOW + 3600 + 301, {"connected": True, "state": "idle"}, "late"),   # never started late
    (NOW + 3600, {"connected": False, "state": "offline"}, "offline"),
    (NOW + 3600, {"connected": True, "state": "error"}, "error"),
    (NOW, {"connected": True, "state": "printing"}, "busy"),            # used for something else meanwhile
    (NOW + 3600, {"connected": True, "state": "preparing"}, "busy"),
    (NOW, {"connected": False, "state": "offline"}, "wait"),            # offline is only judged at the time
])
def test_what_a_plan_does(now, printer, expected):
    assert planned.decide(_plan(), now, printer) == expected


# ── what a plan may be ──────────────────────────────────────────────────────

def test_a_plan_is_kept_and_one_printer_has_one():
    planned.add(_plan())
    assert planned.get("p1").filename == "a.gcode"
    with pytest.raises(planned.PlanError):
        planned.add(_plan(filename="b.gcode"))
    planned.remove("p1")
    assert planned.get("p1") is None


@pytest.mark.parametrize("over,says", [
    ({"start_at": NOW - 10}, "passed"),
    ({"start_at": NOW + 10}, "too soon"),
    ({"start_at": NOW + 8 * 86400}, "a week"),
    ({"start_at": float("nan")}, "not a time"),
    ({"start_at": float("inf")}, "not a time"),
    ({"finish_at": NOW + 3000}, "after the start"),                  # before its start
    ({"finish_at": float("nan")}, "after the start"),
    ({"finish_at": NOW + 3600 + 40 * 86400}, "after the start"),     # not a print's length
    ({"filename": "", "job_id": None}, "Nothing to print"),
])
def test_a_plan_that_is_not_a_real_time_is_refused(over, says):
    with pytest.raises(planned.PlanError, match=says):
        planned.validate(_plan(**over), NOW)


def test_an_unreadable_plans_file_is_said_and_kept_aside(caplog):
    path = persistence.DATA_DIR / "planned_starts.json"
    path.write_text("{not json")
    planned._cache = None
    assert planned.get("p1") is None
    assert "could not read planned_starts.json" in caplog.text
    assert not path.exists() and list(path.parent.glob("planned_starts.json.unreadable-*"))


# ── on the bus ──────────────────────────────────────────────────────────────

class FakePrinter:
    def __init__(self, st="idle", connected=True):
        self.id, self.name, self.connected, self._st = "p1", "CC1", connected, st

    def to_dict(self):
        return {"id": self.id, "state": self._st, "connected": self.connected,
                "planned": state.planned.get(self.id)}


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    users.create_user("gran", "secret1", "viewer")
    yield {"kid": auth._create_session("kid"), "gran": auth._create_session("gran")}
    auth._sessions.clear()


@pytest.fixture
def world(monkeypatch, people):
    """Channels wired as at startup; the start itself replaced, the people real."""
    p = FakePrinter()
    monkeypatch.setattr(state, "printers", {"p1": p})
    state.reset_subscriptions()
    channels.wire()
    started, notices = [], []

    async def fake_start(plan):
        started.append(plan.filename)
        return None

    async def notice(payload):
        notices.append(payload["data"])

    monkeypatch.setattr(planned, "_start", fake_start)
    state.subscribe("planned_start_cancelled", notice)
    yield p, started, notices
    state.reset_subscriptions()


async def _settle():
    loop = asyncio.get_running_loop()
    for _ in range(3):
        await asyncio.gather(*[t for t in (*state._dispatched, *planned._tasks)
                               if t.get_loop() is loop and not t.done()])


@pytest.mark.asyncio
async def test_the_plan_starts_the_print_at_its_time_and_is_gone(world):
    p, started, notices = world
    planned.add(_plan())
    await planned.tick(NOW)
    assert started == [] and planned.get("p1") is not None
    await planned.tick(NOW + 3600)
    await _settle()
    assert started == ["a.gcode"] and planned.get("p1") is None and notices == []


@pytest.mark.asyncio
async def test_a_plan_that_cannot_start_is_called_off_with_a_notice(world):
    p, started, notices = world
    p.connected, p._st = False, "offline"
    planned.add(_plan(filename="/local/a.gcode"))
    await planned.tick(NOW + 3600)
    await _settle()
    assert started == [] and planned.get("p1") is None
    assert notices == [{"filename": "a.gcode", "reason": planned.REASONS["offline"], "by": "kid"}]


@pytest.mark.asyncio
async def test_a_plan_whose_person_may_no_longer_start_prints_is_called_off(world):
    p, started, notices = world
    planned.add(_plan())
    users.set_role("kid", "viewer")
    await planned.tick(NOW + 3600)
    await _settle()
    assert started == [] and notices[-1]["reason"] == planned.REASONS["denied"]


@pytest.mark.asyncio
async def test_a_plan_whose_person_no_longer_sees_the_printer_is_called_off(world):
    p, started, notices = world
    planned.add(_plan())
    users.set_user_printers("kid", ["another"])
    await planned.tick(NOW + 3600)
    await _settle()
    assert started == [] and notices[-1]["reason"] == planned.REASONS["denied"]


@pytest.mark.asyncio
async def test_a_failed_start_is_called_off_with_the_reason(world, monkeypatch):
    p, started, notices = world

    async def refuse(plan):
        return "Could not start print"
    monkeypatch.setattr(planned, "_start", refuse)
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    await _settle()
    assert planned.get("p1") is None and notices[-1]["reason"] == "Could not start print"


@pytest.mark.asyncio
async def test_another_print_on_the_printer_calls_the_plan_off(world):
    p, started, notices = world
    planned.add(_plan())
    state.publish("print_started", printer_id="p1", data={"filename": "other.gcode"})
    await _settle()
    assert planned.get("p1") is None and notices[-1]["reason"] == planned.REASONS["busy"]


@pytest.mark.asyncio
async def test_a_file_sent_to_the_printer_calls_the_plan_off(world):
    p, started, notices = world
    planned.add(_plan())
    state.publish("file_sent", printer_id="p1", data={"filename": "other.gcode"})
    await _settle()
    assert planned.get("p1") is None and notices[-1]["reason"] == planned.REASONS["sent"]


@pytest.mark.asyncio
async def test_the_plans_own_start_does_not_call_anything_off(world, monkeypatch):
    p, started, notices = world

    async def start_and_report(plan):
        state.publish("print_started", printer_id="p1", data={"filename": plan.filename})
        await _settle()
        return None
    monkeypatch.setattr(planned, "_start", start_and_report)
    planned.add(_plan())
    await planned.tick(NOW + 3600)
    await _settle()
    assert notices == []


@pytest.mark.asyncio
async def test_a_plan_cancelled_or_replaced_while_the_loop_looks_is_not_started(world, monkeypatch):
    p, started, notices = world
    planned.add(_plan())
    real_decide = planned.decide

    def decide_then_replace(plan, now, printer):
        verdict = real_decide(plan, now, printer)
        planned.remove("p1")                             # a DELETE lands in between …
        planned.add(_plan(filename="new.gcode", start_at=NOW + 9000))   # … and a new plan
        return verdict
    monkeypatch.setattr(planned, "decide", decide_then_replace)
    await planned.tick(NOW + 3600)
    await _settle()
    assert started == []
    assert planned.get("p1").filename == "new.gcode"


@pytest.mark.asyncio
async def test_after_a_restart_no_plan_starts_and_each_is_called_off(world):
    p, started, notices = world
    planned.add(_plan())
    planned.call_off_after_restart()
    await _settle()
    assert planned.get("p1") is None and started == []
    assert notices[-1]["reason"] == planned.REASONS["restart"]


@pytest.mark.asyncio
async def test_the_printer_state_shows_the_plan(world):
    p, started, notices = world
    planned.add(_plan())
    assert p.to_dict()["planned"] == {"start_at": NOW + 3600, "finish_at": NOW + 7200, "filename": "a.gcode"}
    planned.remove("p1")
    assert p.to_dict()["planned"] is None


def test_the_real_printer_state_carries_the_plan():
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "10.0.0.5", "Test Printer")
    assert p.to_dict()["planned"] is None
    planned.add(_plan())
    assert p.to_dict()["planned"]["start_at"] == NOW + 3600
    planned.remove("p1")


# ── over HTTP ───────────────────────────────────────────────────────────────

def _call(method, path, cookie=None, body=None, raw=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    raw = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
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
def http_world(monkeypatch, people):
    monkeypatch.setattr(state, "printers", {"p1": FakePrinter(), "p2": FakePrinter()})
    state.printers["p2"].id = "p2"
    return people


def test_a_start_is_planned_and_called_off_over_http(http_world):
    at = _time.time() + 3600
    status, data = _call("POST", "/api/planned/p1", http_world["kid"],
                         {"filename": "a.gcode", "print_opts": {"leveling": True}, "start_at": at,
                          "finish_at": at + 3000})
    assert status == 200, data
    plan = planned.get("p1")
    assert (plan.filename, plan.by, plan.print_opts["leveling"], plan.start_at) == ("a.gcode", "kid", True, at)

    status, _ = _call("DELETE", "/api/planned/p1", http_world["kid"])
    assert status == 200 and planned.get("p1") is None


def test_planning_or_cancelling_needs_the_right_to_start_prints(http_world):
    status, _ = _call("POST", "/api/planned/p1", http_world["gran"],
                      {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 403 and planned.get("p1") is None
    planned.add(_plan(start_at=_time.time() + 3600))
    status, _ = _call("DELETE", "/api/planned/p1", http_world["gran"])
    assert status == 403 and planned.get("p1") is not None


def test_a_printer_the_person_cannot_see_is_not_found_to_them(http_world):
    users.set_user_printers("kid", ["p2"])
    status, _ = _call("POST", "/api/planned/p1", http_world["kid"],
                      {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 404 and planned.get("p1") is None
    planned.add(_plan(start_at=_time.time() + 3600, by="someone"))
    status, _ = _call("DELETE", "/api/planned/p1", http_world["kid"])
    assert status == 404 and planned.get("p1") is not None


@pytest.mark.parametrize("raw", [
    b'{"filename": "a.gcode", "start_at": NaN}',
    b'{"filename": "a.gcode", "start_at": Infinity}',
    b'{"filename": "a.gcode", "start_at": "soon"}',
    b'{"filename": "a.gcode", "start_at": true}',
    b'{"filename": "a.gcode", "start_at": 1e12, "finish_at": NaN}',
    b'{"filename": "../a.gcode", "start_at": 1e12}',
    b'[1]',
])
def test_a_request_that_is_not_a_plan_is_refused(http_world, raw):
    status, _ = _call("POST", "/api/planned/p1", http_world["kid"], raw=raw)
    assert status == 400 and planned.get("p1") is None


def test_a_busy_offline_or_unknown_printer_or_a_bad_time_is_refused(http_world):
    for st, says in (("printing", "busy"), ("offline", "offline"), ("error", "error")):
        state.printers["p1"]._st = st
        status, data = _call("POST", "/api/planned/p1", http_world["kid"],
                             {"filename": "a.gcode", "start_at": _time.time() + 3600})
        assert status == 400 and says in data["error"]
    state.printers["p1"]._st = "idle"
    status, data = _call("POST", "/api/planned/p1", http_world["kid"],
                         {"filename": "a.gcode", "start_at": _time.time() - 60})
    assert status == 400 and "passed" in data["error"]
    status, _ = _call("POST", "/api/planned/nope", http_world["kid"],
                      {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 404


def test_a_refused_body_gets_one_answer(http_world, monkeypatch):
    import http_handler as hh
    monkeypatch.setattr(hh, "MAX_BODY", 10)
    status, data = _call("POST", "/api/planned/p1", http_world["kid"],
                         {"filename": "a.gcode", "start_at": _time.time() + 3600})
    assert status == 413 and planned.get("p1") is None


# ── the notice ──────────────────────────────────────────────────────────────

def test_a_called_off_plan_reads_as_a_notification():
    import notify
    title, body = notify._render("planned_start_cancelled", "CC1",
                                 {"filename": "a.gcode", "reason": planned.REASONS["offline"]})
    assert title == "CC1 — Planned print not started"
    assert body == "a.gcode: The printer was offline at the planned time."
    assert notify.EVENT_SETTING["planned_start_cancelled"] == "started"


# ── the start goes through the plugins' print-start check (#331, #332) ───────

@pytest.fixture
def start_calls(monkeypatch, people):
    import job_queue
    import printer_actions
    monkeypatch.setattr(state, "printers", {"p1": FakePrinter()})
    calls = []

    async def confirm(printer_id, print_opts=None, job_id=None, started_by=None, **kw):
        calls.append(("queue", kw))
        return {}

    async def start(printer, filename, print_opts=None, **kw):
        calls.append(("file", kw))
        return None

    monkeypatch.setattr(job_queue, "confirm_plate_cleared", confirm)
    monkeypatch.setattr(printer_actions, "start_print", start)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("job_id,kind", [(None, "file"), ("j1", "queue")])
async def test_a_planned_start_is_checked_as_scheduled_with_the_planners_rights(start_calls, job_id, kind):
    assert await planned._start(_plan(job_id=job_id)) is None
    [(called, kw)] = start_calls
    assert called == kind
    assert kw["source"] == "scheduled"
    assert kw["permissions"] == users.permissions_for("kid")
    assert "print.start" in kw["permissions"] and "users.manage" not in kw["permissions"]
