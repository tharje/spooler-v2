"""Plugin notifications (#144 §8): manifest-driven templates, consent,
admission, rendering, rate/dedup and channel delivery."""

from __future__ import annotations

import asyncio
import io
import json
import textwrap
import threading

import pytest

import auth
import config
import diagnostics
import features
import http_handler
import notify
import persistence
import state
from notify import notifiers, push
import users
from plugins import data as data_mod
from plugins import host as host_mod
from plugins import notifications as notif_mod
from plugins import testing as fake_testing


NOTIFY = """
[notify]
burst = 3
per_hour = 10

[[notify.templates]]
id = "spool_low"
label = "Spool almost empty"
description = "The spool is running low."
title = "{printer}: spool low"
body = "Only {remaining} g left on {spool}."
priority = "high"

[[notify.templates]]
id = "notice"
label = "Notice"
description = "A plain plugin notice."
title = "{plugin} notice"
body = "Value is {value}."
"""


CAPTURE = """
def setup(core):
    global c
    c = core
"""


class FakePrinter:
    def __init__(self, printer_id="p1", name="Bench", *, camera_url="http://cam",
                 connected=True, picture=b"\xff\xd8\xff\xe0jpeg\xff\xd9", error=None):
        self.id = printer_id
        self.name = name
        self.ip = "10.0.0.2"
        self.access_code = "12345678"
        self.mainboard_id = "board-1"
        self.attrs = {}
        self.camera_url = camera_url
        self.connected = connected
        self._picture = picture
        self._error = error
        self.calls = 0

    async def _camera_picture(self, max_age_s=20.0, force=False):
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._picture


@pytest.fixture
def plugins_root(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    return root


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "notify", lambda n: calls.append(n) or True)
    monkeypatch.setattr(notifiers, "active_channels", lambda: ["ntfy"])
    return calls


@pytest.fixture
def consent(monkeypatch):
    """Enable consent without going through the HTTP route, for send tests."""
    monkeypatch.setattr(notif_mod, "is_consented", lambda plugin_id: True)


def make_plugin(root, plugin_id="example", notify_toml=NOTIFY, *,
                entry=CAPTURE, name="Example", version="1.0.0"):
    d = root / plugin_id
    d.mkdir()
    manifest = (f'id = "{plugin_id}"\nname = "{name}"\nversion = "{version}"\n'
                f'api_version = 1\nentry = "plugin.py"\n')
    if notify_toml:
        manifest += textwrap.dedent(notify_toml)
    (d / "plugin.toml").write_text(manifest)
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    return d


def make_host(root, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(root, **values)


def load_plugin(root, plugin_id="example", **kw):
    make_plugin(root, plugin_id, **kw)
    h = make_host(root)
    asyncio.run(h.load_all())
    return h, h.plugins[plugin_id].module.c


async def wait_until(predicate, timeout=1.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("timed out waiting for notification")
        await asyncio.sleep(0.01)


def intent(template="notice", **kw):
    body = {"template": template, "variables": {"value": "one"}}
    if template == "spool_low":
        body = {"template": template, "printer_id": "p1",
                "variables": {"remaining": 5, "spool": "PLA"}}
    body.update(kw)
    return body


# ── manifest/consent basics ─────────────────────────────────────────────────

def test_a_plugin_without_notify_gets_an_actionable_error(plugins_root, sent):
    h, c = load_plugin(plugins_root, notify_toml="")
    with pytest.raises(notif_mod.NotifyError, match=r"declares no \[notify\]"):
        c.notify.send({"template": "x"})
    assert sent == []


def test_consent_is_off_by_default_and_enabling_seeds_shared_template_keys(
        plugins_root, sent):
    state.printers["p1"] = FakePrinter("p1")
    h, c = load_plugin(plugins_root)
    assert not notif_mod.is_consented("example")
    assert c.notify.send(intent("spool_low")) == "muted"
    assert sent == []

    assert h.set_notify_consent("example", True) is True
    assert notif_mod.is_consented("example")
    path = persistence.DATA_DIR / "notification_plugins.json"
    assert json.loads(path.read_text()) == {"example": True}
    shared = push.load_notif_settings()
    assert shared["plugin.example.spool_low"] == {"enabled": True}
    assert shared["plugin.example.notice"] == {"enabled": True}
    assert c.notify.send(intent("spool_low")) == "accepted"

    # Disabling mutes, but keeps the saved shared choices; re-enabling does not reseed.
    h.set_notify_consent("example", False)
    assert c.notify.send(intent("spool_low")) == "muted"
    shared = push.load_notif_settings()
    shared["plugin.example.spool_low"] = {"enabled": False}
    push.save_notif_settings(shared)
    h.set_notify_consent("example", True)
    assert push.load_notif_settings()["plugin.example.spool_low"] == {"enabled": False}
    assert c.notify.send(intent("spool_low")) == "muted"
    push.save_notif_settings(shared)
    h.set_notify_consent("example", True)
    assert push.load_notif_settings()["plugin.example.spool_low"] == {"enabled": False}
    assert c.notify.send(intent("spool_low")) == "muted"
    assert len(sent) == 1


def test_consent_is_not_in_the_plugin_data_namespace(plugins_root, sent):
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    assert (persistence.DATA_DIR / "notification_plugins.json").exists()
    assert not (data_mod.plugin_data_dir("example") / "notification_plugins.json").exists()
    # Storage cannot escape its files/ folder to the core consent file.
    with pytest.raises(data_mod.PluginDataError):
        c.storage.path("../notification_plugins.json")
    with pytest.raises(data_mod.PluginDataError):
        c.storage.path("../../notification_plugins.json")
    assert notif_mod.is_consented("example")


def test_a_lower_ceiling_refuses_load_but_mutes_an_already_loaded_plugin(
        plugins_root, sent):
    state.printers["p1"] = FakePrinter("p1")
    config.set("notify.plugin_per_hour", 5)
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    asyncio.run(h.load_all())
    assert "example" not in h.plugins
    assert any("ceiling" in err for _, err in h.errors)

    config.set("notify.plugin_per_hour", 60)
    h3 = make_host(plugins_root)
    asyncio.run(h3.load_all())
    assert "example" in h3.plugins
    c3 = h3.plugins["example"].module.c
    h3.set_notify_consent("example", True)
    assert c3.notify.send(intent("spool_low")) == "accepted"

    config.set("notify.plugin_per_hour", 6)
    diagnostics.clear_records()
    assert c3.notify.send(intent("spool_low")) == "muted"
    records = [r for r in diagnostics.recent_records() if r["subsystem"] == "plugin"]
    assert any("ceiling" in r["message"] and "6" in r["message"] for r in records)
    assert h3.plugins["example"].state == host_mod.STARTED
    [meta] = h3.notify_metadata(shared=True)
    assert meta["ceiling"] == 6 and meta["over_ceiling"] is True

    config.set("notify.plugin_per_hour", 10)
    assert c3.notify.send(intent("notice", variables={"value": "different"})) == "accepted"
    [meta] = h3.notify_metadata(shared=True)
    assert meta["ceiling"] == 10 and meta["over_ceiling"] is False


# ── validation and rendering ────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    None, [], "x", {}, {"template": "missing"}, {"template": ""},
    {"template": "notice", "variables": {"value": "x"}, "bogus": 1},
    {"template": "notice", "variables": {"value": "x"}, "priority": "loud"},
    {"template": "notice", "variables": {"value": None}},
    {"template": "notice", "variables": {"value": [1]}},
    {"template": "notice", "variables": {"value": {"a": 1}}},
    {"template": "notice", "variables": {"value": b"bytes"}},
    {"template": "notice", "variables": {"value": float("nan")}},
    {"template": "notice", "variables": {"value": float("inf")}},
    {"template": "notice", "variables": {"value": "x" * 201}},
    {"template": "notice", "variables": {"value": "x", "extra": 1}},
    {"template": "notice", "variables": {}},
    {"template": "notice", "variables": {"value": 1, "Bad": 2}},
    {"template": "notice", "variables": {"value": 1}, "printer_id": "nope"},
    {"template": "notice", "variables": {"value": 1}, "printer_id": ""},
    {"template": "notice", "variables": {"value": 1}, "printer_id": None},
    {"template": "spool_low", "variables": {"remaining": 1, "spool": "x"}},
    {"template": "notice", "variables": {"value": 1}, "image": "https://x/y.jpg"},
    {"template": "notice", "variables": {"value": 1}, "image": b"not an image"},
    {"template": "notice", "variables": {"value": 1},
     "image": b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024)},
])
def test_bad_intents_raise_notify_error(plugins_root, bad):
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    with pytest.raises(notif_mod.NotifyError):
        c.notify.send(bad)


def test_too_many_variables_are_refused(plugins_root):
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    variables = {"value": 1, **{f"v{i}": i for i in range(20)}}
    with pytest.raises(notif_mod.NotifyError, match="more than 20"):
        c.notify.send({"template": "notice", "variables": variables})


def test_sparse_variables_and_reserved_placeholders_render(plugins_root, sent):
    state.printers["p1"] = FakePrinter("p1", "Bench")
    manifest = """
[notify]

[[notify.templates]]
id = "all"
label = "All"
title = "{plugin} on {printer} count={n} ok={ok}"
body = "Text {s} and {f}."
"""
    h, c = load_plugin(plugins_root, notify_toml=manifest, name="My Plugin")
    h.set_notify_consent("example", True)
    result = c.notify.send({
        "template": "all", "printer_id": "p1", "priority": "urgent",
        "variables": {"n": 3, "ok": True, "s": "hi", "f": 1.5}})
    assert result == "accepted"
    assert len(sent) == 1
    n = sent[0]
    assert n.event == "plugin.example.all" and n.plugin_id == "example"
    assert n.template == "all" and n.priority == "urgent"
    assert n.title == "My Plugin on Bench count=3 ok=True"
    assert n.body == "Text hi and 1.5.\nvia My Plugin"
    assert n.printer_id == "p1" and n.printer_name == "Bench"


def test_rendered_limits_and_links_raise_notify_error(plugins_root, sent):
    long_body = "x" * 490
    manifest = f"""
[notify]

[[notify.templates]]
id = "long_title"
label = "T"
title = "{{value}}"
body = "B"

[[notify.templates]]
id = "long_body"
label = "B"
title = "T"
body = "{long_body}{{value}}"
"""
    h, c = load_plugin(plugins_root, notify_toml=manifest)
    h.set_notify_consent("example", True)
    with pytest.raises(notif_mod.NotifyError, match=r"template 'long_title'.*120"):
        c.notify.send({"template": "long_title", "variables": {"value": "x" * 121}})
    with pytest.raises(notif_mod.NotifyError, match=r"template 'long_body'.*500"):
        c.notify.send({"template": "long_body", "variables": {"value": "x"}})
    with pytest.raises(notif_mod.NotifyError, match="https://"):
        c.notify.send({"template": "long_title",
                       "variables": {"value": "javascript:alert(1)"}})
    with pytest.raises(notif_mod.NotifyError, match="https://"):
        c.notify.send({"template": "long_title",
                       "variables": {"value": "http://example.com/x"}})
    with pytest.raises(notif_mod.NotifyError, match="HTML"):
        c.notify.send({"template": "long_title",
                       "variables": {"value": "<b>bold</b>"}})
    assert sent == []


# ── admission states ────────────────────────────────────────────────────────

def test_admission_filters_feature_consent_template_and_channels(
        plugins_root, sent, monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    assert c.notify.send(intent("spool_low")) == "accepted"
    assert len(sent) == 1

    features.set_enabled("notifications", False)
    assert c.notify.send(intent("notice", variables={"value": "off"})) == "muted"
    features.set_enabled("notifications", True)

    h.set_notify_consent("example", False)
    assert c.notify.send(intent("notice", variables={"value": "no consent"})) == "muted"
    h.set_notify_consent("example", True)

    shared = push.load_notif_settings()
    shared["plugin.example.notice"] = {"enabled": False}
    push.save_notif_settings(shared)
    assert c.notify.send(intent("notice", variables={"value": "off"})) == "muted"

    monkeypatch.setattr(notifiers, "active_channels", lambda: [])
    push.save_notif_settings({**shared, "plugin.example.notice": {"enabled": True}})
    assert c.notify.send(intent("notice", variables={"value": "no channel"})) == "muted"

    monkeypatch.setattr(notifiers, "active_channels", lambda: ["webpush"])
    assert c.notify.send(intent("notice", variables={"value": "no sub"})) == "muted"


def test_hidden_printer_is_not_a_recipient(plugins_root, sent, monkeypatch):
    state.printers["p1"] = FakePrinter("p1")
    state.printers["p2"] = FakePrinter("p2")
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    monkeypatch.setattr(notifiers, "active_channels", lambda: ["webpush"])
    # Shared template off; one user with an own choice and a push subscription.
    shared = push.load_notif_settings()
    shared["plugin.example.notice"] = {"enabled": False}
    push.save_notif_settings(shared)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator", printers=["p2"])
    users.create_user("boss", "secret1", "admin")
    push.add_subscription({"endpoint": "https://push.example.org/kid", "keys": {}}, owner="kid")
    push.save_user_event_choices("kid", {"plugin.example.notice": True})
    try:
        # p1 is hidden from kid, and boss has no own choice/push subscription.
        assert c.notify.send(intent("notice", variables={"value": "hidden"},
                                   printer_id="p1")) == "muted"
        assert c.notify.send(intent("notice", variables={"value": "visible"},
                                   printer_id="p2")) == "accepted"
    finally:
        auth._sessions.clear()


def test_suspended_plugin_cannot_send(plugins_root, sent):
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    asyncio.run(h.suspend("example", "maintenance"))
    with pytest.raises(host_mod.PluginSuspended):
        c.notify.send(intent("notice"))
    assert sent == []


# ── rate, duplicates, ceiling ───────────────────────────────────────────────

def test_token_bucket_enforces_burst_and_refills_by_per_hour(
        plugins_root, sent, monkeypatch, caplog):
    manifest = """
[notify]
burst = 2
per_hour = 3600

[[notify.templates]]
id = "notice"
label = "Notice"
title = "T"
body = "{value}"
"""
    config.set("notify.plugin_per_hour", 3600)
    clock = [100.0]
    monkeypatch.setattr(notif_mod, "time",
                        type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])})())
    h, c = load_plugin(plugins_root, notify_toml=manifest)
    h.set_notify_consent("example", True)

    assert c.notify.send({"template": "notice", "variables": {"value": "a"}}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "b"}}) == "accepted"
    with caplog.at_level("WARNING"):
        assert c.notify.send({"template": "notice",
                              "variables": {"value": "SECRETVALUE"}}) == "rate_limited"
    assert len(sent) == 2
    assert "example" in caplog.text and "notice" in caplog.text
    assert "SECRETVALUE" not in caplog.text
    clock[0] += 0.5
    assert c.notify.send({"template": "notice",
                          "variables": {"value": "c"}}) == "rate_limited"
    clock[0] += 0.5
    assert c.notify.send({"template": "notice", "variables": {"value": "d"}}) == "accepted"
    assert len(sent) == 3


def test_duplicate_window_is_five_minutes_and_does_not_extend_or_consume_a_token(
        plugins_root, sent, monkeypatch):
    manifest = """
[notify]
burst = 1
per_hour = 3600

[[notify.templates]]
id = "notice"
label = "Notice"
title = "T"
body = "{value}"
"""
    config.set("notify.plugin_per_hour", 3600)
    clock = [0.0]
    monkeypatch.setattr(notif_mod, "time",
                        type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])})())
    h, c = load_plugin(plugins_root, notify_toml=manifest)
    h.set_notify_consent("example", True)
    one = {"template": "notice", "variables": {"value": "x"}}

    assert c.notify.send(one) == "accepted"
    # The bucket is empty now, but a duplicate is muted before the rate check.
    assert c.notify.send(one) == "muted"
    clock[0] = 200.0
    assert c.notify.send(one) == "muted"
    # 301s after the first accepted send the window has passed and refilled a token.
    clock[0] = 301.0
    assert c.notify.send(one) == "accepted"


def test_duplicate_key_uses_priority_variables_printer_and_image_digest(
        plugins_root, sent, monkeypatch):
    manifest = """
[notify]
burst = 30
per_hour = 60

[[notify.templates]]
id = "notice"
label = "Notice"
title = "T"
body = "{value}"
"""
    clock = [0.0]
    monkeypatch.setattr(notif_mod, "time",
                        type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])})())
    state.printers["p1"] = FakePrinter("p1")
    h, c = load_plugin(plugins_root, notify_toml=manifest)
    h.set_notify_consent("example", True)
    png_a = b"\x89PNG\r\n\x1a\nAAAA"
    png_b = b"\x89PNG\r\n\x1a\nBBBB"

    assert c.notify.send({"template": "notice", "variables": {"value": "x"}}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"}}) == "muted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "priority": "high"}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "priority": "high"}) == "muted"
    assert c.notify.send({"template": "notice", "variables": {"value": "y"}}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "printer_id": "p1"}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "image": "camera"}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "image": "camera"}) == "muted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "image": png_a}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "image": png_b}) == "accepted"
    assert c.notify.send({"template": "notice", "variables": {"value": "x"},
                          "image": png_a}) == "muted"
    assert len(sent) == 7


# ── delivery, images and pending work ───────────────────────────────────────

async def test_delivery_checks_consent_and_cancels_pending(plugins_root, sent):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    h.set_notify_consent("example", True)
    assert c.notify.send(intent("notice")) == "accepted"
    h.set_notify_consent("example", False)
    await asyncio.sleep(0.02)
    assert sent == []


async def test_camera_image_is_captured_on_the_loop_and_offline_falls_back(
        plugins_root, sent, caplog):
    state.printers["p1"] = FakePrinter("p1")
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    h.set_notify_consent("example", True)
    send = {"template": "notice", "variables": {"value": "cam"}, "printer_id": "p1",
            "image": "camera"}
    assert c.notify.send(send) == "accepted"
    await wait_until(lambda: len(sent) == 1)
    assert sent[0].image == b"\xff\xd8\xff\xe0jpeg\xff\xd9"
    assert state.printers["p1"].calls == 1

    # Offline: accepted, delivered without a picture, reason logged.
    state.printers["p1"].connected = False
    assert c.notify.send({"template": "notice", "variables": {"value": "offline"},
                          "printer_id": "p1", "image": "camera"}) == "accepted"
    await wait_until(lambda: len(sent) == 2)
    assert sent[1].image is None
    assert "camera unavailable" in caplog.text

    # A failing camera still sends the notification without a picture.
    state.printers["p2"] = FakePrinter("p2", error=TimeoutError())
    assert c.notify.send({"template": "notice", "variables": {"value": "timeout"},
                          "printer_id": "p2", "image": "camera"}) == "accepted"
    await wait_until(lambda: len(sent) == 3)
    assert sent[2].image is None
    assert h.plugins["example"].state == host_mod.STARTED


def test_bytes_image_is_validated_and_delivered(plugins_root, sent):
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    jpeg = b"\xff\xd8\xff\xe0hello\xff\xd9"
    assert c.notify.send({"template": "notice", "variables": {"value": "j"},
                          "image": jpeg}) == "accepted"
    assert sent[0].image == jpeg


def test_channel_failure_is_logged_and_never_disables_the_plugin(
        plugins_root, monkeypatch):
    called = threading.Event()

    def failing(channel, n, get=None):
        called.set()
        raise notifiers.NotifierError("down")

    monkeypatch.setattr(notifiers, "active_channels", lambda: ["ntfy"])
    monkeypatch.setattr(notifiers, "send", failing)
    h, c = load_plugin(plugins_root)
    h.set_notify_consent("example", True)
    assert c.notify.send(intent("notice")) == "accepted"
    assert called.wait(2.0)
    assert h.plugins["example"].state == host_mod.STARTED


# ── webhook payload and FakeHost contract ───────────────────────────────────

def test_webhook_payload_plugin_fields_are_additive():
    n = notify.Notification("plugin.example.notice", "p1", "T", "B",
                            plugin_id="example", template="notice")
    payload = notifiers.webhook_payload(n)
    assert payload["plugin_id"] == "example"
    assert payload["details"] == {"plugin_id": "example", "template": "notice"}
    assert payload["event"] == "plugin.example.notice"
    core = notifiers.webhook_payload(
        notify.Notification("print_paused", "p1", "T", "B"))
    assert core["plugin_id"] == "" and "details" not in core
    old = notifiers.webhook_payload(
        notify.Notification("print_error", "p1", "T", "B", extra={"code": 704}))
    assert old["details"] == {"code": 704} and old["plugin_id"] == ""


async def test_fake_host_notify_records_intents_and_returns_configured_results(tmp_path):
    entry = tmp_path / "plugin.py"
    entry.write_text(
        "def setup(core):\n"
        "    global sent\n"
        "    sent = core.notify.send({'template': 't', 'variables': {'a': 1}})\n")
    host = fake_testing.FakeHost(notify_result="accepted")
    host.load(entry)
    assert host.notify.sent == [{"template": "t", "variables": {"a": 1}}]
    assert host.notify.intents == host.notify.sent
    host.notify.result = ["muted", "rate_limited"]
    assert host.notify.send({"template": "t"}) == "muted"
    assert host.notify.send({"template": "t"}) == "rate_limited"
    with pytest.raises(ValueError):
        host.notify.send({"template": "t", "bogus": 1})
    host.notify.result = "nonsense"
    with pytest.raises(ValueError):
        host.notify.send({"template": "t"})
    await host.close()


# ── HTTP routes: consent, metadata and per-user choices ─────────────────────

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


@pytest.fixture
def temp_host(monkeypatch):
    def install(h):
        monkeypatch.setattr(host_mod, "host", h)
        return h
    return install


def test_http_consent_permission_and_metadata(plugins_root, temp_host, login):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    asyncio.run(h.load_all())
    temp_host(h)

    # Consent requires settings.manage and a boolean body.
    status, _ = _call("PATCH", "/api/plugins/example/notify", login["kid"],
                      {"enabled": True})
    assert status == 403
    status, _ = _call("PATCH", "/api/plugins/example/notify", login["boss"],
                      {"enabled": "yes"})
    assert status == 400
    status, data = _call("PATCH", "/api/plugins/example/notify", login["boss"],
                         {"enabled": True})
    assert status == 200 and data["enabled"] is True and data["plugin_id"] == "example"
    assert notif_mod.is_consented("example")
    shared = push.load_notif_settings()
    assert shared["plugin.example.spool_low"] == {"enabled": True}

    # The plugin list shows the consent state.
    status, plugins = _call("GET", "/api/plugins", login["boss"])
    assert status == 200
    view = next(p for p in plugins["plugins"] if p["id"] == "example")
    assert view["notify"]["enabled"] is True
    assert view["notify"]["burst"] == 3 and view["notify"]["per_hour"] == 10
    assert [t["id"] for t in view["notify"]["templates"]] == ["spool_low", "notice"]

    # Shared settings include template metadata and preserve plugin keys when
    # an older/admin form posts only the core events.
    status, meta = _call("GET", "/api/notification-settings", login["boss"])
    assert status == 200
    plugin_meta = next(p for p in meta["plugin_notifications"] if p["id"] == "example")
    assert plugin_meta["consent"] is True
    assert plugin_meta["ceiling"] == 60 and plugin_meta["over_ceiling"] is False
    assert plugin_meta["templates"][0]["label"] == "Spool almost empty"
    assert plugin_meta["templates"][0]["description"] == "The spool is running low."
    status, _ = _call("POST", "/api/notification-settings", login["boss"],
                      {"finished": {"enabled": True}})
    assert status == 200
    assert push.load_notif_settings()["plugin.example.spool_low"] == {"enabled": True}
    status, _ = _call("PATCH", "/api/plugins/example/notify", login["boss"],
                      {"enabled": False})
    assert status == 200 and not notif_mod.is_consented("example")

    # Per-user template choices accept the plugin event key and expose metadata.
    status, mine = _call("GET", "/api/my-notifications", login["kid"])
    assert status == 200
    assert "plugin.example.notice" in mine["events"]
    notice_meta = next(t for p in mine["plugin_notifications"] for t in p["templates"]
                       if t["event"] == "plugin.example.notice")
    assert notice_meta["label"] == "Notice"
    assert notice_meta["description"] == "A plain plugin notice."
    status, _ = _call("POST", "/api/my-notifications", login["kid"],
                      {"events": {"plugin.example.notice": False, "bogus": True}})
    assert status == 200
    assert push.user_event_choices("kid") == {"plugin.example.notice": False}


def test_http_consent_endpoint_validates_plugin_and_manifest(plugins_root, temp_host, login):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    asyncio.run(h.load_all())
    temp_host(h)
    status, _ = _call("PATCH", "/api/plugins/missing/notify", login["boss"],
                      {"enabled": True})
    assert status == 404

    root2 = plugins_root.parent / "plugins-plain"
    root2.mkdir()
    make_plugin(root2, plugin_id="plain", notify_toml="")
    h2 = make_host(root2)
    asyncio.run(h2.load_all())
    temp_host(h2)
    status, data = _call("PATCH", "/api/plugins/plain/notify", login["boss"],
                         {"enabled": True})
    assert status == 400 and "no [notify]" in data["error"]
    # The plain plugin's settings view carries notify: None.
    status, view = _call("GET", "/api/plugins/plain/settings", login["boss"])
    assert status == 200 and view["notify"] is None


def test_a_new_template_after_consent_starts_off_and_uninstall_clears_consent(
        plugins_root, sent):
    state.printers["p1"] = FakePrinter("p1")
    d = make_plugin(plugins_root)
    h = make_host(plugins_root)
    asyncio.run(h.load_all())
    h.set_notify_consent("example", True)
    assert "plugin.example.notice" in push.load_notif_settings()
    assert push.load_notif_settings()["plugin.example.notice"] == {"enabled": True}

    # Upgrade adds a template: only the old keys exist in shared settings, so
    # the new template starts off until an admin turns it on.
    upgraded = (d / "plugin.toml").read_text() + """
[[notify.templates]]
id = "fresh"
label = "Fresh"
title = "Fresh {v}"
body = "{v}"
"""
    (d / "plugin.toml").write_text(upgraded)
    h2 = make_host(plugins_root)
    asyncio.run(h2.load_all())
    shared = push.load_notif_settings()
    assert "plugin.example.fresh" not in shared
    assert h2.notify_metadata(shared=True)[0]["templates"][-1]["enabled"] is False
    assert h2.plugins["example"].module.c.notify.send(
        {"template": "fresh", "variables": {"v": "x"}}) == "muted"

    # Uninstalling removes the consent entry, so a reinstall needs a fresh yes.
    asyncio.run(h2.uninstall("example"))
    assert not notif_mod.is_consented("example")
    assert not json.loads((persistence.DATA_DIR / "notification_plugins.json").read_text()).get(
        "example", False)


def test_disabling_a_never_consented_plugin_leaves_its_first_enable_seeding_intact(
        plugins_root, sent):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    asyncio.run(h.load_all())
    assert h.set_notify_consent("example", False) is False
    assert not (persistence.DATA_DIR / "notification_plugins.json").exists()
    assert h.set_notify_consent("example", True) is True
    assert push.load_notif_settings()["plugin.example.notice"] == {"enabled": True}
