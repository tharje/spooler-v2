"""http_handler.py — `/` serves the frontend (web/build); the old addresses go to it, and a
checkout that has not built it says how to."""

import asyncio

import httpx
import pytest

import http_common
import http_handler
import transport


def _get(path, accept="text/html"):
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.get(path, headers={"Accept": accept}, follow_redirects=False)
    r = asyncio.run(go())
    head = f"HTTP/1.1 {r.status_code}\r\n" + "\r\n".join(
        f"{k.title()}: {v}" for k, v in r.headers.items())
    return head, r.content


def _status(head):
    return head.split()[1]


@pytest.fixture
def build(tmp_path, monkeypatch):
    b = tmp_path / "build"
    (b / "_app" / "immutable").mkdir(parents=True)
    (b / "index.html").write_text("<!doctype html><title>new</title>")
    (b / "_app" / "immutable" / "start.abc123.js").write_text("console.log(1)")
    (b / "icon.svg").write_text("<svg/>")
    (b / "sw.js").write_text("// new sw")
    (b / "manifest.json").write_text('{"start_url": "/"}')
    (b / "me.html").write_text("<!doctype html><title>me</title>")
    (b / "spools.html").write_text("<!doctype html><title>spools</title>")
    (b / "login.html").write_text("<!doctype html><title>login</title>")
    (tmp_path / "secret.txt").write_text("not for the browser")
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", b)
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "proxy_spoolman_enabled", lambda: False)
    return b


# ── Signed in ────────────────────────────────────────────────────────────────

def test_root_serves_the_new_frontend_uncached(build):
    head, body = _get("/")
    assert _status(head) == "200" and "no-cache" in head and "text/html" in head
    assert b"<title>new</title>" in body


def test_hashed_assets_are_cached_for_good(build):
    head, body = _get("/_app/immutable/start.abc123.js")
    assert "immutable" in head and "javascript" in head and body == b"console.log(1)"


def test_a_prerendered_page_is_served_by_its_name(build):
    for path in ("/me", "/me/", "/me?tab=1"):
        head, body = _get(path)
        assert b"<title>me</title>" in body and "no-cache" in head, path


def test_an_app_route_falls_back_to_index(build):
    _, body = _get("/queue?view=board")
    assert b"<title>new</title>" in body


def test_the_service_worker_and_manifest_come_from_the_new_frontend(build):
    """Same addresses as before, so installed apps and push subscriptions carry on."""
    assert _get("/sw.js")[1] == b"// new sw"
    assert b'"start_url": "/"' in _get("/manifest.json")[1]


def test_paths_outside_the_build_are_never_served(build):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        _, body = _get(path)
        assert b"not for the browser" not in body, path


def test_new_redirects_to_the_same_page_at_root(build):
    for path, to in (("/new", "/"), ("/new/", "/"), ("/new/queue", "/queue"),
                     ("/new/settings/users?x=1", "/settings/users?x=1")):
        head, _ = _get(path)
        assert _status(head) == "301" and f"Location: {to}\r" in head + "\r", (path, head)


def test_new_never_redirects_to_another_site(build):
    """Slashes and backslashes after /new/ must not become another-site redirects."""
    for path, to in (("/new//example.com", "/example.com"),
                     ("/new//example.com/x?y=1", "/example.com/x?y=1"),
                     ("/new///example.com", "/example.com"),
                     (r"/new/\evil.example", "/evil.example"),
                     (r"/new/\\example.com", "/example.com")):
        head, _ = _get(path)
        assert _status(head) == "301" and f"Location: {to}\r" in head + "\r", (path, head)


def test_the_old_frontends_addresses_go_to_the_same_page_at_root(build):
    """The previous interface (/old/) is gone; a bookmark to it lands on the page that replaced it."""
    for path, to in (("/old", "/"), ("/old/", "/"), ("/old/index.html", "/"), ("/old/style.css", "/"),
                     ("/old/queue?x=1", "/queue?x=1")):
        head, _ = _get(path)
        assert _status(head) == "301" and f"Location: {to}\r" in head + "\r", (path, head)


def test_the_old_frontends_folder_is_gone():
    from pathlib import Path
    root = Path(http_handler.__file__).parent
    assert not (root / "public").exists()
    assert not (root / "asset_versions.py").exists()


def test_our_pages_win_over_the_spoolman_proxy(build, monkeypatch):
    """With the Spoolman UI proxied, an unknown page used to go to Spoolman. /spools is ours."""
    monkeypatch.setattr(http_handler, "proxy_spoolman_enabled", lambda: True)
    _, body = _get("/spools")
    assert b"<title>spools</title>" in body
    called = []
    monkeypatch.setattr(http_handler.SPHandler, "_proxy_spoolman_ui", lambda self, m, p: called.append(p))
    _get("/spool/show/3")
    assert called == ["/"]


def test_without_a_build_the_pages_say_how_to_build_it(tmp_path, monkeypatch):
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", tmp_path / "missing")
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "proxy_spoolman_enabled", lambda: False)
    for path in ("/", "/login", "/queue"):
        head, body = _get(path)
        assert _status(head) == "503" and "text/html" in head, (path, head)
        assert b"npm run build" in body and b"install-web.sh" in body and b"Docker" in body


def test_without_a_build_the_app_files_still_come_from_web_static(tmp_path, monkeypatch):
    """The installed app's files live in web/static, so they are there even before a build."""
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", tmp_path / "missing")
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    for path in ("/sw.js", "/manifest.json", "/icon-192.png", "/icon.svg"):
        head, body = _get(path)
        assert _status(head) == "200" and body, path
    assert b"showNotification" in _get("/sw.js")[1]


# ── Signed out: only the sign-in page and the files it needs are open ──────

@pytest.fixture
def signed_out(build, monkeypatch):
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: False)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: False)
    return build


def test_the_sign_in_page_opens_without_a_session(signed_out):
    for path in ("/login", "/login/", "/login?next=/queue"):
        head, body = _get(path)
        assert _status(head) == "200" and b"<title>login</title>" in body, path


def test_the_files_it_needs_open_too(signed_out):
    for path in ("/_app/immutable/start.abc123.js", "/icon.svg", "/sw.js", "/manifest.json"):
        assert _status(_get(path)[0]) == "200", path


def test_every_other_page_sends_you_to_sign_in_and_back(signed_out):
    for path, back in (("/", "/"), ("/queue", "/queue"), ("/me", "/me"),
                       ("/settings/users?x=1", "/settings/users%3Fx%3D1")):
        head, body = _get(path)
        assert _status(head) == "302" and f"Location: /login?next={back}" in head, (path, head)
        assert b"<title>" not in body


def test_paths_that_only_look_like_the_open_ones_stay_closed(signed_out):
    for path in ("/loginx", "/login/../me", "/_app/../me.html", "/_app/env.js/../../me.html"):
        _, body = _get(path)
        assert b"<title>me</title>" not in body and b"<title>new</title>" not in body, path


def test_the_api_still_answers_401_signed_out(signed_out):
    assert _status(_get("/api/queue", accept="application/json")[0]) == "401"


def test_the_request_page_stays_open(signed_out):
    head, _ = _get("/ask")
    assert _status(head) != "302"


# ── changelog.json: the version, and the footer's "what's new" ───────────────

def test_the_changelog_is_served_from_the_file_the_server_reads_the_version_from(build, tmp_path, monkeypatch):
    import persistence
    f = tmp_path / "changelog.json"
    f.write_text('[{"version": "9.9.9", "date": "2030-01-01", "changes": []}]')
    monkeypatch.setattr(persistence, "CHANGELOG_FILE", f)
    head, body = _get("/changelog.json?v=1")
    assert _status(head) == "200" and "application/json" in head and "no-cache" in head
    assert body == f.read_bytes()
    assert persistence.current_version() == "9.9.9"


def test_the_changelog_is_served_without_a_web_build_too(tmp_path, monkeypatch):
    import persistence
    monkeypatch.setattr(http_common, "WEB_BUILD_DIR", tmp_path / "nothing-built")
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: True)
    monkeypatch.setattr(http_handler, "proxy_spoolman_enabled", lambda: False)
    f = tmp_path / "changelog.json"
    f.write_text('[{"version": "9.9.9"}]')
    monkeypatch.setattr(persistence, "CHANGELOG_FILE", f)
    head, body = _get("/changelog.json")
    assert _status(head) == "200" and body == f.read_bytes()


def test_a_signed_out_browser_does_not_get_the_changelog(build, monkeypatch):
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: False)
    monkeypatch.setattr(http_handler, "_auth_ok", lambda handler: False)
    head, _ = _get("/changelog.json")
    assert _status(head) == "302" and "/login" in head


def test_the_version_file_lives_at_the_repo_root():
    """Release tooling (docker.yml, the smoke test, install-web.sh) reads it
    from here, so it does not depend on which frontend is shipped."""
    import persistence
    root = http_handler.Path(http_handler.__file__).parent
    assert (root / "changelog.json") == persistence.CHANGELOG_FILE
    assert persistence.CHANGELOG_FILE.is_file()
