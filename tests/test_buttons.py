"""buttons.py — admin-defined webhook buttons: validation, storage, firing."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import buttons
import power
import control
from fake_vendor import serve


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

    @pytest.mark.parametrize("status_code", [1, 2, 5, 6, 7])
    def test_a_power_button_refuses_to_cut_power_while_the_printer_is_busy(self, loopback, status_code):
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        res = buttons.fire_button(b, _StatePrinter(status_code=status_code), user="ralf")
        assert res["ok"] is False and "stop the print" in res["error"].lower()
        assert _Recorder.last is None

    def test_a_power_button_refuses_while_a_vendor_switch_is_busy(self, monkeypatch):
        called = []
        monkeypatch.setattr(buttons.power_vendors, "toggle",
                            lambda *a, **k: called.append(1) or {"state": "off", "status": 200})
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="home_assistant", base_url="http://ha.example.com:8123",
                               target="switch.plug", token="tok")
        res = buttons.fire_button(b, _StatePrinter(status_code=2), user="ralf")
        assert res["ok"] is False and "stop the print" in res["error"].lower()
        assert called == []

    def test_a_power_button_still_works_while_the_printer_is_offline(self, loopback):
        # Switching the plug on after Spooler or the printer went offline is the point.
        b = buttons.add_button("Power", loopback, kind="power", placement="p1")
        res = buttons.fire_button(b, _StatePrinter(connected=False), user="ralf")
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

    async def test_list_buttons_gives_viewers_the_auto_off_setting(self, ws_env):
        b = buttons.add_button("Plug", None, kind="power", placement="a",
                               vendor="home_assistant", base_url="http://ha.example.com:8123",
                               target="switch.plug", token="tok", auto_off=True,
                               auto_off_delay_min=8)
        ws = await _do("watcher", action="list_buttons")
        entry = next(x for x in next(m for m in ws.sent if m.get("type") == "buttons")["buttons"]
                     if x["id"] == b["id"])
        assert entry["auto_off"] is True and entry["auto_off_delay_min"] == 8
        assert "base_url" not in entry and "token" not in entry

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


# ── Vendor power buttons: Home Assistant / Shelly behind the same button ─────

class TestVendorButtons:
    def _ha(self, **kw):
        return buttons.add_button(
            "Plug", None, kind="power", placement="p1", vendor="home_assistant",
            base_url="http://ha.example.com:8123/", target="switch.plug", token="tok", **kw)

    def test_a_vendor_button_stores_the_vendor_fields_not_a_url(self):
        b = self._ha()
        assert b["vendor"] == "home_assistant"
        assert b["base_url"] == "http://ha.example.com:8123"      # trailing slash dropped
        assert b["target"] == "switch.plug"
        assert b["url"] is None and b["method"] is None and b["body"] is None

    def test_a_custom_button_records_its_vendor_too(self):
        b = buttons.add_button("Hook", "http://example.com/x")
        assert b["vendor"] == "custom"

    def test_a_vendor_button_needs_a_base_url_and_a_target(self):
        with pytest.raises(ValueError):
            buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen2", target="0")
        with pytest.raises(ValueError):
            buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen2", base_url="http://plug.example.com")

    def test_an_unknown_vendor_is_refused(self):
        with pytest.raises(ValueError):
            buttons.add_button("Plug", None, kind="power", placement="p1", vendor="tasmota",
                               base_url="http://plug.example.com", target="0")

    def test_a_vendor_switch_must_be_a_power_button(self):
        with pytest.raises(ValueError):
            buttons.add_button("Hook", None, kind="webhook", vendor="shelly_gen2",
                               base_url="http://plug.example.com", target="0")

    def test_a_custom_power_button_still_needs_a_url(self):
        with pytest.raises(ValueError):
            buttons.add_button("Plug", None, kind="power", placement="p1")

    def test_switching_to_a_shelly_drops_the_old_bearer_token(self):
        """Converted from Home Assistant: the token is dead weight and a
        secret, so it must not survive in the file or the admin payload."""
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen1", base_url="http://plug.example.com",
                               target="0", token="ha-long-lived-token")
        assert b["token"] is None
        assert buttons.get_button(b["id"])["token"] is None

    def test_a_home_assistant_button_keeps_its_token(self):
        b = self._ha()
        assert b["token"] == "tok"

    def test_switching_an_existing_button_to_a_shelly_drops_the_token(self):
        b = self._ha()
        got = buttons.update_button(b["id"], vendor="shelly_gen2",
                                    base_url="http://plug.example.com", target="0")
        assert got["vendor"] == "shelly_gen2" and got["token"] is None
        assert buttons.get_button(b["id"])["token"] is None

    def test_switching_to_home_assistant_drops_the_shelly_credentials(self):
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen1", base_url="http://plug.example.com",
                               target="0", username="admin", password="pw")
        got = buttons.update_button(b["id"], vendor="home_assistant",
                                    base_url="http://ha.example.com", target="switch.plug",
                                    token="tok")
        assert got["username"] is None and got["password"] is None
        assert got["token"] == "tok"

    def test_a_custom_button_never_keeps_vendor_fields(self):
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen1", base_url="http://plug.example.com",
                               target="0", username="admin", password="pw", token="t")
        got = buttons.update_button(b["id"], vendor="custom",
                                    url="http://example.com/x", method="POST")
        assert got["base_url"] is None and got["target"] is None
        assert got["username"] is None and got["password"] is None

    def test_auto_off_is_stored_with_its_delay(self):
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="home_assistant", base_url="http://ha.example.com",
                               target="switch.plug", token="tok", auto_off=True,
                               auto_off_delay_min=12)
        assert b["auto_off"] is True and b["auto_off_delay_min"] == 12

    def test_auto_off_defaults_to_five_minutes(self):
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="home_assistant", base_url="http://ha.example.com",
                               target="switch.plug", token="tok", auto_off=True)
        assert b["auto_off_delay_min"] == 5

    def test_an_auto_off_delay_out_of_range_is_refused(self):
        for bad in (0, 241, "soon"):
            with pytest.raises(ValueError, match="Auto-off delay"):
                buttons.add_button("Plug", None, kind="power", placement="p1",
                                   vendor="home_assistant", base_url="http://ha.example.com",
                                   target="switch.plug", token="tok", auto_off=True,
                                   auto_off_delay_min=bad)

    def test_a_shelly_password_needs_a_username(self):
        with pytest.raises(ValueError):
            buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen1", base_url="http://plug.example.com",
                               target="0", password="pw")

    def test_the_public_view_hides_the_switch_address_and_credentials(self):
        b = buttons.add_button("Plug", None, kind="power", placement="p1",
                               vendor="shelly_gen1", base_url="http://plug.example.com",
                               target="0", username="admin", password="pw")
        view = buttons.public_view(b)
        for key in ("base_url", "target", "username", "password", "token", "url", "body"):
            assert key not in view
        assert view["vendor"] == "shelly_gen1"

    def test_firing_a_vendor_button_uses_the_adapter(self, monkeypatch):
        calls = []

        def fake_toggle(vendor, base_url, target, creds):
            calls.append((vendor, base_url, target, creds))
            return {"state": "on", "status": 200}

        monkeypatch.setattr(buttons.power_vendors, "toggle", fake_toggle)
        b = self._ha()
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res == {"ok": True, "status": 200, "state": "on"}
        assert calls == [("home_assistant", "http://ha.example.com:8123", "switch.plug",
                          buttons.power_vendors.Credentials(token="tok"))]
        assert buttons.get_state(b["id"]) == "on"

    def test_a_vendor_failure_is_reported_without_inventing_a_state(self, monkeypatch):
        def fake_toggle(*a, **k):
            raise buttons.power_vendors.VendorError("The switch needs credentials")

        monkeypatch.setattr(buttons.power_vendors, "toggle", fake_toggle)
        b = self._ha()
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["ok"] is False and "credentials" in res["error"]
        assert buttons.get_state(b["id"]) is None

    def test_an_action_without_a_state_reads_the_switch_back(self, monkeypatch):
        monkeypatch.setattr(buttons.power_vendors, "toggle",
                            lambda *a, **k: {"state": None, "status": 200})
        monkeypatch.setattr(buttons.power_vendors, "read_state", lambda *a, **k: "off")
        b = self._ha()
        res = buttons.fire_button(b, _StatePrinter(), user="ralf")
        assert res["state"] == "off"

    def test_an_unreadable_switch_falls_back_to_the_optimistic_state(self, monkeypatch):
        monkeypatch.setattr(buttons.power_vendors, "toggle",
                            lambda *a, **k: {"state": None, "status": 200})
        monkeypatch.setattr(buttons.power_vendors, "read_state", lambda *a, **k: None)
        b = self._ha()
        res = buttons.fire_button(b, _StatePrinter(connected=False), user="ralf")
        assert res["state"] == "on"      # printer off, so the press turned it on

    def test_a_vendor_power_button_still_obeys_the_idle_guard(self, monkeypatch):
        called = []
        monkeypatch.setattr(buttons.power_vendors, "toggle",
                            lambda *a, **k: called.append(1) or {"state": "off", "status": 200})
        b = buttons.add_button("Plug", None, kind="power", placement="p1", when="idle",
                               vendor="home_assistant", base_url="http://ha.example.com",
                               target="switch.plug", token="tok")
        res = buttons.fire_button(b, _StatePrinter(status_code=3), user="ralf")
        assert res["ok"] is False and "busy" in res["error"]
        assert called == []

    def test_convert_to_home_assistant_rewrites_an_ha_shaped_button(self):
        b = buttons.add_button("Plug", "http://ha.example.com:8123/api/services/switch/toggle",
                               body='{"entity_id": "switch.plug"}', token="tok",
                               kind="power", placement="p1")
        got = buttons.convert_to_home_assistant(b)
        assert got["vendor"] == "home_assistant"
        assert got["base_url"] == "http://ha.example.com:8123"
        assert got["target"] == "switch.plug"
        assert got["token"] == "tok"
        assert got["url"] is None

    def test_convert_refuses_a_button_that_is_not_a_switch_call(self):
        b = buttons.add_button("Hook", "http://example.com/hook")
        with pytest.raises(ValueError):
            buttons.convert_to_home_assistant(b)


@pytest.fixture()
def vendor():
    with serve() as fake:
        yield fake


class TestWsVendorActions:
    async def test_detect_reports_the_vendor(self, ws_env, vendor):
        vendor.routes["/rpc/Shelly.GetDeviceInfo"] = (200, {"id": "x", "gen": 2})
        ws = await _do("boss", action="detect_power_vendor", base_url=vendor.base)
        msg = next(m for m in ws.sent if m.get("type") == "power_vendor")
        assert msg["vendor"] == "shelly_gen2"

    async def test_detect_is_admin_only(self, ws_env, vendor):
        ws = await _do("watcher", action="detect_power_vendor", base_url=vendor.base)
        assert any("permission" in m.get("message", "") for m in ws.sent)

    async def test_list_targets_returns_the_switches(self, ws_env, vendor):
        vendor.routes["/status"] = (200, {"relays": [{"ison": False}]})
        ws = await _do("boss", action="list_power_targets", vendor="shelly_gen1",
                       base_url=vendor.base)
        msg = next(m for m in ws.sent if m.get("type") == "power_targets")
        assert msg["targets"] == [{"id": "0", "name": "Relay 1"}]

    async def test_list_targets_reports_the_error_instead_of_dying(self, ws_env, vendor):
        vendor.routes["/status"] = (401, {"message": "unauthorized"})
        ws = await _do("boss", action="list_power_targets", vendor="shelly_gen1",
                       base_url=vendor.base)
        msg = next(m for m in ws.sent if m.get("type") == "power_targets")
        assert msg["targets"] == [] and "credentials" in msg["error"]

    async def test_test_power_button_reads_the_state(self, ws_env, vendor):
        vendor.routes["/api/states/switch.plug"] = (
            200, {"entity_id": "switch.plug", "state": "on"})
        ws = await _do("boss", action="test_power_button", vendor="home_assistant",
                       base_url=vendor.base, target="switch.plug", token="tok")
        msg = next(m for m in ws.sent if m.get("type") == "power_test")
        assert msg["state"] == "on"

    async def test_save_button_stores_the_vendor_fields(self, ws_env):
        ws = await _do("boss", action="save_button", label="Plug", kind="power",
                       placement="a", vendor="shelly_gen2",
                       base_url="http://plug.example.com", target="0")
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["vendor"] == "shelly_gen2" and saved["target"] == "0"

    async def test_saving_a_vendor_button_learns_the_switch_state(self, ws_env, monkeypatch):
        """The card must not say "state unknown" for a button whose switch we
        can read right now."""
        broadcasts = []

        async def capture(msg):
            broadcasts.append(msg)

        monkeypatch.setattr(state, "broadcast_to_browsers", capture)
        monkeypatch.setattr(buttons.power_vendors, "read_state", lambda *a, **k: "on")
        ws = await _do("boss", action="save_button", label="Plug", kind="power",
                       placement="a", vendor="home_assistant",
                       base_url="http://ha.example.com:8123", target="switch.plug",
                       token="tok")
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["state"] == "on"
        assert buttons.get_state(saved["id"]) == "on"
        assert {"type": "button_state", "button_id": saved["id"], "state": "on"} in broadcasts

    async def test_saving_a_vendor_button_stores_auto_off(self, ws_env):
        ws = await _do("boss", action="save_button", label="Plug", kind="power",
                       placement="a", vendor="home_assistant",
                       base_url="http://ha.example.com:8123", target="switch.plug",
                       token="tok", auto_off=True, auto_off_delay_min=8)
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["auto_off"] is True and saved["auto_off_delay_min"] == 8

    async def test_saving_a_custom_button_probes_nothing(self, ws_env, monkeypatch):
        called = []
        monkeypatch.setattr(buttons.power_vendors, "read_state",
                            lambda *a, **k: called.append(1) or "on")
        ws = await _do("boss", action="save_button", label="Hook",
                       url="http://example.com/x")
        assert called == []
        assert not any(m.get("type") == "buttons_saved" and m["button"].get("state")
                       for m in ws.sent)

    async def test_cancelling_a_pending_auto_off(self, ws_env, monkeypatch):
        calls = []

        async def fake_cancel(bid):
            calls.append(bid)
            return True
        monkeypatch.setattr(power, "cancel", fake_cancel)
        ws = await _do("boss", action="cancel_auto_off", button_id="b1")
        assert calls == ["b1"]
        assert any(m.get("message") == "Automatic switch-off cancelled" for m in ws.sent)

    async def test_cancelling_a_pending_auto_off_that_is_not_there(self, ws_env, monkeypatch):
        async def nothing_pending(bid):
            return False
        monkeypatch.setattr(power, "cancel", nothing_pending)
        ws = await _do("boss", action="cancel_auto_off", button_id="b1")
        assert any("No automatic switch-off is pending" in m.get("message", "") for m in ws.sent)

    async def test_a_viewer_cannot_cancel_an_auto_off(self, ws_env):
        ws = await _do("watcher", action="cancel_auto_off", button_id="b1")
        assert any("permission" in m.get("message", "") for m in ws.sent)

    async def test_convert_rewrites_the_button(self, ws_env):
        b = buttons.add_button("Plug", "http://ha.example.com/api/services/switch/toggle",
                               body='{"entity_id": "switch.plug"}', token="tok",
                               kind="power", placement="a")
        ws = await _do("boss", action="convert_button", button_id=b["id"])
        saved = next(m for m in ws.sent if m.get("type") == "buttons_saved")["button"]
        assert saved["vendor"] == "home_assistant" and saved["target"] == "switch.plug"


@pytest.mark.parametrize("action", ["detect_power_vendor", "list_power_targets",
                                    "test_power_button", "convert_button"])
def test_power_vendor_actions_need_settings_manage(action):
    """These reach a plug on the network; falling back to the default
    (printer.control) would let an operator drive a plug."""
    assert ws_handler.ACTION_PERMISSIONS[action] == "settings.manage"
