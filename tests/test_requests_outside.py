"""Print requests from outside: asking with a "requests" key, following by the
link's token with no login, what the link shows, the request page, and when
a request should be printed (job_queue.schedule)."""

import asyncio
import io
import json

import pytest

import api_tokens
import auth
import features
import http_common
import http_handler
import httpx
import job_queue
import notify
import print_requests
import state
import transport
import users


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    monkeypatch.setattr(state, "printers", {})
    monkeypatch.setattr(notify, "notify", lambda n: True)
    monkeypatch.setattr(notify, "notify_user", lambda u, n: True)
    users.ensure_initialised()
    api_tokens.reset_failures()
    features.set_enabled("print_requests", True)
    features.set_enabled("external_api", False)
    yield
    api_tokens.reset_failures()


def call(method, path, key=None, body=None, raw=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    hdrs = {"Content-Length": str(len(data))}
    if key:
        hdrs["Authorization"] = f"Bearer {key}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.8", 1234)
    h.rfile, h.wfile = io.BytesIO(data), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    if b"application/json" in head:
        return status, json.loads(payload)
    return status, payload


def acall(method, path, body=None, raw=None):
    """Hit the native ASGI app for routes that already moved out of SPHandler."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.request(method, path, content=data, follow_redirects=False)
    r = asyncio.run(go())
    try:
        payload = r.json()
    except Exception:
        payload = r.content
    return r.status_code, payload


def aget(path):
    return acall("GET", path)


def _key(scope="requests"):
    return api_tokens.create("Request page", scope)[0]


ASK = {"title": "Hook", "name": "Kari", "email": "kari@example.com", "quantity": 2, "needed_by": "2030-05-01"}


# ── asking with a key ────────────────────────────────────────────────────────

def test_a_requests_key_asks_for_a_print_with_api_access_off():
    status, d = call("POST", "/api/external/v1/requests", _key(), ASK)
    assert status == 200 and d["ok"]
    assert d["follow"] == f"/ask?r={d['token']}"
    assert d["request"]["stage"] == "new" and d["request"]["name"] == "Kari"
    stored = print_requests.list_requests()[0]
    assert stored["source"] == "external" and stored["owner"] is None and stored["quantity"] == 2
    assert "token" not in stored                             # never in the handler's list


def test_asking_needs_a_name_and_a_title():
    assert call("POST", "/api/external/v1/requests", _key(), {"title": "Hook"})[0] == 400
    assert call("POST", "/api/external/v1/requests", _key(), {"name": "Kari"})[0] == 400


def test_a_requests_key_reaches_nothing_else():
    features.set_enabled("external_api", True)
    key = _key()
    assert call("GET", "/api/external/v1/history", key)[0] == 403
    assert call("GET", "/api/external/v1/printers", key)[0] == 403


def test_a_read_key_cannot_ask_and_no_key_cannot_either():
    assert call("POST", "/api/external/v1/requests", _key("read"), ASK)[0] == 403
    assert call("POST", "/api/external/v1/requests", None, ASK)[0] == 401


def test_nothing_from_outside_with_print_requests_off():
    features.set_enabled("print_requests", False)
    assert call("POST", "/api/external/v1/requests", _key(), ASK)[0] == 403
    assert aget("/ask")[0] == 404
    assert aget("/api/public/requests/abcdefghijklmnopqrstuvwx")[0] == 404


def test_a_file_goes_with_a_new_request_only():
    key = _key()
    token = call("POST", "/api/external/v1/requests", key, ASK)[1]["token"]
    status, d = call("POST", f"/api/external/v1/requests/{token}/files?name=hook.png", key, raw=b"\x89PNG....")
    assert status == 200 and d["request"]["files"] == ["hook.png"]
    req_id = print_requests.id_for_token(token)
    print_requests.act(req_id, "approve", "polly")
    assert call("POST", f"/api/external/v1/requests/{token}/files?name=b.png", key, raw=b"x")[0] == 400
    assert call("POST", "/api/external/v1/requests/nosuchtokennosuchtoken/files?name=b.png", key, raw=b"x")[0] == 404


# ── following by the link ────────────────────────────────────────────────────

def test_the_link_shows_the_request_without_login_and_nothing_private():
    token = call("POST", "/api/external/v1/requests", _key(), ASK)[1]["token"]
    req_id = print_requests.id_for_token(token)
    print_requests.act(req_id, "approve", "polly", reply="This week")
    status, view = aget(f"/api/public/requests/{token}")
    assert status == 200
    assert view["stage"] == "approved" and view["reply"] == "This week" and view["needed_by"]
    assert not {"email", "owner", "id", "token", "job_id", "history_by"} & set(view)
    assert all(set(h) == {"at", "stage"} for h in view["history"])     # not who moved it


def test_a_wrong_token_finds_nothing():
    call("POST", "/api/external/v1/requests", _key(), ASK)
    assert aget("/api/public/requests/not-the-token-at-all")[0] == 404
    assert aget("/api/public/requests/x")[0] == 404
    assert print_requests.public_view("") is None


def test_any_key_can_follow_through_the_api():
    token = call("POST", "/api/external/v1/requests", _key(), ASK)[1]["token"]
    status, view = call("GET", f"/api/external/v1/requests/{token}", _key("read"))
    assert status == 200 and view["title"] == "Hook"


def test_the_request_page_is_served_without_login():
    status, page = aget("/ask")
    assert status == 200 and b"Ask for a print" in page and b'const API_KEY = "";' in page


def test_a_signed_in_requester_sees_their_own_token():
    users.create_user("kid", "secret1", "family")
    req = print_requests.create("kid", {"title": "Dragon"})
    assert print_requests.list_requests("kid")[0]["token"] == req["token"]
    assert "token" not in print_requests.list_requests()[0]


# ── needed by ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value,ok", [("2030-05-01", True), (1900000000, True), ("1900000000", True),
                                      ("2030-05-01T12:00", True), ("next week", False), (5, False)])
def test_needed_by(value, ok):
    if ok:
        assert print_requests._needed_by(value) > 1.8e9
    else:
        with pytest.raises(print_requests.RequestError):
            print_requests._needed_by(value)


# ── when it should be printed ────────────────────────────────────────────────

def _job(jid, status="queued", secs=3600, **kw):
    return dict({"id": jid, "status": status, "quantity": 1, "print_info": {"print_time": secs}}, **kw)


def test_schedule_fills_the_free_printer_first():
    printers = [{"id": "a", "connected": True, "state": "printing", "time_remaining": 1800, "printer_type": "cc1"},
                {"id": "b", "connected": True, "state": "idle", "printer_type": "cc1"},
                {"id": "c", "connected": False, "state": "offline", "printer_type": "cc1"}]
    jobs = [_job("p", "printing", assigned_printer_id="a"), _job("j1"), _job("j2"), _job("j3", secs=0),
            _job("j4"), _job("in", inbox=True), _job("cc2", printer_type="cc2")]
    plan = job_queue.schedule(jobs, printers, 1000)
    assert plan["p"] == {"printer": "a", "start": None, "end": 2800}
    assert plan["j1"] == {"printer": "b", "start": 1000, "end": 4600}
    assert plan["j2"] == {"printer": "a", "start": 2800, "end": 6400}
    assert plan["j3"] == {"printer": "b", "start": 4600, "end": None}     # no print time known
    assert plan["j4"] == {"printer": "b", "start": None, "end": None}      # after it on the same printer
    assert "in" not in plan and "cc2" not in plan                       # inbox, and no printer can take it


def test_schedule_after_an_unknown_time_knows_neither_start_nor_end():
    printers = [{"id": "a", "connected": True, "state": "idle"}]
    plan = job_queue.schedule([_job("j1", secs=0), _job("j2")], printers, 0)
    assert plan["j1"] == {"printer": "a", "start": 0, "end": None}
    assert plan["j2"] == {"printer": "a", "start": None, "end": None}


def test_a_queued_request_says_when_it_should_be_printed(monkeypatch):
    req = print_requests.create("polly", {"title": "Hook"})
    jobs = [_job("j1", quantity=2)]
    monkeypatch.setattr(job_queue, "list_jobs", lambda: jobs)
    monkeypatch.setattr(print_requests, "_plan", lambda js: {"j1": {"printer": "a", "start": 100, "end": 7300}})
    print_requests.act(req["id"], "link", "polly", job_id="j1")
    view = print_requests.public_view(req["token"])
    assert view["stage"] == "queued" and view["estimate"] == {"start": 100, "end": 7300}


# ── the page itself: from the new frontend's files, not from public/ ─────────

def test_the_request_page_comes_from_the_new_frontends_build(tmp_path, monkeypatch):
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<!doctype html>")
    (build / "ask.html").write_text("<!doctype html><title>from the build</title>")
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", build)
    status, page = aget("/ask")
    assert status == 200 and b"from the build" in page


def test_the_request_page_comes_from_web_static_without_a_build(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    (static / "ask.html").write_text("<!doctype html><title>from static</title>")
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", tmp_path / "nothing-built")
    monkeypatch.setattr(http_common, "WEB_STATIC_DIR", static)
    status, page = aget("/ask")
    assert status == 200 and b"from static" in page


def test_the_request_page_is_sent_with_the_privacy_headers():
    """The token is in the page's address: no referrer, no sniffing, never cached."""
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.get("/ask")
    r = asyncio.run(go())
    assert r.headers.get("referrer-policy") == "no-referrer"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "no-cache" in r.headers.get("cache-control", "")


def test_a_write_key_can_still_ask_for_a_print():
    # 2.x promised "scope requests or write"; #186 keeps the old surface for 3.0.x.
    status, d = call("POST", "/api/external/v1/requests", _key("write"), ASK)
    assert status == 200 and d["request"]["title"] == "Hook"
