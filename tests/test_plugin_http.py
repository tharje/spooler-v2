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
import state
import users
from plugins import data as plugin_data
from plugins import host as host_mod
from plugins import ui as ui_mod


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

    status, _ = _call("GET", "/api/plugins/example/settings", login["kid"])
    assert status == 403
    status, _ = _call("PATCH", "/api/plugins/example/settings", login["kid"],
                      {"values": {"url": "https://example.com"}})
    assert status == 403
    status, _ = _call("POST", "/api/plugins/example/actions/test", login["kid"], {})
    assert status == 403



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
    # A handler exception comes back as {"ok": false, ...} for that click,
    # not as a misleading 404 and without disabling the plugin.
    status, data_err = _call("POST", "/api/plugins/example/actions/test", login["boss"],
                             {"values": {"token": "explode"}})
    assert status == 200 and data_err["ok"] is False and "internal bug" in data_err["message"]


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


UI_MANIFEST = """
[[ui]]
slot = "nav.page"
label = "Dryer"
icon = "thermometer"
permission = "view"

[[ui]]
slot = "printer.card.actions"
action = "power_off"
label = "Power off"
when = "idle"
permission = "printer.control"
"""


class FakePrinter:
    def __init__(self, printer_id="p1", printer_state="idle", connected=True):
        self.id = printer_id
        self.name = f"Printer {printer_id}"
        self.ip = "10.0.0.2"
        self.access_code = "12345678"
        self.mainboard_id = "board-1"
        self.attrs = {}
        self.capabilities = frozenset({"printer.layer"})
        self._state = printer_state
        self._connected = connected

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": self._state,
                "connected": self._connected}


def _make_ui_plugin(tmp_path, entry=None, with_refused=False):
    root = persistence.DATA_DIR / "plugins"
    if with_refused:
        bad = root / "broken"
        bad.mkdir(parents=True)
        (bad / "plugin.toml").write_text('id = "broken"\nname = "Broken"\n')
    d = root / "example"
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(
        'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        'entry = "plugin.py"\n' + textwrap.dedent(UI_MANIFEST))
    (d / "plugin.py").write_text(textwrap.dedent(entry or """
        seen = []
        def on_power(payload):
            seen.append(("power_off", payload))
            return {"ok": True, "message": "done"}
        def on_page(payload):
            seen.append(("page_action", payload))
        def on_print(payload):
            seen.append(("print_action", payload))
        def setup(core):
            global c, seen
            c = core
            core.on("action:power_off", on_power)
            core.on("action:page_action", on_page)
            core.on("action:print_action", on_print)
            core.ui.set("printer.card.status", "p1", {
                "permission": "view",
                "components": [{"component": "text", "data": {"text": "Drying"}}]})
            core.ui.set("nav.page", "main", {
                "permission": "view",
                "components": [{"component": "button", "data": {
                    "label": "Refresh", "action": "page_action"}}]})
            core.ui.set("print.page.section", "print-1", {
                "permission": "view",
                "components": [{"component": "button", "data": {
                    "label": "Open", "action": "print_action"}}]})
    """))
    h = host_mod.PluginHost(root, long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    return h


def test_ui_endpoint_needs_login_and_filters_by_user_and_printer(tmp_path, use_temp_host, login,
                                                                  monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    state.printers["p2"] = FakePrinter("p2")
    h = use_temp_host(_make_ui_plugin(tmp_path))
    users.create_user("viewer", "secret1", "viewer", printers=["p1"])
    viewer = auth._create_session("viewer")
    monkeypatch.setattr(host_mod.prints, "get",
                        lambda print_id: {"id": "print-1", "printer_id": "p2"})

    status, _ = _call("GET", "/api/ui")
    assert status == 401

    # Operator (printer.control) sees the card action, nav page, status and print button.
    status, data = _call("GET", "/api/ui", login["kid"])
    assert status == 200 and data["contract"] == 1
    slots = {i["slot"] for i in data["slots"]}
    assert {ui_mod.SLOTS[1], ui_mod.SLOTS[2], ui_mod.SLOTS[3]} <= slots
    card = next(i for i in data["slots"] if i["slot"] == ui_mod.CARD_ACTIONS)
    assert card["key"] == "p1" and card["components"][0]["data"]["action"] == "power_off"

    # Viewer only has `view` and only sees p1: no card action, no p1 status (p1 is visible),
    # and the print-page section on p2's print is hidden.
    status, data = _call("GET", "/api/ui", viewer)
    assert status == 200
    assert not any(i["slot"] == ui_mod.CARD_ACTIONS for i in data["slots"])
    assert not any(i["slot"] == ui_mod.PRINT_SECTION for i in data["slots"])
    assert any(i["slot"] == ui_mod.CARD_STATUS and i["key"] == "p1" for i in data["slots"])
    nav = next(i for i in data["slots"] if i["slot"] == ui_mod.NAV_PAGE)
    assert nav["label"] == "Dryer" and nav["components"][0]["data"]["action"] == "page_action"

    # A disabled plugin contributes nothing.
    asyncio.run(h.disable("example"))
    status, data = _call("GET", "/api/ui", login["kid"])
    assert status == 200 and data["slots"] == []


def test_plugin_list_needs_settings_manage_and_includes_plugins_without_settings(
        tmp_path, use_temp_host, login):
    use_temp_host(_make_ui_plugin(tmp_path, with_refused=True))

    status, _ = _call("GET", "/api/plugins", login["kid"])
    assert status == 403
    status, data = _call("GET", "/api/plugins", login["boss"])
    assert status == 200
    assert [p["id"] for p in data["plugins"]] == ["example"]
    plugin = data["plugins"][0]
    assert plugin["state"] == "started" and plugin["schema"] is None
    assert "fields" in plugin and "actions" in plugin
    assert data["refused"][0]["directory"] == "broken"
    assert data["refused"][0]["state"] == "refused" and "error" in data["refused"][0]


def test_card_ui_action_checks_item_permission_visibility_and_when(
        tmp_path, use_temp_host, login):
    state.printers["p1"] = FakePrinter("p1", printer_state="idle")
    state.printers["p2"] = FakePrinter("p2")
    h = use_temp_host(_make_ui_plugin(tmp_path))
    users.create_user("viewer", "secret1", "viewer", printers=["p1", "p2"])
    users.create_user("worker", "secret1", "operator", printers=["p2"])
    viewer = auth._create_session("viewer")
    worker = auth._create_session("worker")
    seen = h.plugins["example"].module.seen

    # Operator has printer.control but not settings.manage: a card action is allowed.
    status, result = _call("POST", "/api/plugins/example/actions/power_off", login["kid"],
                           {"printer_id": "p1"})
    assert status == 200 and result == {"ok": True, "message": "done"}
    assert seen[-1] == ("power_off", {"printer_id": "p1"})

    # The viewer lacks printer.control (403); a worker who cannot see p1 gets 404.
    status, data = _call("POST", "/api/plugins/example/actions/power_off", viewer,
                         {"printer_id": "p1"})
    assert status == 403 and data["need"] == "printer.control"
    status, _ = _call("POST", "/api/plugins/example/actions/power_off", worker,
                      {"printer_id": "p1"})
    assert status == 404
    assert seen[-1] == ("power_off", {"printer_id": "p1"})

    # `when = idle`: while printing the action is refused as a result, not a 500.
    state.printers["p1"] = FakePrinter("p1", printer_state="printing")
    status, result = _call("POST", "/api/plugins/example/actions/power_off", login["kid"],
                           {"printer_id": "p1"})
    assert status == 200 and result["ok"] is False and "idle" in result["message"]
    assert len(seen) == 1


def test_live_button_actions_resolve_permission_and_context(tmp_path, use_temp_host, login,
                                                            monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    h = use_temp_host(_make_ui_plugin(tmp_path))
    users.create_user("viewer", "secret1", "viewer", printers=["p1"])
    viewer = auth._create_session("viewer")
    seen = h.plugins["example"].module.seen
    monkeypatch.setattr(host_mod.prints, "get",
                        lambda print_id: {"id": "print-1", "printer_id": "p1"}
                        if print_id == "print-1" else None)

    # Unprivileged callers cannot tell a missing plugin or action from a refusal.
    status, data = _call("POST", "/api/plugins/missing/actions/test", login["kid"], {})
    assert status == 403 and data["need"] == "settings.manage"
    status, data = _call("POST", "/api/plugins/example/actions/missing", login["kid"], {})
    assert status == 403 and data["need"] == "settings.manage"

    # A print on a printer this user cannot see is refused without running the action.
    users.create_user("worker", "secret1", "operator", printers=["p2"])
    worker = auth._create_session("worker")
    status, _ = _call("POST", "/api/plugins/example/actions/print_action", worker,
                      {"print_id": "print-1"})
    assert status == 404
    assert ("print_action", {"print_id": "print-1"}) not in seen

    # A nav.page button uses the item's permission (view), not settings.manage.
    status, result = _call("POST", "/api/plugins/example/actions/page_action", viewer, {})
    assert status == 200 and result == {"ok": True, "message": ""}
    assert seen[-1] == ("page_action", {})

    # A print-page button requires the print id and that the print is visible.
    status, result = _call("POST", "/api/plugins/example/actions/print_action", viewer,
                           {"print_id": "print-1"})
    assert status == 200 and seen[-1] == ("print_action", {"print_id": "print-1"})
    status, _ = _call("POST", "/api/plugins/example/actions/print_action", viewer,
                      {"print_id": "missing"})
    assert status == 400
    status, _ = _call("POST", "/api/plugins/example/actions/print_action", viewer, {})
    assert status == 400
    status, _ = _call("POST", "/api/plugins/example/actions/page_action", viewer,
                      {"printer_id": "p1"})
    assert status == 400
