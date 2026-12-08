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
    assert head.split()[1] == "302" and "Location: /login" in head
    assert b"<title>new</title>" not in body
