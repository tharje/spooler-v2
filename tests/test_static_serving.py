"""http_handler.py — index.html must never be cached (it's the only thing that
names which ?v= of each script to load; a stale cached copy of it keeps a
browser/PWA stuck on old JS even after every asset underneath has updated)."""

import asyncio

import httpx
import pytest

import transport


@pytest.fixture(autouse=True)
def _bypass_auth(monkeypatch):
    monkeypatch.setattr(transport, "_auth_ok", lambda handler: True)


def _get(path):
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.get(path, follow_redirects=False)
    r = asyncio.run(go())
    head = f"HTTP/1.1 {r.status_code}\r\n" + "\r\n".join(
        f"{k.title()}: {v}" for k, v in r.headers.items())
    return head, r.content


def test_root_path_serves_index_html_with_no_cache_header():
    head, body = _get("/")
    assert "Cache-Control: no-cache" in head
    assert b"<html" in body.lower() or b"<!doctype" in body.lower()


def test_index_html_path_also_gets_no_cache_header():
    head, _ = _get("/index.html")
    assert "Cache-Control: no-cache" in head


def test_root_path_with_query_string_still_matches():
    head, _ = _get("/?foo=bar")
    assert "Cache-Control: no-cache" in head
