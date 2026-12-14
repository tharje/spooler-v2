"""Browser WebSocket actions are checked against the user's role, not just
whether they can see the printer."""

import json

import pytest

import auth
import state
import tray_links
import users
import ws_handler
from printers.base import PrinterConnection


class WS:
    def __init__(self, user):
        self._spooler_user = user
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))

    def denied(self):
        return any(m.get("message") == "You don't have permission to do that." for m in self.sent)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("gran", "secret1", "viewer")
    users.create_user("kid", "secret1", "operator")
    p = PrinterConnection("a", "10.0.0.1", "A")
    p.connected = True                  # no "offline" timer from _broadcast_state
    calls = []

    async def send_cmd(cmd, data=None):
        calls.append(cmd)
        return True
    p.send_cmd = send_cmd
    monkeypatch.setattr(state, "printers", {"a": p})
    monkeypatch.setattr(state, "tray_map", {})

    async def nobody(msg):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)
    monkeypatch.setattr(ws_handler, "save_printers", lambda printers: None)
    monkeypatch.setattr(tray_links, "save_tray_map", lambda m: None)
    return p, calls


async def _do(user, **msg):
    ws = WS(user)
    await ws_handler.handle_browser_message(ws, json.dumps({"printer_id": "a", **msg}))
    return ws


@pytest.mark.parametrize("action", ["pause", "resume", "stop", "light_on", "set_speed", "set_temperature"])
async def test_viewer_cannot_control_printer(setup, action):
    p, calls = setup
    ws = await _do("gran", action=action, speed=100)
    assert ws.denied() and calls == []


async def test_viewer_cannot_remove_or_rename_printer(setup):
    assert (await _do("gran", action="remove_printer")).denied()
    assert (await _do("gran", action="update_printer", name="Hacked")).denied()
    assert "a" in state.printers and state.printers["a"].name == "A"


async def test_viewer_cannot_start_print_or_link_trays(setup):
    assert (await _do("gran", action="start_print", filename="x.gcode")).denied()
    assert (await _do("gran", action="link_tray", tray_id=0, spool_id=3)).denied()
    assert state.tray_map == {}


async def test_viewer_can_still_look(setup):
    ws = await _do("gran", action="status")
    assert not ws.denied()
    assert not (await _do("gran", action="list_printers")).denied()


async def test_operator_can_control_but_not_manage_printers(setup):
    p, calls = setup
    assert not (await _do("kid", action="pause")).denied()
    assert calls
    assert (await _do("kid", action="remove_printer")).denied()


async def test_admin_can_do_everything(setup):
    assert not (await _do("boss", action="pause")).denied()
    assert not (await _do("boss", action="update_printer", name="B")).denied()
    assert state.printers["a"].name == "B"


async def test_link_tray_needs_to_see_the_printer(setup):
    users.update_role("operator", permissions=["view", "filament.manage"])
    users.set_user_printers("kid", ["other"])
    await _do("kid", action="link_tray", tray_id=0, spool_id=3)
    assert state.tray_map == {}


async def test_link_tray_rebuilds_the_inventory_and_announces_it(setup, monkeypatch):
    """The wired spoolman subscriber rebuilds the join, then the bridge
    republishes: publish_now() runs them in subscription order."""
    import spoolman
    p, _calls = setup
    monkeypatch.setattr(p, "_update_filament_density", lambda: None)
    monkeypatch.setattr(tray_links, "spoolman_set_location", lambda *a: None)
    rebuilt = []
    monkeypatch.setattr(spoolman, "rebuild_tray_spools", lambda: rebuilt.append(True))
    seen = []
    state.subscribe("tray_map_changed", lambda payload: seen.append(payload))

    await _do("boss", action="link_tray", tray_id=0, spool_id=3)

    assert state.tray_map == {"a": {"0": 3}}
    assert rebuilt == [True]
    assert seen and seen[0]["printer_id"] == "a"


async def test_unknown_actions_need_printer_control():
    assert ws_handler.ACTION_PERMISSIONS.get("some_future_action") is None
    assert ws_handler.DEFAULT_ACTION_PERMISSION == "printer.control"


async def test_printers_manage_is_separate_from_settings(setup):
    users.create_role("helper", ["view", "settings.manage"])
    users.create_user("helper1", "secret1", "helper")
    assert (await _do("helper1", action="update_printer", name="X")).denied()
    users.update_role("helper", permissions=["view", "printers.manage"])
    assert not (await _do("helper1", action="update_printer", name="X")).denied()
    assert state.printers["a"].name == "X"


def test_roles_with_settings_manage_get_printers_manage_once(tmp_path):
    data = users._load()
    data.pop("printers_manage_split", None)
    data["roles"]["helper"] = {"permissions": ["view", "settings.manage"], "printers": "*"}
    users._save(data)
    users.ensure_initialised()
    assert "printers.manage" in users._load()["roles"]["helper"]["permissions"]
    # Taken away afterwards: stays away.
    users.update_role("helper", permissions=["view", "settings.manage"])
    users.ensure_initialised()
    assert "printers.manage" not in users._load()["roles"]["helper"]["permissions"]


@pytest.mark.parametrize("action", ["set_temperature", "set_fan", "move_axis", "home", "auto_level", "heaters_off", "pid_calibrate", "shaper_calibrate"])
async def test_advanced_control_needs_its_own_permission(setup, action):
    assert ws_handler.ACTION_PERMISSIONS[action] == "printer.advanced"
    assert (await _do("kid", action=action)).denied()          # operator: printer.control only
    users.update_role("operator", permissions=["view", "printer.control", "printer.advanced"])
    assert not (await _do("kid", action=action)).denied()


def test_control_log_endpoint_needs_advanced_and_hides_other_printers(setup, monkeypatch, tmp_path):
    import control
    from test_rbac_http import _call, _session
    log = tmp_path / "log.json"
    monkeypatch.setattr(control, "CONTROL_LOG", log)
    log.write_text(json.dumps([{"time": 1, "printer": "A", "printer_id": "a", "action": "home", "result": "ok"},
                               {"time": 2, "printer": "B", "printer_id": "b", "action": "home", "result": "ok"}]))
    assert _call("GET", "/api/control/log", _session("kid"))[0] == 403
    users.update_role("operator", permissions=["view", "printer.advanced"])
    users.set_user_printers("kid", ["a"])
    st, d = _call("GET", "/api/control/log", _session("kid"))
    assert st == 200 and [e["printer_id"] for e in d] == ["a"]
