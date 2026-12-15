"""Keys for a slicer that talks to Spooler as a Moonraker host (#145).

A Moonraker key is a normal API key bound to one printer. Its scope says
what it may do there: `upload` (the #185 name `print.queue`) only queues,
`print.start` also sends straight to the printer and starts it.
"""

import pytest

import api_tokens


@pytest.mark.parametrize("scope, queue, start", [
    ("upload", True, False),
    ("print.start", True, True),
    ("read", False, False),
    ("write", False, False),
    ("requests", False, False),
])
def test_a_scope_allows_queueing_and_starting(scope, queue, start):
    record = {"scope": scope}
    assert api_tokens.has_scope(record, "print.queue") is queue
    assert api_tokens.has_scope(record, "print.start") is start


# ── making a key for one printer (Settings -> API access) ───────────────────

import auth
import features
import http_handler
import state
import users
from test_external_token_visibility import _FakePrinter, _call, _session


@pytest.fixture
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("external_api", True)
    api_tokens.reset_failures()
    yield
    auth._sessions.clear()
    api_tokens.reset_failures()


def test_a_key_can_be_made_for_one_printer(login_on, monkeypatch):
    monkeypatch.setattr(_FakePrinter, "to_dict", lambda self: {"id": self.id, "name": self.name, "printer_type": "cc2", "connected": True, "state": "idle", "capabilities": ["upload"]})
    users.create_user("boss", "secret1", "admin")

    status, data = _call("POST", "/api/api-tokens", cookie=_session("boss"),
                         body={"name": "Orca CC1 direct", "scope": "print.start", "printer": "p2"})

    assert status == 200
    assert data["token"]["printers"] == ["p2"] and data["token"]["scope"] == "print.start"


def test_a_key_cannot_be_made_for_a_printer_its_creator_cannot_see(login_on):
    users.create_role("shop", ["view", "apitokens.manage", "print.queue"], "Shop", printers=["p1"])
    users.create_user("worker", "secret1", "shop")
    worker = _session("worker")

    status, data = _call("POST", "/api/api-tokens", cookie=worker,
                         body={"name": "Orca CC1", "scope": "upload", "printer": "p2"})

    assert status == 400
    assert api_tokens.list_tokens() == []


@pytest.mark.parametrize("path", ["/api/external/v1/history", "/api/external/v1/printers", "/api/external/v1/stats"])
def test_a_print_start_key_cannot_read_the_external_api(login_on, path):
    key = api_tokens.create("Orca CC1 direct", "print.start", printers=["p1"])[0]

    status, _ = _call("GET", path, key)

    assert status == 403


def test_a_direct_key_needs_a_printer(login_on):
    users.create_user("boss", "secret1", "admin")

    status, _ = _call("POST", "/api/api-tokens", cookie=_session("boss"),
                      body={"name": "Orca direct", "scope": "print.start"})

    assert status == 400 and api_tokens.list_tokens() == []


def test_a_direct_key_needs_a_printer_that_can_take_files(login_on, monkeypatch):
    class NoUpload(_FakePrinter):
        def to_dict(self):
            return {**super().to_dict(), "capabilities": []}
    monkeypatch.setitem(state.printers, "p2", NoUpload("p2"))
    users.create_user("boss", "secret1", "admin")

    status, data = _call("POST", "/api/api-tokens", cookie=_session("boss"),
                         body={"name": "Orca direct", "scope": "print.start", "printer": "p2"})

    assert status == 400 and "can't receive files" in data["error"]


@pytest.mark.parametrize("scope, permissions", [
    ("print.start", ["view", "apitokens.manage", "print.queue"]),     # may queue, not start
    ("upload", ["view", "apitokens.manage"]),                         # may not even queue
])
def test_a_key_cannot_do_more_than_its_creator(login_on, scope, permissions):
    users.create_role("keys", permissions, "Keys")
    users.create_user("keeper", "secret1", "keys")

    status, _ = _call("POST", "/api/api-tokens", cookie=_session("keeper"),
                      body={"name": "Orca", "scope": scope, "printer": "p1"})

    assert status == 403 and api_tokens.list_tokens() == []
