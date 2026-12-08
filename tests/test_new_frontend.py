"""http_handler.py — /new/ serves the new frontend (web/build) next to the
current one, behind the same login."""

import io

import pytest

import http_handler


def _get(path):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = "GET", path, "HTTP/1.1", f"GET {path} HTTP/1.1"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})({})
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.server = type("S", (), {})()
    h.do_GET()
    head, _, body = h.wfile.getvalue().partition(b"\r\n\r\n")
    return head.decode(), body


@pytest.fixture
def build(tmp_path, monkeypatch):
    (tmp_path / "_app" / "immutable").mkdir(parents=True)
    (tmp_path / "index.html").write_text("<!doctype html><title>new</title>")
    (tmp_path / "_app" / "immutable" / "start.abc123.js").write_text("console.log(1)")
    (tmp_path / "icon.svg").write_text("<svg/>")
    (tmp_path / "me.html").write_text("<!doctype html><title>me</title>")
    (tmp_path.parent / "secret.txt").write_text("not for the browser")
    monkeypatch.setattr(http_handler, "WEB_BUILD_DIR", tmp_path)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    return tmp_path


def test_new_without_slash_redirects_to_new_slash(build):
    head, _ = _get("/new")
    assert head.split()[1] == "301" and "Location: /new/" in head


def test_new_slash_serves_index_uncached(build):
    head, body = _get("/new/")
    assert head.split()[1] == "200"
    assert "Cache-Control: no-cache" in head and "text/html" in head
    assert b"<title>new</title>" in body


def test_hashed_assets_are_cached_for_good(build):
    head, body = _get("/new/_app/immutable/start.abc123.js")
    assert "immutable" in head and "javascript" in head
    assert body == b"console.log(1)"


def test_other_files_are_served_with_their_type(build):
    head, body = _get("/new/icon.svg")
    assert "image/svg+xml" in head and "no-cache" in head
    assert body == b"<svg/>"


def test_a_prerendered_page_is_served_by_its_name(build):
    for path in ("/new/me", "/new/me/", "/new/me?tab=1"):
        head, body = _get(path)
        assert b"<title>me</title>" in body and "no-cache" in head


def test_an_app_route_falls_back_to_index(build):
    _, body = _get("/new/queue?view=board")
    assert b"<title>new</title>" in body


def test_paths_outside_the_build_are_never_served(build):
    for path in ("/new/../secret.txt", "/new/%2e%2e/secret.txt", "/new/..%2fsecret.txt"):
        _, body = _get(path)
        assert b"not for the browser" not in body
        assert b"<title>new</title>" in body


def test_without_a_build_it_says_how_to_make_one(tmp_path, monkeypatch):
    monkeypatch.setattr(http_handler, "WEB_BUILD_DIR", tmp_path / "missing")
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    head, body = _get("/new/")
    assert head.split()[1] == "404"
    assert b"npm run build" in body


def test_new_is_behind_the_login(build, monkeypatch):
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: False)
    head, body = _get("/new/")
    assert head.split()[1] == "302" and "Location: /new/login?next=/new/" in head
    assert b"<title>new</title>" not in body


# ── Signed out: only the sign-in page and its static files are open ─────────

@pytest.fixture
def signed_out(build, monkeypatch):
    (build / "login.html").write_text("<!doctype html><title>login</title>")
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: False)
    return build


def test_the_sign_in_page_opens_without_a_session(signed_out):
    for path in ("/new/login", "/new/login/", "/new/login?next=/new/queue"):
        head, body = _get(path)
        assert head.split()[1] == "200", path
        assert b"<title>login</title>" in body


def test_the_static_files_it_needs_open_too(signed_out):
    head, body = _get("/new/_app/immutable/start.abc123.js")
    assert head.split()[1] == "200" and body == b"console.log(1)"
    head, _ = _get("/new/icon.svg")
    assert head.split()[1] == "200"


def test_every_other_new_page_sends_you_to_sign_in_and_back(signed_out):
    for path, back in (("/new/", "/new/"), ("/new/queue", "/new/queue"), ("/new/me", "/new/me"),
                       ("/new/settings/users?x=1", "/new/settings/users%3Fx%3D1")):
        head, body = _get(path)
        assert head.split()[1] == "302", path
        assert f"Location: /new/login?next={back}" in head, head
        assert b"<title>" not in body


def test_paths_that_only_look_like_the_open_ones_stay_closed(signed_out):
    for path in ("/new/loginx", "/new/login/../me", "/new/_app/../me.html", "/new/_app/env.js/../../me.html"):
        head, body = _get(path)
        assert b"<title>me</title>" not in body and b"<title>new</title>" not in body, path


def test_the_api_still_answers_401_signed_out(signed_out):
    head, _ = _get("/api/queue")
    assert head.split()[1] == "401"
