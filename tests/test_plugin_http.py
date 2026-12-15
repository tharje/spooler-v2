"""#144 §7 over HTTP: plugin settings, secrets, test actions and backup toggle."""

import asyncio
import io
import json
import textwrap
import zipfile

import pytest

import auth
import http_handler
import persistence
import users
from plugins import data as plugin_data
from plugins import host as host_mod


SETTINGS = """
[settings]
schema = 1
[[settings.fields]]
key = "url"
type = "url"
label = "URL"
required = true
default = "https://example.com"
[[settings.fields]]
key = "token"
type = "password"
label = "Token"
required = true
[settings.actions.test]
label = "Test"
fields = ["url", "token"]
"""


def _make_plugin(tmp_path, entry=None):
    root = persistence.DATA_DIR / "plugins"
    d = root / "example"
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(
        'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        'entry = "plugin.py"\n' + textwrap.dedent(SETTINGS))
    (d / "plugin.py").write_text(textwrap.dedent(entry or """
        def handler(payload):
            if payload["secrets"].get("token") == "explode":
                raise KeyError("internal bug")
            return {"ok": True, "message": payload["secrets"].get("token", "")}
        def setup(core):
            global c
            c = core
            core.on("action:test", handler)
    """))
    h = host_mod.PluginHost(root, long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    return h


@pytest.fixture(autouse=True)
def use_temp_host(monkeypatch):
    holder = {}

    def install(h):
        holder["h"] = h
        monkeypatch.setattr(host_mod, "host", h)
        return h

    return install


@pytest.fixture
def login(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    yield {"boss": auth._create_session("boss"), "kid": auth._create_session("kid")}
    auth._sessions.clear()


def _call(method, path, cookie=None, body=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = (
        method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1")
    raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Content-Length": str(len(raw))}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("127.0.0.1", 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    _, _, payload = out.partition(b"\r\n\r\n")
    status = int(out.split(b" ")[1]) if out else 0
    try:
        data = json.loads(payload)
    except Exception:
        data = None
    return status, data


def test_plugin_settings_routes_need_settings_manage(tmp_path, use_temp_host, login):
    use_temp_host(_make_plugin(tmp_path))

    status, _ = _call("GET", "/api/plugins", login["kid"])
    assert status == 403
    status, _ = _call("GET", "/api/plugins/example/settings", login["kid"])
    assert status == 403
    status, _ = _call("PATCH", "/api/plugins/example/settings", login["kid"],
                      {"values": {"url": "https://example.com"}})
    assert status == 403
    status, _ = _call("POST", "/api/plugins/example/actions/test", login["kid"], {})
    assert status == 403

    status, data = _call("GET", "/api/plugins", login["boss"])
    assert status == 200
    assert data["plugins"][0] == {
        "id": "example", "name": "Example", "version": "1.0.0", "state": "started",
        "error": None, "has_settings": True,
    }
    assert "directory" not in data["plugins"][0]


def test_settings_view_and_patch_never_show_secret_values(tmp_path, use_temp_host, login):
    use_temp_host(_make_plugin(tmp_path))

    status, view = _call("GET", "/api/plugins/example/settings", login["boss"])
    assert status == 200
    assert view["id"] == "example" and view["state"] == "started"
    assert [f["key"] for f in view["fields"]] == ["url", "token"]
    token = next(f for f in view["fields"] if f["key"] == "token")
    assert token["set"] is False and "value" not in token

    status, data = _call("PATCH", "/api/plugins/example/settings", login["boss"],
                         {"values": {"url": "https://other.example", "token": "s3cret-value"}})
    assert status == 200 and data["ok"] is True
    assert set(data["changed"]) == {"url", "token"}
    assert "s3cret-value" not in json.dumps(data)
    assert data["settings"]["fields"][0]["value"] == "https://other.example"
    assert data["settings"]["fields"][1]["set"] is True

    # blank secret = unchanged; clear removes it
    status, data = _call("PATCH", "/api/plugins/example/settings", login["boss"],
                         {"values": {"token": ""}})
    assert status == 200 and data["settings"]["fields"][1]["set"] is True
    status, data = _call("PATCH", "/api/plugins/example/settings", login["boss"],
                         {"clear": ["token"]})
    assert status == 200 and data["settings"]["fields"][1]["set"] is False

    status, data = _call("PATCH", "/api/plugins/example/settings", login["boss"],
                         {"values": {"url": "ftp://nope.example"}})
    assert status == 400 and "http:// or https://" in data["error"]
    status, data = _call("PATCH", "/api/plugins/example/settings", login["boss"],
                         {"values": {"nope": 1}})
    assert status == 400 and "no setting" in data["error"]
    status, data = _call("PATCH", "/api/plugins/missing/settings", login["boss"],
                         {"values": {}})
    assert status == 404
    status, data = _call("GET", "/api/plugins/missing/settings", login["boss"])
    assert status == 404


def test_the_action_route_returns_the_handler_result_and_uses_typed_or_saved_secrets(
        tmp_path, use_temp_host, login):
    h = use_temp_host(_make_plugin(tmp_path))
    data = plugin_data.PluginData("example", h.plugins["example"].manifest.settings)
    data.set_secret("token", "saved-token")

    status, result = _call("POST", "/api/plugins/example/actions/test", login["boss"], {})
    assert status == 200 and result == {"ok": True, "message": "saved-token"}

    status, result = _call("POST", "/api/plugins/example/actions/test", login["boss"],
                           {"values": {"url": "https://new.example", "token": "typed-token"}})
    assert status == 200 and result == {"ok": True, "message": "typed-token"}
    assert data.secret("token") == "saved-token"
    # The handler may echo what it was given; the persisted setting never has it.
    assert "typed-token" not in json.dumps(
        _call("GET", "/api/plugins/example/settings", login["boss"])[1])

    status, data_err = _call("POST", "/api/plugins/example/actions/missing", login["boss"], {})
    assert status == 400 and "no action" in data_err["error"]
    status, data_err = _call("POST", "/api/plugins/missing/actions/test", login["boss"], {})
    assert status == 404
    # An internal KeyError inside a handler is a 500, not a misleading 404.
    status, data_err = _call("POST", "/api/plugins/example/actions/test", login["boss"],
                             {"values": {"token": "explode"}})
    assert status == 500 and "internal bug" in data_err["error"]


def test_backup_download_honours_the_include_plugin_secrets_flag(tmp_path, use_temp_host):
    h = use_temp_host(_make_plugin(tmp_path))
    data = plugin_data.PluginData("example", h.plugins["example"].manifest.settings)
    data.set_secret("token", "s3cret-value")

    def download(query):
        h2 = object.__new__(http_handler.SPHandler)
        h2.command, h2.path, h2.request_version = "GET", f"/api/backup?{query}", "HTTP/1.1"
        h2.requestline = f"GET /api/backup?{query} HTTP/1.1"
        h2.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})({})
        h2.client_address = ("127.0.0.1", 1234)
        h2.rfile, h2.wfile = io.BytesIO(), io.BytesIO()
        h2.server = type("S", (), {})()
        h2._handle_backup_download()
        out = h2.wfile.getvalue()
        head, _, body = out.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.0 200") or head.startswith(b"HTTP/1.1 200")
        return zipfile.ZipFile(io.BytesIO(body))

    with download("include_secrets=1&include_plugin_secrets=0") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["includes_plugin_secrets"] is False
        assert "instance.key" not in zf.namelist()
        assert "plugin-data/example/secrets.json" in zf.namelist()
    with download("include_secrets=1&include_plugin_secrets=1") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["includes_plugin_secrets"] is True
        assert "instance.key" in zf.namelist()
