"""An external API key must not see printers its creator could not see (#273).

The key records the printer set of the user who made it, and every external
route honours it. Keys made before that field existed keep their old, full
access until they are recreated.
"""

import io
import json

import pytest

import api_tokens
import auth
import features
import http_handler
import persistence
import state
import users

A, B, C = "a" * 32, "b" * 32, "c" * 32
JPEG = b"\xff\xd8" + b"x" * 40 + b"\xff\xd9"


class _FakePrinter:
    def __init__(self, pid):
        self.id = pid
        self.name = pid
        self.printer_type = "cc2"
        self.connected = True
        self.status = {}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": "cc2",
                "connected": True, "state": "idle", "attrs": {}}

    def print_context(self):
        return {"print_id": None, "job_id": None, "started_at": None, "owner": None,
                "current_layer": None, "total_layers": None, "pauses": []}


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("external_api", True)
    api_tokens.reset_failures()
    yield
    auth._sessions.clear()
    api_tokens.reset_failures()


@pytest.fixture
def two_printers(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})


@pytest.fixture
def history():
    persistence.append_history({"id": A, "timestamp": "2026-10-06T21:00:00", "printer_id": "p1",
                                "printer_name": "CC2", "filename": "benchy.gcode", "filament_mm": 4000,
                                "filament_g": 12.4, "print_time_s": 3000, "end_state": "complete",
                                "snapshot": True, "material": "PETG"})
    persistence.append_history({"id": B, "timestamp": "2026-10-05T10:00:00", "printer_id": "p2",
                                "printer_name": "CC1", "filename": "cube.gcode", "filament_mm": 900,
                                "filament_g": 2.7, "print_time_s": 600, "end_state": "error"})
    persistence.save_snapshot(A, JPEG)


def _raw_call(method, path, key=None, cookie=None, body=None):
    """Run one request through the real SPHandler without opening a socket."""
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Authorization": f"Bearer {key}" if key else "", "Content-Length": str(len(raw))}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    head, _, payload = out.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), payload


def _call(method, path, key=None, cookie=None, body=None):
    status, payload = _raw_call(method, path, key, cookie, body)
    return status, json.loads(payload) if payload else None


def _session(username):
    return auth._create_session(username)


def _restricted_worker(printers=("p1",)):
    users.create_role("shopa", ["view", "apitokens.manage"], "Shop", printers=list(printers))
    users.create_user("worker", "secret1", "shopa")
    return _session("worker")


def _key_for(printers):
    return api_tokens.create("crm", "read", printers=printers)[0]


# ── enforcement on the external routes ──────────────────────────────────────

def test_a_restricted_key_lists_only_its_printers(two_printers, history):
    key = _key_for(["p1"])

    status, data = _call("GET", "/api/external/v1/history", key)
    assert status == 200 and data["total"] == 1 and [i["id"] for i in data["items"]] == [A]

    assert _call("GET", "/api/external/v1/history?printer=p2", key)[1]["total"] == 0
    assert _call("GET", "/api/external/v1/stats", key)[1]["prints"] == 1
    assert set(_call("GET", "/api/external/v1/stats", key)[1]["by_printer"]) == {"CC2"}
    assert [p["id"] for p in _call("GET", "/api/external/v1/printers", key)[1]["items"]] == ["p1"]


def test_a_restricted_key_gets_404_for_a_hidden_print(two_printers, history):
    key = _key_for(["p1"])

    assert _call("GET", f"/api/external/v1/history/{A}", key)[0] == 200
    assert _call("GET", f"/api/external/v1/history/{B}", key)[0] == 404
    status, picture = _raw_call("GET", f"/api/external/v1/history/{A}/picture", key)
    assert status == 200 and picture == JPEG
    assert _raw_call("GET", f"/api/external/v1/history/{B}/picture", key)[0] == 404


def test_a_restricted_write_key_cannot_edit_a_hidden_print(two_printers, history):
    key = api_tokens.create("crm", "write", printers=["p1"])[0]

    assert _call("PATCH", f"/api/external/v1/history/{B}", key, body={"reference": "1"})[0] == 404
    assert persistence.load_history()[1].get("reference") is None
    assert _call("PATCH", f"/api/external/v1/history/{A}", key, body={"reference": "7"})[0] == 200


def test_an_unrestricted_key_is_unchanged(two_printers, history):
    key = _key_for("*")

    data = _call("GET", "/api/external/v1/history", key)[1]
    assert data["total"] == 2
    assert {p["id"] for p in _call("GET", "/api/external/v1/printers", key)[1]["items"]} == {"p1", "p2"}
    assert _call("GET", "/api/external/v1/stats", key)[1]["prints"] == 2


def test_a_key_without_a_printer_set_behaves_as_before(two_printers, history):
    key = api_tokens.create("old", "read")[0]

    assert _call("GET", "/api/external/v1/history", key)[1]["total"] == 2
    assert len(_call("GET", "/api/external/v1/printers", key)[1]["items"]) == 2
    record = api_tokens.list_tokens()[0]
    assert record["printers"] is None


def test_a_malformed_printer_set_on_a_key_sees_no_printer(two_printers, history, caplog):
    key = _key_for(["p1"])
    tokens = json.loads(api_tokens._file().read_text())
    tokens[0]["printers"] = "p1"
    api_tokens._file().write_text(json.dumps(tokens))

    with caplog.at_level("WARNING"):
        data = _call("GET", "/api/external/v1/history", key)[1]

    assert data["total"] == 0
    assert "malformed printer set" in caplog.text


def test_create_refuses_a_printer_set_it_cannot_read():
    with pytest.raises(ValueError, match="printers"):
        api_tokens.create("crm", "read", printers=42)


def test_a_print_without_a_printer_id_stays_visible(two_printers, history):
    persistence.append_history({"id": C, "timestamp": "2026-10-04T10:00:00", "printer_name": "Old",
                                "filename": "old.gcode", "end_state": "complete"})
    persistence.append_history({"id": "d" * 32, "timestamp": "2026-10-04T11:00:00",
                                "printer_id": "", "filename": "empty-id.gcode", "end_state": "complete"})
    key = _key_for(["p1"])

    data = _call("GET", "/api/external/v1/history", key)[1]
    assert [i["id"] for i in data["items"]] == [A, "d" * 32, C]


def test_a_malformed_key_printer_set_covers_no_named_printer():
    assert api_tokens.covers({"printers": "p1"}, "p1") is False
    assert api_tokens.covers({"printers": ["p1"]}, "p1") is True
    assert api_tokens.covers({"printers": None}, "anything") is True
    with pytest.raises(ValueError):
        api_tokens._printer_scope(None)


# ── what creation records ───────────────────────────────────────────────────

def test_creating_a_key_freezes_the_creators_printers(two_printers):
    worker = _restricted_worker()

    status, data = _call("POST", "/api/api-tokens", cookie=worker,
                         body={"name": "shop crm", "scope": "read"})

    assert status == 200 and data["token"]["printers"] == ["p1"]
    assert api_tokens.list_tokens()[0]["printers"] == ["p1"]
    assert _call("GET", "/api/external/v1/history", data["key"])[1]["total"] == 0


def test_an_admin_key_records_every_printer(two_printers):
    users.create_user("boss", "secret1", "admin")
    boss = _session("boss")

    status, data = _call("POST", "/api/api-tokens", cookie=boss,
                         body={"name": "dashboard", "scope": "read"})

    assert status == 200 and data["token"]["printers"] == "*"


def test_creating_a_key_records_its_creator_and_rotation_keeps_it(two_printers):
    worker = _restricted_worker()

    status, data = _call("POST", "/api/api-tokens", cookie=worker,
                         body={"name": "shop crm", "scope": "read"})
    assert status == 200 and data["token"]["owner"] == "worker"
    assert api_tokens.list_tokens()[0]["owner"] == "worker"

    rotated, data = _call("POST", f"/api/api-tokens/{data['token']['id']}/rotate", cookie=worker)
    assert rotated == 200 and data["token"]["owner"] == "worker"


def test_a_key_created_with_login_off_is_unrestricted(two_printers, history, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", False, raising=False)

    status, data = _call("POST", "/api/api-tokens", body={"name": "local", "scope": "read"})

    assert status == 200 and data["token"]["printers"] == "*"
    assert data["token"]["owner"] is None
    key = data["key"]
    assert _call("GET", "/api/external/v1/history", key)[1]["total"] == 2
    assert _call("GET", "/api/external/v1/stats", key)[1]["prints"] == 2
    assert len(_call("GET", "/api/external/v1/printers", key)[1]["items"]) == 2


def test_a_configured_printer_that_does_not_exist_is_not_frozen(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1")})
    worker = _restricted_worker(printers=("p1", "p2"))

    status, data = _call("POST", "/api/api-tokens", cookie=worker,
                         body={"name": "shop crm", "scope": "read"})

    assert status == 200 and data["token"]["printers"] == ["p1"]


def test_the_frozen_set_does_not_follow_later_role_changes(two_printers, history):
    worker = _restricted_worker()
    key = _call("POST", "/api/api-tokens", cookie=worker,
                body={"name": "shop crm", "scope": "read"})[1]["key"]

    users.update_role("shopa", printers=["p1", "p2"])

    assert _call("GET", "/api/external/v1/history", key)[1]["total"] == 1
    assert _call("GET", f"/api/external/v1/history/{B}", key)[0] == 404
