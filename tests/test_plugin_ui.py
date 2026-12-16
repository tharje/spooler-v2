"""#144 §6 / #182: plugin UI slots, live items, visibility and ui_update."""

import asyncio
import json
import textwrap

import pytest

import state
import users
from plugins import host as host_mod
from plugins import ui as ui_mod


class FakePrinter:
    def __init__(self, printer_id="p1", *, printer_state="idle", connected=True):
        self.id = printer_id
        self.name = f"Printer {printer_id}"
        self._state = printer_state
        self._connected = connected
        self.ip = "10.0.0.2"
        self.access_code = "12345678"
        self.mainboard_id = "board-1"
        self.attrs = {}
        self.capabilities = frozenset({"printer.layer"})

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": self._state,
                "connected": self._connected}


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
icon = "power"
confirm = "Power off the printer?"
when = "idle"
permission = "printer.control"

[[ui]]
slot = "printer.card.actions"
action = "dry_now"
label = "Dry 4 h"
permission = "printer.control"
"""

CAPTURE = """
def setup(core):
    global c
    c = core
"""


def make_plugin(root, plugin_id="example", entry=CAPTURE, manifest_extra=UI_MANIFEST):
    d = root / plugin_id
    d.mkdir()
    (d / "plugin.toml").write_text(
        f'id = "{plugin_id}"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        f'entry = "plugin.py"\n' + textwrap.dedent(manifest_extra))
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    return d


@pytest.fixture
def plugins_root(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    return root


def make_host(root, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(root, **values)


def _all_perms():
    return set(users.PERMISSION_KEYS)


def _status(text="Drying, 2 h left", permission="view"):
    return {"permission": permission, "components": [
        {"component": "text", "data": {"text": text, "tone": "info", "icon": "thermometer"}}]}


async def test_core_ui_sets_validated_items_and_returns_them_in_the_snapshot(plugins_root):
    state.printers["p1"] = FakePrinter("p1")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c

    core.ui.set("printer.card.status", "p1", _status())
    core.ui.set("nav.page", "main", {
        "permission": "view",
        "components": [{"component": "kv", "data": {"rows": [
            {"label": "This month", "value": "1.8 kWh"}]}}],
    })
    core.ui.set("settings.plugin", "main", {
        "permission": "settings.manage",
        "components": [{"component": "button", "data": {
            "label": "Test", "action": "test_connection"}}],
    })

    snapshot = h.ui_snapshot(_all_perms(), {"p1"})
    assert snapshot["contract"] == 1
    by_slot = {}
    for item in snapshot["slots"]:
        by_slot.setdefault(item["slot"], []).append(item)

    # Static nav page entry carries the manifest label/icon plus live components.
    nav = by_slot[ui_mod.NAV_PAGE][0]
    assert (nav["label"], nav["icon"], nav["key"]) == ("Dryer", "thermometer", "main")
    assert nav["components"][0]["component"] == "kv"

    status_item = by_slot[ui_mod.CARD_STATUS][0]
    assert status_item["key"] == "p1" and status_item["permission"] == "view"
    assert status_item["components"][0]["data"]["text"] == "Drying, 2 h left"

    settings_item = by_slot[ui_mod.SETTINGS_PLUGIN][0]
    assert settings_item["components"][0]["data"]["action"] == "test_connection"

    actions = by_slot[ui_mod.CARD_ACTIONS]
    assert [a["components"][0]["data"]["action"] for a in actions] == ["power_off", "dry_now"]
    assert actions[0]["components"][0]["data"] == {
        "label": "Power off", "action": "power_off", "icon": "power",
        "confirm": "Power off the printer?",
    }

    core.ui.clear("printer.card.status", "p1")
    after = h.ui_snapshot(_all_perms(), {"p1"})
    assert not any(item["slot"] == ui_mod.CARD_STATUS for item in after["slots"])


async def test_core_ui_refuses_invalid_slots_keys_and_components(plugins_root):
    state.printers["p1"] = FakePrinter("p1")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c

    bad = [
        ("printer.card.status", "p1", {
            "permission": "teleport",
            "components": [{"component": "text", "data": {"text": "x"}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "badge", "data": {"text": "x"}},
                           {"component": "text", "data": {"text": "y"}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x", "tone": "loud"}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x", "icon": "rocket"}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "table", "data": {"columns": ["a"], "rows": []}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x" * 201}}]}),
        ("printer.card.status", "p1", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x", "href": "javascript:alert(1)"}}]}),
        ("nav.page", "other", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x"}}]}),
        ("print.page.facts", "a" * 32, {
            "permission": "view",
            "components": [{"component": "kv", "data": {"rows": [
                {"label": "A", "value": "1"}]}},
                {"component": "kv", "data": {"rows": []}}]}),
        ("printer.card.actions", "p1", _status()),
        ("no.such.slot", "p1", _status()),
    ]
    for slot, key, item in bad:
        with pytest.raises(ui_mod.UIError):
            core.ui.set(slot, key, item)

    # A nav.page live item must match the manifest's permission.
    with pytest.raises(ui_mod.UIError, match="permission"):
        core.ui.set("nav.page", "main", {
            "permission": "printer.control",
            "components": [{"component": "text", "data": {"text": "x"}}]})

    # Static-only slots cannot be cleared through core.ui either.
    with pytest.raises(ui_mod.UIError):
        core.ui.clear("printer.card.actions", "p1")


async def test_nav_page_live_content_needs_a_manifest_entry(plugins_root):
    make_plugin(plugins_root, manifest_extra="")
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c
    with pytest.raises(ui_mod.UIError, match="manifest"):
        core.ui.set("nav.page", "main", {
            "permission": "view",
            "components": [{"component": "text", "data": {"text": "x"}}]})


async def test_card_action_when_follows_the_canonical_printer_state(plugins_root):
    state.printers["p1"] = FakePrinter("p1", printer_state="idle")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()

    def actions():
        snap = h.ui_snapshot(_all_perms(), {"p1"})
        return [i["components"][0]["data"]["action"] for i in snap["slots"]
                if i["slot"] == ui_mod.CARD_ACTIONS]

    assert actions() == ["power_off", "dry_now"]          # idle
    state.printers["p1"] = FakePrinter("p1", printer_state="printing")
    assert actions() == ["dry_now"]                       # printing hides `when = idle`
    state.printers["p1"] = FakePrinter("p1", printer_state="paused")
    assert actions() == ["dry_now"]                       # paused is still a print
    state.printers["p1"] = FakePrinter("p1", printer_state="idle", connected=False)
    assert actions() == ["dry_now"]                       # offline matches neither


async def test_snapshot_filters_by_permission_printer_and_print_visibility(plugins_root, monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    state.printers["p2"] = FakePrinter("p2")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c
    core.ui.set("printer.card.status", "p1", _status(permission="view"))
    core.ui.set("printer.card.status", "p2", _status(permission="filament.manage"))
    core.ui.set("print.page.facts", "print-1", {
        "permission": "view",
        "components": [{"component": "kv", "data": {"rows": [
            {"label": "Energy", "value": "0.42 kWh"}]}}],
    })
    core.ui.set("print.page.facts", "print-2", {
        "permission": "view",
        "components": [{"component": "kv", "data": {"rows": [
            {"label": "Energy", "value": "9 kWh"}]}}],
    })

    records = {
        "print-1": {"id": "print-1", "printer_id": "p1"},
        "print-2": {"id": "print-2", "printer_id": "p2"},
    }
    monkeypatch.setattr(host_mod.prints, "get", lambda print_id: records.get(print_id))

    # Only p1 visible and only `view`: p2 status, p1 static actions and p2 print all vanish.
    snapshot = h.ui_snapshot({"view"}, {"p1"})
    keys = [(i["slot"], i["plugin_id"], i["key"]) for i in snapshot["slots"]]
    assert (ui_mod.CARD_STATUS, "example", "p1") in keys
    assert (ui_mod.CARD_STATUS, "example", "p2") not in keys
    assert (ui_mod.PRINT_FACTS, "example", "print-1") in keys
    assert (ui_mod.PRINT_FACTS, "example", "print-2") not in keys
    assert not any(i["slot"] == ui_mod.CARD_ACTIONS for i in snapshot["slots"])

    # The manifest nav permission is `view`, but the card actions need printer.control.
    assert any(i["slot"] == ui_mod.NAV_PAGE for i in snapshot["slots"])
    snapshot = h.ui_snapshot({"printer.control"}, {"p1"})
    assert not any(i["slot"] == ui_mod.NAV_PAGE for i in snapshot["slots"])
    assert any(i["slot"] == ui_mod.CARD_ACTIONS for i in snapshot["slots"])

    # A print whose record is missing, or has no printer, is hidden/kept consistently.
    monkeypatch.setattr(host_mod.prints, "get", lambda print_id: None)
    snapshot = h.ui_snapshot({"view"}, {"p1"})
    assert not any(i["slot"] == ui_mod.PRINT_FACTS for i in snapshot["slots"])


@pytest.mark.parametrize("action", ["stop", "suspend", "disable", "uninstall"])
async def test_live_ui_items_are_cleared_when_the_plugin_is_not_running(plugins_root, action):
    state.printers["p1"] = FakePrinter("p1")
    entry = """
        def on_resume(payload):
            c.ui.set("printer.card.status", "p1", {
                "permission": "view",
                "components": [{"component": "badge", "data": {"text": "back"}}]})

        def setup(core):
            global c
            c = core
            core.ui.set("printer.card.status", "p1", {
                "permission": "view",
                "components": [{"component": "text", "data": {"text": "Drying"}}]})
            core.on("lifecycle:resume", on_resume)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    assert any(i["slot"] == ui_mod.CARD_STATUS for i in h.ui_snapshot(_all_perms(), {"p1"})["slots"])

    await getattr(h, action)("example")
    snapshot = h.ui_snapshot(_all_perms(), {"p1"})
    assert not snapshot["slots"]                    # disabled plugin contributes nothing

    if action == "suspend":
        await h.resume("example")
        snapshot = h.ui_snapshot(_all_perms(), {"p1"})
        assert any(i["slot"] == ui_mod.CARD_STATUS for i in snapshot["slots"])
        assert any(i["slot"] == ui_mod.NAV_PAGE for i in snapshot["slots"])


async def test_a_failed_start_leaves_no_ui_items(plugins_root):
    entry = """
        def on_start(payload):
            raise RuntimeError("boom")

        def setup(core):
            core.on("lifecycle:start", on_start)
            core.ui.set("print.page.section", "print-1", {
                "permission": "view",
                "components": [{"component": "text", "data": {"text": "half"}}]})
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    assert await h.load_all() == []
    assert h.plugins["example"].state == host_mod.DISABLED
    assert h.ui_snapshot(_all_perms(), set())["slots"] == []


class _Browser:
    def __init__(self, user="", fail=False):
        self._spooler_user = user
        self.fail = fail
        self.sent = []

    async def send(self, data):
        if self.fail:
            raise RuntimeError("socket closed")
        self.sent.append(data)


async def test_ui_update_is_a_filtered_snapshot_and_only_on_change(plugins_root, monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    state.printers["p2"] = FakePrinter("p2")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c

    monkeypatch.setattr(users, "permissions_for",
                        lambda user: {"view"} if user == "kid" else set(users.PERMISSION_KEYS))
    monkeypatch.setattr(users, "visible_printer_ids",
                        lambda user, all_ids: {"p1"} if user == "kid" else set(all_ids))
    admin, kid, dead = _Browser(""), _Browser("kid"), _Browser("kid", fail=True)
    state.browser_clients.update({admin, kid, dead})

    core.ui.set("printer.card.status", "p1", _status())
    core.ui.set("printer.card.status", "p2", _status())
    await asyncio.sleep(0.02)

    assert len(admin.sent) == 1 and len(kid.sent) == 1
    admin_msg = json.loads(admin.sent[0])
    kid_msg = json.loads(kid.sent[0])
    assert admin_msg["type"] == "ui_update" and admin_msg["contract"] == 1
    assert {i["key"] for i in admin_msg["slots"] if i["slot"] == ui_mod.CARD_STATUS} == {"p1", "p2"}
    assert {i["key"] for i in kid_msg["slots"] if i["slot"] == ui_mod.CARD_STATUS} == {"p1"}
    assert not any(i["slot"] == ui_mod.CARD_ACTIONS for i in kid_msg["slots"])
    assert dead not in state.browser_clients

    # Setting the same item again changes nothing: no extra ui_update.
    core.ui.set("printer.card.status", "p1", _status())
    await asyncio.sleep(0.02)
    assert len(admin.sent) == 1

    # Stopping the plugin clears its static and live items with one update.
    await h.stop("example")
    await asyncio.sleep(0.02)
    assert len(admin.sent) == 2
    stop_msg = json.loads(admin.sent[-1])
    assert not any(i["plugin_id"] == "example" for i in stop_msg["slots"])


async def test_a_when_change_on_status_update_broadcasts_the_new_card_actions(plugins_root):
    state.printers["p1"] = FakePrinter("p1", printer_state="idle")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    browser = _Browser()
    state.browser_clients.add(browser)

    await h._forward_status({"printer_id": "p1"})          # initial signature, no change yet
    assert browser.sent == []

    state.printers["p1"] = FakePrinter("p1", printer_state="printing")
    await h._forward_status({"printer_id": "p1"})
    await asyncio.sleep(0.02)
    assert len(browser.sent) == 1
    message = json.loads(browser.sent[0])
    actions = [i["components"][0]["data"]["action"] for i in message["slots"]
               if i["slot"] == ui_mod.CARD_ACTIONS]
    assert actions == ["dry_now"]

    # An unchanged state does not broadcast again.
    await h._forward_status({"printer_id": "p1"})
    await asyncio.sleep(0.02)
    assert len(browser.sent) == 1


async def test_status_update_does_not_build_printer_state_without_card_actions(plugins_root):
    class CountingPrinter(FakePrinter):
        calls = 0

        def to_dict(self):
            type(self).calls += 1
            return super().to_dict()

    state.printers["p1"] = CountingPrinter("p1")
    h = make_host(plugins_root)

    await h._forward_status({
        "printer_id": "p1",
        "printer": {"id": "p1", "name": "Printer p1", "state": "idle", "connected": True},
    })

    assert CountingPrinter.calls == 0


async def test_status_update_uses_the_payload_printer_for_card_actions(plugins_root):
    class CountingPrinter(FakePrinter):
        calls = 0

        def to_dict(self):
            type(self).calls += 1
            return super().to_dict()

    state.printers["p1"] = CountingPrinter("p1", printer_state="idle")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    CountingPrinter.calls = 0

    await h._forward_status({
        "printer_id": "p1",
        "printer": {"id": "p1", "name": "Printer p1", "state": "printing", "connected": True},
    })

    assert CountingPrinter.calls == 0
    assert h._ui_card_signatures["p1"] == (("example", "dry_now"),)


async def test_component_schemas_are_validated_and_normalized(plugins_root):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c
    core.ui.set("nav.page", "main", {
        "permission": "view",
        "components": [
            {"component": "table", "data": {"columns": ["A", "B"], "rows": [["1", "2"]]}},
            {"component": "progress", "data": {"percent": 50, "label": "Drying", "text": "4 h"}},
            {"component": "text", "data": {"text": "Open", "href": "https://example.com/x"}},
            {"component": "button", "data": {"label": "Go", "action": "page.go"}},
        ],
    })
    nav = next(i for i in h.ui_snapshot(_all_perms(), set())["slots"]
               if i["slot"] == ui_mod.NAV_PAGE)
    assert [c["component"] for c in nav["components"]] == ["table", "progress", "text", "button"]
    assert nav["components"][0]["data"]["rows"] == [["1", "2"]]
    assert nav["components"][1]["data"] == {"percent": 50, "label": "Drying", "text": "4 h"}
    assert nav["components"][2]["data"]["href"] == "https://example.com/x"

    bad_components = [
        {"component": "table", "data": {"columns": ["A", "B"], "rows": [["only one"]]}},
        {"component": "table", "data": {"columns": ["A"] * 9, "rows": []}},
        {"component": "progress", "data": {"percent": 101}},
        {"component": "progress", "data": {"percent": True}},
        {"component": "progress", "data": {"percent": float("nan")}},
        {"component": "progress", "data": {"percent": float("inf")}},
        {"component": "button", "data": {"label": "Go", "action": "Bad Action"}},
        {"component": "text", "data": {"text": "Open", "href": "//evil.example"}},
        {"component": "text", "data": {"text": "x", "unknown": 1}},
    ]
    for component in bad_components:
        with pytest.raises(ui_mod.UIError):
            core.ui.set("nav.page", "main", {"permission": "view", "components": [component]})


async def test_fake_host_ui_uses_the_real_contract_validation(tmp_path):
    from plugins.testing import FakeHost
    entry = tmp_path / "plugin.py"
    entry.write_text("def setup(core):\n    pass\n")
    host = FakeHost()
    host.load(entry)
    host.ui.set("printer.card.status", "p1", _status())
    with pytest.raises(ui_mod.UIError):
        host.ui.set("printer.card.status", "p1", {"permission": "view", "components": []})
    with pytest.raises(ui_mod.UIError):
        host.ui.clear("printer.card.actions", "p1")


async def test_live_button_actions_cannot_reuse_an_action_in_the_same_context(plugins_root):
    state.printers["p1"] = FakePrinter("p1")
    make_plugin(plugins_root, entry="""
        def setup(core):
            global c
            c = core
    """)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c
    core.ui.set("nav.page", "main", {
        "permission": "view",
        "components": [{"component": "button", "data": {"label": "Run", "action": "go"}}],
    })
    # The settings slot shares the context-free space with nav.page.
    with pytest.raises(ui_mod.UIError, match="already used"):
        core.ui.set("settings.plugin", "main", {
            "permission": "settings.manage",
            "components": [{"component": "button", "data": {"label": "Run", "action": "go"}}],
        })
    # A different print (different context) may reuse the same action key.
    core.ui.set("print.page.section", "print-1", {
        "permission": "view",
        "components": [{"component": "button", "data": {"label": "Run", "action": "go"}}],
    })
    core.ui.set("print.page.section", "print-2", {
        "permission": "view",
        "components": [{"component": "button", "data": {"label": "Run", "action": "go"}}],
    })
    assert h.resolve_action("example", "go").context == {}
    assert h.resolve_action("example", "go", print_id="print-2").context == {
        "print_id": "print-2"}


async def test_print_items_use_history_visibility_for_removed_printers(plugins_root, monkeypatch):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    core = h.plugins["example"].module.c
    core.ui.set("print.page.section", "print-1", {
        "permission": "view",
        "components": [{"component": "text", "data": {"text": "gone"}}],
    })
    monkeypatch.setattr(host_mod.prints, "get",
                        lambda print_id: {"id": "print-1", "printer_id": "removed"})

    # Visibility follows history: a removed printer's print is visible to a user
    # whose role may see that printer, not only to printers still in state.
    def print_slots(snapshot):
        return [i["slot"] for i in snapshot["slots"] if i["slot"] == ui_mod.PRINT_SECTION]

    assert print_slots(h.ui_snapshot({"view"}, set())) == []
    snapshot = h.ui_snapshot({"view"}, set(), can_see_printer=lambda pid: pid == "removed")
    assert print_slots(snapshot) == [ui_mod.PRINT_SECTION]

    # An unattributed print stays visible, like `_visible_history` (#208).
    monkeypatch.setattr(host_mod.prints, "get", lambda print_id: {"id": "print-1"})
    snapshot = h.ui_snapshot({"view"}, set())
    assert print_slots(snapshot) == [ui_mod.PRINT_SECTION]


# ── the example plugin with UI (examples/plugins/print-tally) ───────────────

async def test_the_ui_example_plugin_fills_its_page_and_resets(plugins_root):
    import shutil
    from pathlib import Path
    state.printers["p1"] = FakePrinter("p1")
    source = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "print-tally"
    shutil.copytree(source, plugins_root / "print-tally")
    h = make_host(plugins_root)
    try:
        assert await h.load_all() == ["print-tally"]
        await h.dispatch("event:print_complete", {"printer_id": "p1", "data": {}})
        await h.dispatch("event:print_cancelled", {"printer_id": "p1", "data": {}})

        def page():
            snap = h.ui_snapshot(_all_perms(), {"p1"})
            return {item["slot"]: item for item in snap["slots"]}

        nav = page()[ui_mod.NAV_PAGE]
        assert nav["label"] == "Tally" and nav["icon"] == "activity"
        table = next(c for c in nav["components"] if c["component"] == "table")
        assert table["data"]["rows"] == [["Printer p1", "1", "1", "0"]]
        assert ui_mod.SETTINGS_PLUGIN in page()

        resolved = h.resolve_action("print-tally", "reset")
        assert (await h.run_resolved_action(resolved))["ok"] is True
        nav = page()[ui_mod.NAV_PAGE]
        assert not any(c["component"] == "table" for c in nav["components"])
    finally:
        state.printers.pop("p1", None)
        await h.stop("print-tally")
