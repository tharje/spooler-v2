"""buttons.py — admin-defined webhook buttons: validation, storage, firing."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import buttons
import control


# ── Loopback HTTP server: records what Spooler sent, never touches network ──
class _Recorder(BaseHTTPRequestHandler):
    last = None
    response = (200, b'{"ok":true}')

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        _Recorder.last = {
            "method": self.command, "path": self.path,
            "body": self.rfile.read(length).decode() if length else None,
            "content_type": self.headers.get("Content-Type"),
            "authorization": self.headers.get("Authorization"),
        }
        status, payload = _Recorder.response
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _handle

    def log_message(self, *a):   # silence request logging
        pass


class _StatePrinter:
    """Minimal fake of what control.display_state() needs."""

    def __init__(self, pid="p1", status_code=0, connected=True):
        self.id, self.name, self.connected = pid, f"Printer {pid}", connected
        self._code = status_code

    def _decoded_printinfo(self):
        return {"Status": self._code}

    def _is_busy_between_prints(self):
        return False


@pytest.fixture()
def loopback():
    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/webhook/x"
    server.shutdown()
    _Recorder.last = None
    _Recorder.response = (200, b'{"ok":true}')


class TestFiring:
    def test_fire_posts_body_to_loopback(self, loopback):
        b = buttons.add_button("Power", loopback, body='{"plug":"on"}')
        printer = _StatePrinter()
        res = buttons.fire_button(b, printer, user="ralf")
        assert res["ok"] is True and res["status"] == 200
        assert _Recorder.last["method"] == "POST"
        assert _Recorder.last["body"] == '{"plug":"on"}'
        assert _Recorder.last["content_type"] == "application/json"

    def test_fire_get_has_no_body(self, loopback):
        b = buttons.add_button("Ping", loopback, method="GET")
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["ok"] is True
        assert _Recorder.last["method"] == "GET"
        assert _Recorder.last["body"] is None

    def test_fire_http_error_is_reported_not_raised(self, loopback):
        _Recorder.response = (500, b"boom")
        b = buttons.add_button("X", loopback)
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["ok"] is False and res["status"] == 500

    def test_fire_error_never_echoes_the_url(self):
        b = {"id": "x", "label": "X", "confirm": False, "method": "POST", "body": None,
             "when": "any", "placement": None,
             "url": "http://example.com/x?token=supersecret with space"}
        res = buttons.fire_button(b, None)
        assert res["ok"] is False
        assert "supersecret" not in json.dumps(res)
        entry = control.read_log()[0]
        assert "supersecret" not in json.dumps(entry)

    def test_fire_dead_target_is_reported(self):
        b = buttons.add_button("X", "http://127.0.0.1:1/nope")
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["ok"] is False and "error" in res

    def test_idle_guard_blocks_while_printing(self, loopback):
        b = buttons.add_button("Power", loopback, when="idle", placement="p1")
        printing = _StatePrinter(status_code=2)   # 2 = printing per base.py
        res = buttons.fire_button(b, printing, user="ralf")
        assert res["ok"] is False and "idle" in res["error"].lower()
        assert _Recorder.last is None             # nothing was sent

    def test_any_button_fires_while_printing(self, loopback):
        b = buttons.add_button("Speed", loopback, when="any")
        res = buttons.fire_button(b, _StatePrinter(status_code=2), user="ralf")
        assert res["ok"] is True

    def test_fire_offline_printer_is_fine_for_idle_buttons(self, loopback):
        # powering the plug ON while the printer is off is exactly the use case
        b = buttons.add_button("Power on", loopback, when="idle", placement="p1")
        off = _StatePrinter(connected=False)
        res = buttons.fire_button(b, off, user="ralf")
        assert res["ok"] is True

    # ── power-button state ──────────────────────────────────────────────────

    @pytest.mark.parametrize("body, expected", [
        (b'{"state": "on"}', "on"),
        (b'{"state": "OFF"}', "off"),
        (b'{"POWER": "ON"}', "on"),                       # Tasmota
        (b'{"ison": true}', "on"),                        # Shelly
        (b'{"power": 0}', "off"),
        (b'{"on": false}', "off"),
        (b'{"entity_id": "switch.plug", "state": "on"}', "on"),   # HA REST state
        (b'true', "on"),
        (b'"off"', "off"),
        (b'off', "off"),
        (b'state=on', "on"),
    ])
    def test_power_button_reads_the_state_from_common_response_shapes(self, loopback, body, expected):
        _Recorder.response = (200, body)
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == expected
        assert buttons.get_state(b["id"]) == expected

    def test_power_button_is_optimistic_when_the_response_has_no_state(self, loopback):
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        p = _StatePrinter(connected=True)
        assert buttons.fire_button(b, p, user="ralf")["state"] == "off"   # plug was on
        assert buttons.fire_button(b, p, user="ralf")["state"] == "on"    # flips back

    def test_power_button_optimistically_assumes_on_when_the_printer_is_off(self, loopback):
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        res = buttons.fire_button(b, _StatePrinter(connected=False), user="ralf")
        assert res["state"] == "on"

    def test_unexpected_power_response_falls_back_to_optimistic(self, loopback):
        _Recorder.response = (200, b"<html>not a state</html>")
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        res = buttons.fire_button(b, _StatePrinter(connected=True), user="ralf")
        assert res["state"] == "off"

    def test_failed_power_press_leaves_the_state_alone(self, loopback):
        _Recorder.response = (200, b'{"state": "on"}')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        _Recorder.response = (500, b'{"state": "off"}')
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["ok"] is False and "state" not in res
        assert buttons.get_state(b["id"]) == "on"

    def test_webhook_button_does_not_gain_a_state(self, loopback):
        b = buttons.add_button("Ping", loopback)
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert "state" not in res

    def test_removing_a_power_button_forgets_its_state(self, loopback):
        _Recorder.response = (200, b'{"state": "on"}')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        buttons.remove_button(b["id"])
        assert buttons.get_state(b["id"]) is None

    def test_updating_a_power_button_forgets_its_state(self, loopback):
        _Recorder.response = (200, b'{"state": "on"}')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        buttons.update_button(b["id"], label="Plug")
        assert buttons.get_state(b["id"]) is None

    # ── bearer token (Home Assistant REST API and similar) ──────────────────

    def test_button_token_is_sent_as_a_bearer_header(self, loopback):
        b = buttons.add_button("Power", loopback, token="tok_123")
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert _Recorder.last["authorization"] == "Bearer tok_123"

    def test_button_without_a_token_sends_no_authorization_header(self, loopback):
        b = buttons.add_button("Ping", loopback)
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert _Recorder.last["authorization"] is None

    def test_token_with_a_newline_is_rejected(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "https://example.com/x", token="bad\ntoken")

    def test_empty_token_is_stored_as_none(self):
        b = buttons.add_button("X", "https://example.com/x", token="   ")
        assert b["token"] is None

    # ── Home Assistant's changed-states response ───────────────────────────

    def test_ha_changed_states_array_reports_the_state(self, loopback):
        _Recorder.response = (200, b'[{"entity_id":"switch.plug","state":"on","attributes":{}}]')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1",
                               body='{"entity_id":"switch.plug"}')
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == "on"

    def test_ha_changed_states_prefers_the_requested_entity(self, loopback):
        _Recorder.response = (200, b'[{"entity_id":"light.other","state":"on"},'
                                   b'{"entity_id":"switch.plug","state":"off"}]')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1",
                               body='{"entity_id":"switch.plug"}')
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == "off"

    def test_empty_changed_states_keeps_a_known_state(self, loopback):
        _Recorder.response = (200, b'[{"entity_id":"switch.plug","state":"on"}]')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1",
                               body='{"entity_id":"switch.plug"}')
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        _Recorder.response = (200, b'[]')      # the switch was already on
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == "on"

    def test_return_response_shape_reports_the_state(self, loopback):
        _Recorder.response = (200, b'{"changed_states":[{"entity_id":"switch.plug","state":"off"}],'
                                   b'"service_response":{}}')
        b = buttons.add_button("Power", loopback, kind="power", placement="p1",
                               body='{"entity_id":"switch.plug"}')
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == "off"


class TestAudit:
    def test_global_press_appears_in_a_filtered_log(self, loopback):
        b = buttons.add_button("Global", loopback)
        buttons.fire_button(b, None)
        entries = control.read_log(printer_ids={"p1"}, name_of={"p1": "Workshop"})
        assert any(e["params"].get("button") == "Global" for e in entries)

    def test_press_is_logged_without_the_url(self, loopback):
        secret_url = loopback + "?token=supersecret"
        b = buttons.add_button("Power", secret_url)
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        entry = control.read_log()[0]
        assert entry["action"] == "webhook_button"
        assert entry["user"] == "ralf"
        assert entry["printer_id"] == "p1"
        assert "200" in entry["result"]
        assert "supersecret" not in json.dumps(entry)   # URL never logged

    def test_failed_press_is_logged_too(self):
        b = buttons.add_button("X", "http://127.0.0.1:1/nope")
        buttons.fire_button(b, _StatePrinter(), user="ralf")
        entry = control.read_log()[0]
        assert entry["action"] == "webhook_button"
        assert entry["result"] and "200" not in entry["result"]


# ── WS seam: dispatch through handle_browser_message ────────────────────────
import auth
import features
import state
import users
import ws_handler


class _WS:
    def __init__(self, user):
        self._spooler_user = user
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))


@pytest.fixture()
def ws_env(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("watcher", "secret1", "viewer")
    p = _StatePrinter(pid="a")
    monkeypatch.setattr(state, "printers", {"a": p})
    monkeypatch.setattr(state, "tray_map", {})

    async def nobody(msg):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)
    return p


async def _do(user, **msg):
    ws = _WS(user)
    await ws_handler.handle_browser_message(ws, json.dumps({"printer_id": "a", **msg}))
    return ws


class TestWsPermissions:
    async def test_viewer_cannot_run_a_button(self, ws_env, loopback):
        b = buttons.add_button("X", loopback)
        ws = await _do("watcher", action="run_button", button_id=b["id"])
        assert any("permission" in m.get("message", "") for m in ws.sent)

    async def test_admin_can_run_a_button(self, ws_env, loopback):
        b = buttons.add_button("X", loopback, placement="a")
        ws = await _do("boss", action="run_button", button_id=b["id"])
        result = next(m for m in ws.sent if m.get("type") == "button_result")
        assert result["ok"] is True and result["status"] == 200

    async def test_run_button_returns_and_broadcasts_the_power_state(self, ws_env, loopback, monkeypatch):
        broadcasts = []

        async def capture(msg):
            broadcasts.append(msg)

        monkeypatch.setattr(state, "broadcast_to_browsers", capture)
        _Recorder.response = (200, b'{"state": "off"}')
        b = buttons.add_button("Power", loopback, kind="power", placement="a")
        ws = await _do("boss", action="run_button", button_id=b["id"])
        result = next(m for m in ws.sent if m.get("type") == "button_result")
        assert result["state"] == "off"
        assert {"type": "button_state", "button_id": b["id"], "state": "off"} in broadcasts

    async def test_list_buttons_includes_the_power_state_for_every_client(self, ws_env, loopback):
        _Recorder.response = (200, b'{"state": "on"}')
        b = buttons.add_button("Power", loopback, kind="power", placement="a")
        buttons.fire_button(b, _StatePrinter(pid="a"), user="boss")
        ws = await _do("watcher", action="list_buttons")
        listing = next(m for m in ws.sent if m.get("type") == "buttons")["buttons"]
        entry = next(x for x in listing if x["id"] == b["id"])
        assert entry["state"] == "on" and "url" not in entry

    async def test_token_is_hidden_from_viewers_and_kept_for_admins(self, ws_env, loopback):
        b = buttons.add_button("X", loopback, placement="a", token="tok_123")
        watcher = await _do("watcher", action="list_buttons")
        entry = next(x for x in next(m for m in watcher.sent if m.get("type") == "buttons")["buttons"]
                     if x["id"] == b["id"])
        assert "token" not in entry and "url" not in entry
        admin = await _do("boss", action="list_buttons")
        entry = next(x for x in next(m for m in admin.sent if m.get("type") == "buttons")["buttons"]
                     if x["id"] == b["id"])
        assert entry["token"] == "tok_123"

    async def test_save_button_persists_the_token(self, ws_env):
        ws = await _do("boss", action="save_button", label="Power",
                       url="https://home.example/api/services/switch/toggle",
                       body='{"entity_id":"switch.plug"}', kind="power",
                       placement="a", token="tok_123")
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["token"] == "tok_123"
        assert buttons.get_button(saved["id"])["token"] == "tok_123"

    async def test_unknown_button_is_an_error(self, ws_env):
        ws = await _do("boss", action="run_button", button_id="nope")
        assert any("Unknown button" in m.get("message", "") for m in ws.sent)

    async def test_scoped_button_refuses_other_printer(self, ws_env, loopback):
        b = buttons.add_button("X", loopback, placement="other")
        ws = await _do("boss", action="run_button", button_id=b["id"], printer_id="a")
        assert any("not for this printer" in m.get("message", "") for m in ws.sent)

    async def test_global_button_cannot_be_fired_with_a_printer(self, ws_env, loopback):
        b = buttons.add_button("Global", loopback)
        ws = await _do("boss", action="run_button", button_id=b["id"], printer_id="a")
        assert any("menu" in m.get("message", "") for m in ws.sent)

    async def test_card_button_cannot_run_from_the_menu(self, ws_env, loopback):
        b = buttons.add_button("X", loopback, placement="a")
        ws = await _do("boss", action="run_button", button_id=b["id"], printer_id=None)
        assert any("for a printer" in m.get("message", "") for m in ws.sent)

    async def test_global_button_runs_from_the_menu(self, ws_env, loopback):
        b = buttons.add_button("X", loopback, placement=None)
        ws = await _do("boss", action="run_button", button_id=b["id"], printer_id=None)
        result = next(m for m in ws.sent if m.get("type") == "button_result")
        assert result["ok"] is True and result["status"] == 200

    async def test_feature_off_refuses_firing(self, ws_env, monkeypatch, loopback):
        b = buttons.add_button("X", loopback)
        monkeypatch.setattr(features, "is_enabled", lambda key: False)
        ws = await _do("boss", action="run_button", button_id=b["id"])
        assert any("turned off" in m.get("message", "") for m in ws.sent)

class TestWsConfig:
    async def test_viewer_sees_buttons_without_their_urls(self, ws_env, loopback):
        buttons.add_button("Power", loopback + "?token=secret")
        ws = await _do("watcher", action="list_buttons")
        listing = next(m for m in ws.sent if m.get("type") == "buttons")["buttons"]
        assert listing[0]["label"] == "Power"
        assert "token=secret" not in json.dumps(ws.sent)
        assert "url" not in listing[0]

    async def test_admin_sees_full_buttons(self, ws_env, loopback):
        buttons.add_button("Power", loopback + "?token=secret")
        ws = await _do("boss", action="list_buttons")
        listing = next(m for m in ws.sent if m.get("type") == "buttons")["buttons"]
        assert listing[0]["url"].endswith("token=secret")

    async def test_save_button_needs_settings_manage(self, ws_env, loopback):
        ws = await _do("watcher", action="save_button", label="X", url=loopback)
        assert any("permission" in m.get("message", "") for m in ws.sent)

    async def test_admin_can_save_and_invalid_save_reports_valueerror(self, ws_env):
        ws = await _do("boss", action="save_button", label="Ok", url="http://example.com/h")
        assert any(m.get("type") == "buttons_saved" for m in ws.sent)
        ws = await _do("boss", action="save_button", label="Bad", url="ftp://nope")
        assert any("URL must be" in m.get("message", "") for m in ws.sent)

    async def test_save_button_persists_the_power_kind(self, ws_env, loopback):
        ws = await _do("boss", action="save_button", label="Power", url=loopback,
                       kind="power", placement="a")
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["kind"] == "power" and saved["placement"] == "a"

    async def test_save_button_persists_the_chosen_placement(self, ws_env, loopback):
        """The editor sends one placement; the saved button must keep it
        (regression for a stale dev server that ignored the field and always
        saved the global placement)."""
        ws = await _do("boss", action="save_button", label="Power", url=loopback, placement="a")
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["placement"] == "a"
        assert buttons.get_button(saved["id"])["placement"] == "a"
        # switching back to the menu is explicit too
        await _do("boss", action="save_button", id=saved["id"], label="Power",
                  url=loopback, placement=None)
        assert buttons.get_button(saved["id"])["placement"] is None

    async def test_save_adds_when_no_id_updates_with_id(self, ws_env, loopback):
        b = buttons.add_button("Old", loopback)
        ws = await _do("boss", action="save_button", id=b["id"], label="New", url=loopback)
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["id"] == b["id"] and saved["label"] == "New"
        assert buttons.get_button(b["id"])["label"] == "New"

    async def test_save_with_unknown_id_is_an_error(self, ws_env, loopback):
        ws = await _do("boss", action="save_button", id="nope", label="X", url=loopback)
        assert any("Unknown button" in m.get("message", "") for m in ws.sent)

    async def test_save_rejects_an_unknown_printer_placement(self, ws_env, loopback):
        ws = await _do("boss", action="save_button", label="X", url=loopback, placement="nope")
        assert any("Unknown printer" in m.get("message", "") for m in ws.sent)

    async def test_list_buttons_hides_a_placement_the_user_cannot_see(self, ws_env, monkeypatch, loopback):
        buttons.add_button("Mine", loopback, placement="a")
        buttons.add_button("Theirs", loopback, placement="b")
        monkeypatch.setattr(ws_handler, "_ws_can_see", lambda ws, pid: pid == "a")
        ws = await _do("watcher", action="list_buttons")
        listing = next(m for m in ws.sent if m.get("type") == "buttons")["buttons"]
        assert [b["label"] for b in listing] == ["Mine"]

    async def test_delete_button(self, ws_env, loopback):
        b = buttons.add_button("X", loopback)
        ws = await _do("boss", action="delete_button", button_id=b["id"])
        assert buttons.get_button(b["id"]) is None
        assert any(m.get("type") == "info" and m.get("message") == "Button removed" for m in ws.sent)

    async def test_save_broadcast_carries_no_button_details(self, ws_env, monkeypatch, loopback):
        """A save must tell other browsers to refresh, not hand them the button:
        the broadcast reaches every client, including ones without
        settings.manage, and webhook URLs can carry tokens."""
        seen = []

        async def record(msg):
            seen.append(msg)
        monkeypatch.setattr(state, "broadcast_to_browsers", record)
        await _do("boss", action="save_button", label="Power", url=loopback + "?token=secret")
        assert seen == [{"type": "buttons_changed"}]
        assert "token=secret" not in json.dumps(seen)


class TestValidation:
    def test_add_button_stores_and_lists(self):
        buttons.add_button("Power printer", "http://ha.local:8123/api/webhook/abc123")
        got = buttons.list_buttons()
        assert len(got) == 1
        assert got[0]["label"] == "Power printer"
        assert got[0]["method"] == "POST"
        assert got[0]["when"] == "any"
        assert got[0]["placement"] is None

    def test_add_button_assigns_stable_ids(self):
        a = buttons.add_button("One", "http://example.com/a")
        b = buttons.add_button("Two", "http://example.com/b")
        assert a["id"] and b["id"] and a["id"] != b["id"]

    def test_power_button_requires_a_printer(self):
        with pytest.raises(ValueError):
            buttons.add_button("Power", "http://example.com/x", kind="power")

    def test_one_power_button_per_printer(self):
        buttons.add_button("Power", "http://example.com/x", kind="power", placement="a")
        with pytest.raises(ValueError):
            buttons.add_button("Second", "http://example.com/x", kind="power", placement="a")
        buttons.add_button("Other", "http://example.com/x", kind="power", placement="b")

    def test_power_button_does_not_count_toward_the_webhook_cap(self):
        buttons.add_button("Power", "http://example.com/x", kind="power", placement="a")
        for i in range(buttons.MAX_BUTTONS_PER_PRINTER):
            buttons.add_button(f"P{i}", "http://example.com/x", placement="a")
        with pytest.raises(ValueError):
            buttons.add_button("Overflow", "http://example.com/x", placement="a")

    def test_default_kind_is_webhook(self):
        assert buttons.add_button("X", "http://example.com/x")["kind"] == "webhook"

    def test_add_button_rejects_a_url_with_spaces(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/a b")

    @pytest.mark.parametrize("url", [
        "ftp://example.com/x",           # wrong scheme
        "not a url",
        "",                              # empty
        "file:///etc/passwd",            # local scheme
        "https://" + "x" * 600,          # too long
    ])
    def test_add_button_rejects_bad_url(self, url):
        with pytest.raises(ValueError):
            buttons.add_button("X", url)

    def test_add_button_accepts_https(self):
        b = buttons.add_button("X", "https://example.com/hook")
        assert b["url"].startswith("https://")

    def test_add_button_rejects_bad_label(self):
        for label in ("", "   ", "x" * 41, None):
            with pytest.raises(ValueError):
                buttons.add_button(label, "http://example.com/x")

    def test_add_button_rejects_bad_method(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", method="DELETE")

    def test_add_button_get_rejects_body(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", method="GET", body='{"a":1}')

    def test_add_button_accepts_a_json_body(self):
        b = buttons.add_button("X", "http://example.com/x", body='{"on": true}')
        assert b["body"] == '{"on": true}'

    def test_add_button_rejects_an_invalid_json_body(self):
        """The body is sent with Content-Type: application/json, so invalid
        JSON makes the receiver (Home Assistant's webhook trigger) error out."""
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", body="Le post!")

    def test_add_button_rejects_bad_when(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", when="sometimes")

    def test_global_button_rejects_the_idle_guard(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", when="idle", placement=None)

    def test_add_button_rejects_more_than_one_placement(self):
        """A button has exactly one placement: the menu or one printer's card."""
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", placement=["a", "b"])

    def test_add_button_rejects_an_empty_placement_value(self):
        with pytest.raises(ValueError):
            buttons.add_button("X", "http://example.com/x", placement="")

    def test_button_count_is_capped(self):
        for i in range(buttons.MAX_GLOBAL_BUTTONS):
            buttons.add_button(f"G{i}", "http://example.com/x")
        with pytest.raises(ValueError):
            buttons.add_button("Overflow", "http://example.com/x")

    def test_buttons_per_printer_are_capped_at_three(self):
        for i in range(buttons.MAX_BUTTONS_PER_PRINTER):
            buttons.add_button(f"P{i}", "http://example.com/x", placement="a")
        with pytest.raises(ValueError):
            buttons.add_button("Overflow", "http://example.com/x", placement="a")
        # another printer has its own allowance
        buttons.add_button("Other", "http://example.com/x", placement="b")

    def test_moving_a_button_to_a_full_placement_is_refused(self):
        for i in range(buttons.MAX_BUTTONS_PER_PRINTER):
            buttons.add_button(f"P{i}", "http://example.com/x", placement="a")
        g = buttons.add_button("Global", "http://example.com/x")
        with pytest.raises(ValueError):
            buttons.update_button(g["id"], placement="a")
        assert buttons.get_button(g["id"])["placement"] is None    # unchanged

    def test_updating_a_button_in_place_does_not_count_against_itself(self):
        ids = [buttons.add_button(f"P{i}", "http://example.com/x", placement="a")["id"]
               for i in range(buttons.MAX_BUTTONS_PER_PRINTER)]
        buttons.update_button(ids[0], label="Renamed")
        assert buttons.get_button(ids[0])["label"] == "Renamed"

    def test_update_and_remove(self):
        b = buttons.add_button("Old", "http://example.com/x", placement="a")
        buttons.update_button(b["id"], label="New", when="idle")
        got = buttons.list_buttons()[0]
        assert got["label"] == "New" and got["when"] == "idle"
        assert buttons.remove_button(b["id"]) is True
        assert buttons.list_buttons() == []
        assert buttons.remove_button("nope") is False

    def test_update_rejects_bad_values_too(self):
        b = buttons.add_button("X", "http://example.com/x")
        with pytest.raises(ValueError):
            buttons.update_button(b["id"], url="ftp://nope")

    def test_persisted_across_reload(self, tmp_path):
        # storage goes through BUTTONS_FILE, which conftest redirects per test
        buttons.add_button("Durable", "http://example.com/x")
        again = buttons.list_buttons()
        assert again and again[0]["label"] == "Durable"
