"""API keys can be rotated with a 24-hour overlap, and expired keys stop working (#185)."""

import json
import time
from datetime import datetime

import pytest

import api_tokens
import auth
import features
import http_handler
import state
import users
from test_external_token_visibility import _FakePrinter, _call, _session


@pytest.fixture(autouse=True)
def fresh():
    api_tokens.reset_failures()
    yield
    api_tokens.reset_failures()


@pytest.fixture
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("external_api", True)
    yield
    auth._sessions.clear()


def _login_off(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", False, raising=False)


def _expire(token_id: str, when: str = "2020-01-01T00:00:00") -> None:
    tokens = json.loads(api_tokens._file().read_text())
    for token in tokens:
        if token["id"] == token_id:
            token["expires_at"] = when
    api_tokens._file().write_text(json.dumps(tokens))


# ── the module contract ─────────────────────────────────────────────────────

def test_rotating_replaces_the_key_and_sets_a_24_hour_grace():
    key, rec = api_tokens.create("Home dashboard", "write", printers=["p1"])
    before = time.time()

    result = api_tokens.rotate(rec["id"])

    assert result is not None
    new_key, new, old = result
    assert new_key != key and new_key.startswith("spl_")
    assert new["id"] != old["id"]
    assert new["expires_at"] is None
    assert new["name"] == old["name"] == "Home dashboard"
    assert new["scope"] == old["scope"] == "write"
    assert new["scopes"] == old["scopes"] == ["view", "history.edit", "print.request"]
    assert new["printers"] == old["printers"] == ["p1"]
    expires = datetime.fromisoformat(old["expires_at"]).timestamp()
    assert before + api_tokens.ROTATION_GRACE_S - 2 <= expires
    assert expires <= time.time() + api_tokens.ROTATION_GRACE_S + 2
    assert old["expires_at"].endswith("Z")
    assert datetime.fromisoformat(old["expires_at"]).tzinfo is not None
    assert api_tokens.verify(key)["id"] == rec["id"]
    assert api_tokens.verify(new_key)["id"] == new["id"]
    assert api_tokens.get_token(rec["id"])["expires_at"] == old["expires_at"]


def test_rotating_a_key_that_is_already_expiring_is_refused():
    key, rec = api_tokens.create("Home dashboard", "read")
    _, new, old = api_tokens.rotate(rec["id"])
    before = old["expires_at"]
    count = len(api_tokens.list_tokens())

    with pytest.raises(ValueError, match="already being replaced"):
        api_tokens.rotate(rec["id"])

    assert api_tokens.get_token(rec["id"])["expires_at"] == before
    assert len(api_tokens.list_tokens()) == count
    assert api_tokens.verify(key)["id"] == rec["id"]


def test_rotating_an_unknown_key_returns_none():
    assert api_tokens.rotate("nope") is None


def test_rotation_respects_the_key_limit():
    for i in range(api_tokens.MAX_TOKENS):
        api_tokens.create(f"k{i}", "read")
    first = api_tokens.list_tokens()[0]

    with pytest.raises(ValueError, match="At most"):
        api_tokens.rotate(first["id"])


def test_rotating_an_old_name_scoped_key_stores_the_expanded_scopes():
    key = "spl_" + "k" * 43
    api_tokens._file().write_text(json.dumps([{
        "id": "custom", "name": "old", "scope": "write",
        "hash": api_tokens._hash(key), "hint": "spl_kkkk…",
        "created": "2026-12-14T10:00:00", "last_used": None,
    }]))

    new_key, new, old = api_tokens.rotate("custom")

    assert new["scope"] == "write"
    assert new["scopes"] == ["view", "history.edit", "print.request"]
    assert old["expires_at"]
    assert api_tokens.verify(key)["id"] == "custom"
    assert api_tokens.verify(new_key)["id"] == new["id"]


def test_an_expired_key_is_deleted_and_cannot_be_verified_or_listed():
    key, rec = api_tokens.create("old", "read")
    _expire(rec["id"])

    assert api_tokens.verify(key) is None
    assert json.loads(api_tokens._file().read_text()) == []
    assert api_tokens.get_token(rec["id"]) is None
    assert api_tokens.list_tokens() == []


def test_an_expired_key_does_not_count_toward_the_key_limit():
    for i in range(api_tokens.MAX_TOKENS):
        api_tokens.create(f"k{i}", "read")
    _expire(api_tokens.list_tokens()[0]["id"])

    api_tokens.create("replacement", "read")

    assert len(api_tokens.list_tokens()) == api_tokens.MAX_TOKENS


def test_an_expired_key_stops_working_on_the_external_api(login_on):
    users.create_user("boss", "secret1", "admin")
    key, _ = api_tokens.create("old", "read")

    assert _call("GET", "/api/external/v1/printers", key)[0] == 200
    _expire(api_tokens.list_tokens()[0]["id"])

    status, _ = _call("GET", "/api/external/v1/printers", key)
    assert status == 401
    assert _call("GET", "/api/api-tokens", cookie=_session("boss"))[1]["tokens"] == []


# ── the HTTP route (Settings -> API access) ─────────────────────────────────

def test_the_rotate_route_returns_the_new_key_once(monkeypatch):
    _login_off(monkeypatch)
    features.set_enabled("external_api", True)
    key, rec = api_tokens.create("Home dashboard", "read", printers=["p1"])

    status, data = _call("POST", f"/api/api-tokens/{rec['id']}/rotate")

    assert status == 200
    assert data["key"] != key and data["key"].startswith("spl_")
    assert data["token"]["id"] != rec["id"] and data["token"]["expires_at"] is None
    assert data["previous"]["id"] == rec["id"]
    assert data["previous"]["expires_at"]
    assert _call("GET", "/api/external/v1/printers", key)[0] == 200
    assert _call("GET", "/api/external/v1/printers", data["key"])[0] == 200
    listed = {t["id"]: t for t in _call("GET", "/api/api-tokens")[1]["tokens"]}
    assert listed[rec["id"]]["expires_at"] == data["previous"]["expires_at"]
    assert listed[data["token"]["id"]]["expires_at"] is None


def test_rotating_an_already_expiring_key_returns_400(monkeypatch):
    _login_off(monkeypatch)
    _, rec = api_tokens.create("Home dashboard", "read")
    _, first = _call("POST", f"/api/api-tokens/{rec['id']}/rotate")
    before = first["previous"]["expires_at"]
    count = len(api_tokens.list_tokens())

    status, data = _call("POST", f"/api/api-tokens/{rec['id']}/rotate")

    assert status == 400 and data == {"error": "This key is already being replaced."}
    assert api_tokens.get_token(rec["id"])["expires_at"] == before
    assert len(api_tokens.list_tokens()) == count


def test_the_rotate_route_returns_404_for_an_unknown_key(monkeypatch):
    _login_off(monkeypatch)

    status, data = _call("POST", "/api/api-tokens/deadbeef/rotate")

    assert status == 404 and data == {"error": "No such key"}


def test_rotating_at_the_key_limit_returns_400(monkeypatch):
    _login_off(monkeypatch)
    for i in range(api_tokens.MAX_TOKENS):
        api_tokens.create(f"k{i}", "read")
    first = api_tokens.list_tokens()[0]

    status, data = _call("POST", f"/api/api-tokens/{first['id']}/rotate")

    assert status == 400
    assert data == {"error": "At most 20 keys; revoke one you no longer use."}


def test_a_key_removed_while_rotating_returns_404(monkeypatch):
    _login_off(monkeypatch)
    _, rec = api_tokens.create("Home dashboard", "read")
    monkeypatch.setattr(api_tokens, "rotate", lambda token_id, **kwargs: None)

    status, data = _call("POST", f"/api/api-tokens/{rec['id']}/rotate")

    assert status == 404 and data == {"error": "No such key"}


def test_the_rotate_route_requires_apitokens_manage(login_on):
    users.create_user("boss", "secret1", "admin")
    users.create_role("viewer2", ["view"], "Viewer")
    users.create_user("viewer", "secret1", "viewer2")
    key, rec = api_tokens.create("Home dashboard", "read")

    status, data = _call("POST", f"/api/api-tokens/{rec['id']}/rotate",
                         cookie=_session("viewer"))

    assert status == 403 and data == {"error": "forbidden", "need": "apitokens.manage"}
    assert api_tokens.get_token(rec["id"])["expires_at"] is None


def test_a_restricted_manager_cannot_rotate_a_key_beyond_their_scope(login_on, monkeypatch):
    monkeypatch.setattr(state, "printers",
                        {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})
    users.create_role("keys", ["view", "apitokens.manage"], "Keys", printers=["p1"])
    users.create_user("keeper", "secret1", "keys")
    worker = _session("keeper")
    wider = api_tokens.create("admin write", "write", printers=["p1"])[1]
    other_printer = api_tokens.create("admin p2", "read", printers=["p2"])[1]

    wide_status, wide = _call("POST", f"/api/api-tokens/{wider['id']}/rotate",
                             cookie=worker)
    printer_status, printer = _call(
        "POST", f"/api/api-tokens/{other_printer['id']}/rotate", cookie=worker)

    assert wide_status == 403
    assert wide == {"error": "You can't make a key that does more than you may do"}
    assert printer_status == 403
    assert printer == {"error": "You can't make a key that does more than you may do"}
    assert all(t["expires_at"] is None for t in api_tokens.list_tokens())


def test_a_restricted_manager_can_rotate_their_own_key(login_on, monkeypatch):
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1")})
    users.create_role("keys", ["view", "apitokens.manage"], "Keys", printers=["p1"])
    users.create_user("keeper", "secret1", "keys")
    own = api_tokens.create("own", "read", printers=["p1"])[1]

    status, data = _call("POST", f"/api/api-tokens/{own['id']}/rotate",
                         cookie=_session("keeper"))

    assert status == 200
    assert data["token"]["printers"] == ["p1"]
    assert data["previous"]["expires_at"]
