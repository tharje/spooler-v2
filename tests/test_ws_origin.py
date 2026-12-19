"""ws_handler.browser_handler: a browser WebSocket from another site is refused.

Browsers always send Origin on a WebSocket handshake and a page cannot change it,
so a page on another site can't open Spooler's socket and drive the printers
(with login off, nothing else would stop it). Clients that send no Origin are
not browsers and are let in as before."""

import pytest

import state
import ws_handler


class FakeSocket:
    def __init__(self, headers):
        self.request_headers = {k.lower(): v for k, v in headers.items()}
        self.closed = None
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


@pytest.fixture(autouse=True)
def login_off(monkeypatch):
    # Login off: the case where nothing but the Origin stands between a page and the printers.
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    monkeypatch.setattr(state, "printers", {})
    monkeypatch.delenv("WS_ALLOWED_ORIGINS", raising=False)


async def _connect(headers):
    ws = FakeSocket(headers)
    await ws_handler.browser_handler(ws)
    return ws


async def test_a_page_on_another_site_is_refused():
    ws = await _connect({"Host": "spooler.local:8080", "Origin": "https://evil.example"})
    assert ws.closed is not None and ws.closed[0] == 1008 and "origin" in ws.closed[1].lower()
    assert ws.sent == []


async def test_spoolers_own_page_is_let_in():
    ws = await _connect({"Host": "spooler.local:8080", "Origin": "http://spooler.local:8080"})
    assert ws.closed is None and ws.sent


async def test_the_page_on_spoolers_http_port_may_use_the_old_websocket_port():
    ws = await _connect({"Host": "192.168.1.20:8765", "Origin": "http://192.168.1.20:8080"})
    assert ws.closed is None and ws.sent


async def test_a_client_without_origin_is_not_a_browser_and_is_let_in():
    ws = await _connect({"Host": "spooler.local:8765"})
    assert ws.closed is None and ws.sent


async def test_behind_a_proxy_that_rewrites_host_the_forwarded_host_counts():
    ws = await _connect({"Host": "127.0.0.1:8080", "X-Forwarded-Host": "spooler.example.com",
                         "Origin": "https://spooler.example.com"})
    assert ws.closed is None and ws.sent


async def test_an_origin_listed_in_ws_allowed_origins_is_let_in(monkeypatch):
    monkeypatch.setenv("WS_ALLOWED_ORIGINS", "https://dash.example.com, https://other.example")
    ws = await _connect({"Host": "127.0.0.1:8080", "Origin": "https://dash.example.com"})
    assert ws.closed is None and ws.sent
