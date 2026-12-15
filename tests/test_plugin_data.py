"""#144 §7: plugin settings, secrets, storage, upgrades and test actions."""

import asyncio
import json
import os
import stat
import textwrap
import threading

import pytest

import diagnostics
import persistence
from plugins import data as data_mod
from plugins import host as host_mod
from plugins import manifest as manifest_mod


SETTINGS = """
[settings]
schema = 1

[[settings.groups]]
key = "connection"
label = "Connection"
description = "Where this plugin talks to."

[[settings.fields]]
key = "enabled"
type = "bool"
label = "Enabled"
default = true
group = "connection"

[[settings.fields]]
key = "url"
type = "url"
label = "Server URL"
placeholder = "https://..."
required = true
group = "connection"
default = "https://example.com"

[[settings.fields]]
key = "mode"
type = "choice"
label = "Mode"
choices = ["simple", "advanced"]
default = "simple"

[[settings.fields]]
key = "timeout"
type = "int"
label = "Timeout (s)"
default = 10
min = 1
max = 300
visible_if = [{ field = "mode", equals = "advanced" }]

[[settings.fields]]
key = "ratio"
type = "float"
label = "Ratio"
default = 0.5
min = 0
max = 1

[[settings.fields]]
key = "token"
type = "password"
label = "API token"
required = true
group = "connection"

[[settings.fields]]
key = "other"
type = "password"
label = "Other secret"

[settings.actions.test]
label = "Test connection"
fields = ["url", "token"]
"""


@pytest.fixture
def plugins_root(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    return root


def make_plugin(root, plugin_id="example", entry="def setup(core):\n    pass\n",
                settings=SETTINGS, version="1.0.0"):
    d = root / plugin_id
    d.mkdir()
    manifest = (
        f'id = "{plugin_id}"\nname = "Example"\nversion = "{version}"\napi_version = 1\n'
        'entry = "plugin.py"\n'
    )
    (d / "plugin.toml").write_text(manifest + textwrap.dedent(settings))
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    return d


def make_host(root, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(root, **values)


CAPTURE = """
    def setup(core):
        global c
        c = core
"""


# ── settings ────────────────────────────────────────────────────────────────

async def test_defaults_are_read_without_writing_a_settings_file(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    assert c.settings.all() == {
        "enabled": True, "url": "https://example.com", "mode": "simple",
        "timeout": 10, "ratio": 0.5,
    }
    assert c.settings.get("url") == "https://example.com"
    assert c.settings.get("token") is None          # a secret is not a public value
    assert not (data_mod.plugin_data_dir("example") / "settings.json").exists()


async def test_public_settings_are_validated_saved_and_reloaded(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    c.settings.set("url", "https://new.example/path")
    c.settings.set("timeout", 60)
    c.settings.set("enabled", False)

    stored = json.loads((data_mod.plugin_data_dir("example") / "settings.json").read_text())
    assert stored == {"url": "https://new.example/path", "timeout": 60, "enabled": False}
    assert c.settings.get("timeout") == 60
    assert stat.S_IMODE((data_mod.plugin_data_dir("example") / "settings.json").stat().st_mode) == 0o600

    with pytest.raises(manifest_mod.PluginError, match="http:// or https://"):
        c.settings.set("url", "file:///etc/passwd")
    with pytest.raises(manifest_mod.PluginError, match="at least 1"):
        c.settings.set("timeout", 0)
    with pytest.raises(manifest_mod.PluginError, match="one of simple, advanced"):
        c.settings.set("mode", "other")
    with pytest.raises(data_mod.PluginDataError, match="secret"):
        c.settings.set("token", "long-enough-secret")


async def test_secrets_are_encrypted_write_only_and_removable(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    c.settings.set_secret("token", "s3cret-value")

    key_path = data_mod.instance_key_path()
    assert key_path.exists() and len(key_path.read_bytes()) == 32
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    secrets_path = data_mod.plugin_data_dir("example") / "secrets.json"
    raw = secrets_path.read_text()
    assert "s3cret-value" not in raw
    envelope = json.loads(raw)["token"]
    assert envelope["v"] == 1 and len(envelope["nonce"]) > 0 and len(envelope["ct"]) > 0
    assert stat.S_IMODE(secrets_path.stat().st_mode) == 0o600
    assert not (data_mod.plugin_data_dir("example") / "settings.json").exists()

    assert c.settings.get("token") is None
    assert c.settings.secret("token") == "s3cret-value"

    view = h.settings_view("example")
    token = next(f for f in view["fields"] if f["key"] == "token")
    assert token["set"] is True and "value" not in token and token["error"] is None

    c.settings.set_secret("token", None)
    assert c.settings.secret("token") is None
    assert json.loads(secrets_path.read_text()) == {}
    assert next(f for f in h.settings_view("example")["fields"]
                if f["key"] == "token")["set"] is False


async def test_secret_limits_and_wrong_keys(plugins_root, caplog):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    with pytest.raises(manifest_mod.PluginError, match="at least 6 characters"):
        c.settings.set_secret("token", "short")
    with pytest.raises(manifest_mod.PluginError, match="at most 4096"):
        c.settings.set_secret("token", "x" * 4097)
    with pytest.raises(data_mod.PluginDataError, match="not a secret"):
        c.settings.set_secret("url", "long-enough-secret")
    with pytest.raises(data_mod.PluginDataError, match="not a secret"):
        c.settings.secret("url")

    c.settings.set_secret("token", "s3cret-value")
    ciphertext = json.loads((data_mod.plugin_data_dir("example") / "secrets.json").read_text())["token"]["ct"]
    # Deleting the instance key makes the stored value undecryptable, with an
    # actionable error and no ciphertext in the log.
    data_mod.instance_key_path().unlink()
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert c.settings.secret("token") is None
    view_token = next(f for f in h.settings_view("example")["fields"] if f["key"] == "token")
    assert view_token["set"] is False and "set it again" in view_token["error"]
    assert ciphertext not in caplog.text

    # A ciphertext copied to another plugin has the wrong AAD.
    make_plugin(plugins_root, "other", entry=CAPTURE)
    h2 = make_host(plugins_root)
    await h2.load_all()
    dest = data_mod.plugin_data_dir("other")
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "secrets.json").write_text((data_mod.plugin_data_dir("example") / "secrets.json").read_text())
    assert h2.plugins["other"].module.c.settings.secret("token") is None


async def test_a_failed_instance_key_write_leaves_no_partial_file(plugins_root, monkeypatch):
    make_plugin(plugins_root, entry=CAPTURE)
    m = manifest_mod.load(plugins_root / "example")
    data = data_mod.PluginData("example", m.settings)

    real_write = data_mod.os.write

    def broken_write(fd, raw):
        raise OSError("disk full")

    monkeypatch.setattr(data_mod.os, "write", broken_write)
    with pytest.raises(data_mod.PluginDataError, match=r"cannot write instance\.key"):
        data.set_secret("token", "s3cret-value")
    assert not data_mod.instance_key_path().exists()

    monkeypatch.setattr(data_mod.os, "write", real_write)
    data.set_secret("token", "s3cret-value")
    assert data.secret("token") == "s3cret-value"


async def test_the_instance_key_is_created_once_under_concurrency(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    m = manifest_mod.load(plugins_root / "example")
    data = data_mod.PluginData("example", m.settings)
    barrier = threading.Barrier(2)
    errors = []

    def worker(key, value):
        try:
            barrier.wait(timeout=5)
            data.set_secret(key, value)
        except Exception as e:            # surface thread failures
            errors.append(e)

    threads = [threading.Thread(target=worker, args=("token", "first-secret")),
               threading.Thread(target=worker, args=("other", "second-secret"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)

    assert not errors and len(data_mod.instance_key_path().read_bytes()) == 32
    assert data.secret("token") == "first-secret"
    assert data.secret("other") == "second-secret"


async def test_patch_validates_updates_clears_and_never_returns_secret_values(plugins_root):
    entry = """
        events = []

        def setup(core):
            global c
            c = core
            core.on("lifecycle:settings_changed", lambda p: events.append(p))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()

    changed = h.patch_settings("example", {"timeout": 30, "token": "s3cret-value"}, [])
    assert set(changed) == {"timeout", "token"}
    await asyncio.sleep(0.05)
    events = h.plugins["example"].module.events
    assert events and events[-1]["plugin_id"] == "example"
    assert set(events[-1]["keys"]) == {"timeout", "token"}
    assert "s3cret-value" not in json.dumps(events)

    view = h.settings_view("example")
    assert [f["key"] for f in view["fields"]] == [
        "enabled", "url", "mode", "timeout", "ratio", "token", "other"]
    assert view["groups"][0]["key"] == "connection"
    assert view["actions"] == [{"key": "test", "label": "Test connection",
                                "fields": ["url", "token"]}]
    timeout = next(f for f in view["fields"] if f["key"] == "timeout")
    assert timeout["value"] == 30 and timeout["min"] == 1 and timeout["max"] == 300
    assert timeout["visible_if"] == [{"field": "mode", "equals": "advanced"}]
    assert "s3cret-value" not in json.dumps(view)

    # A blank secret means "leave unchanged"; clear deletes it.
    h.patch_settings("example", {"token": ""}, [])
    assert h.plugins["example"].module.c.settings.secret("token") == "s3cret-value"
    h.patch_settings("example", {}, ["token", "timeout"])
    assert h.plugins["example"].module.c.settings.secret("token") is None
    assert h.plugins["example"].module.c.settings.get("timeout") == 10

    with pytest.raises(data_mod.PluginDataError, match="no setting"):
        h.patch_settings("example", {"nope": 1}, [])
    with pytest.raises(manifest_mod.PluginError):
        h.patch_settings("example", {"timeout": 0}, [])


async def test_a_plugins_own_set_does_not_signal_itself_but_reaches_others(plugins_root):
    make_plugin(plugins_root, "one", entry=CAPTURE)
    other = """
        events = []

        def setup(core):
            core.on("lifecycle:settings_changed", lambda p: events.append(p))
    """
    make_plugin(plugins_root, "two", entry=other)
    h = make_host(plugins_root)
    assert await h.load_all() == ["one", "two"]
    # one listens too
    h.plugins["one"].module.c.on(
        "lifecycle:settings_changed",
        lambda p: h.plugins["one"].module.__dict__.setdefault("events", []).append(p))
    h.plugins["one"].module.c.settings.set("mode", "advanced")
    await asyncio.sleep(0.05)
    assert getattr(h.plugins["one"].module, "events", []) == []
    assert h.plugins["two"].module.events[-1] == {
        "plugin_id": "one", "keys": ["mode"]}


async def test_a_plugin_without_settings_is_refused_on_settings_calls(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE, settings="")
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    with pytest.raises(data_mod.PluginDataError, match="declares no settings"):
        c.settings.all()
    assert h.settings_view("example")["fields"] == []


# ── storage ─────────────────────────────────────────────────────────────────

async def test_storage_is_private_persistent_and_returns_copies(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    assert c.storage.get("missing", "fallback") == "fallback"
    value = {"a": [1, 2]}
    c.storage.set("prefs", value)
    value["a"].append(3)
    assert c.storage.get("prefs") == {"a": [1, 2]}
    got = c.storage.get("prefs")
    got["a"].append(4)
    assert c.storage.get("prefs") == {"a": [1, 2]}
    c.storage.set("a.key-1", True)
    assert c.storage.keys() == ["a.key-1", "prefs"]
    assert c.storage.keys("pref") == ["prefs"]

    h2 = make_host(plugins_root)
    await h2.load_all()
    assert h2.plugins["example"].module.c.storage.get("prefs") == {"a": [1, 2]}

    c.storage.delete("prefs")
    assert c.storage.get("prefs") is None
    c.storage.delete("prefs")                 # idempotent


async def test_storage_bounds_and_key_rules_are_actionable(plugins_root, monkeypatch):
    monkeypatch.setattr(data_mod, "MAX_STORAGE_VALUE_BYTES", 20)
    monkeypatch.setattr(data_mod, "MAX_STORAGE_BYTES", 40)
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c

    with pytest.raises(data_mod.PluginDataError, match="invalid storage key"):
        c.storage.set("Bad Key", 1)
    with pytest.raises(data_mod.PluginDataError, match="not JSON-serialisable"):
        c.storage.set("x", {1, 2})
    with pytest.raises(data_mod.PluginDataError, match="larger than"):
        c.storage.set("big", "x" * 30)
    c.storage.set("a", "x" * 10)
    with pytest.raises(data_mod.PluginDataError, match=r"storage\.json would exceed"):
        c.storage.set("b", "y" * 10)


async def test_storage_path_stays_in_files_and_refuses_symlink_escapes(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    storage = c.storage

    path = storage.path("cache/thing.bin")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data")
    assert path.read_bytes() == b"data"
    assert data_mod.plugin_data_dir("example") in path.parents
    for bad in ("../escape", "/etc/passwd", "a/../../escape", "", "a/\x00b"):
        with pytest.raises(data_mod.PluginDataError):
            storage.path(bad)

    files = data_mod.plugin_data_dir("example") / "files"
    outside = persistence.DATA_DIR / "outside"
    outside.mkdir()
    os.symlink(outside, files / "link")
    with pytest.raises(data_mod.PluginDataError, match="leaves the plugin's files"):
        storage.path("link/secret")



# ── actions ─────────────────────────────────────────────────────────────────

async def test_an_action_gets_public_values_and_saved_or_typed_secrets_without_saving_them(
        plugins_root):
    entry = """
        seen = []

        def handler(payload):
            seen.append(payload)
            return {"ok": payload["values"].get("url") == "https://example.com",
                    "message": "checked"}

        def setup(core):
            global c
            c = core
            core.on("action:test", handler)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()

    result = await h.run_action("example", "test", {})
    assert result == {"ok": True, "message": "checked"}

    h.plugins["example"].module.c.settings.set_secret("token", "saved-token")
    result = await h.run_action("example", "test", {})
    assert result == {"ok": True, "message": "checked"}
    payload = h.plugins["example"].module.seen[-1]
    assert payload == {"values": {"url": "https://example.com"},
                       "secrets": {"token": "saved-token"}}

    # A typed value is passed to the handler but not saved, and is registered
    # with the diagnostics scrubber.
    result = await h.run_action("example", "test",
                                {"url": "https://example.com", "token": "typed-token"})
    assert result["ok"] is True
    assert h.plugins["example"].module.seen[-1]["secrets"]["token"] == "typed-token"
    assert h.plugins["example"].module.c.settings.secret("token") == "saved-token"
    assert "typed-token" not in diagnostics.redact("value typed-token here", None)

    # A blank secret means the saved value.
    await h.run_action("example", "test", {"token": ""})
    assert h.plugins["example"].module.seen[-1]["secrets"]["token"] == "saved-token"
    with pytest.raises(manifest_mod.PluginError, match="at least 6"):
        await h.run_action("example", "test", {"token": "short"})


async def test_action_result_validation_and_missing_handler(plugins_root):
    entry = """
        def none(payload):
            return None

        def bad(payload):
            return "not a dict"

        def setup(core):
            core.on("action:test", none)
            core.on("action:other", bad)
    """
    settings = SETTINGS + """
[[settings.fields]]
key = "noop"
type = "string"
label = "Noop"
default = ""
"""
    # two actions: "test" and "other" declared
    settings = settings.replace(
        '[settings.actions.test]\nlabel = "Test connection"\nfields = ["url", "token"]\n',
        '[settings.actions.test]\nlabel = "Test connection"\nfields = []\n'
        '[settings.actions.other]\nlabel = "Other"\nfields = []\n')
    make_plugin(plugins_root, entry=entry, settings=settings)
    h = make_host(plugins_root)
    await h.load_all()

    assert await h.run_action("example", "test", {}) == {"ok": True, "message": ""}
    with pytest.raises(data_mod.PluginDataError, match="expected"):
        await h.run_action("example", "other", {})
    with pytest.raises(data_mod.PluginDataError, match="no action"):
        await h.run_action("example", "missing", {})
    await h.disable("example", "test")
    with pytest.raises(data_mod.PluginDataError, match="cannot run"):
        await h.run_action("example", "test", {})


async def test_action_failures_and_timeouts_do_not_trip_the_breaker(plugins_root):
    settings = SETTINGS.replace(
        '[settings.actions.test]\nlabel = "Test connection"\nfields = ["url", "token"]\n',
        '[settings.actions.test]\nlabel = "Slow"\nfields = []\n'
        '[settings.actions.boom]\nlabel = "Boom"\nfields = []\n')
    entry = """
        def slow(payload):
            import time
            time.sleep(0.3)
            return {"ok": True, "message": "done"}

        def boom(payload):
            raise RuntimeError("server is down")

        def setup(core):
            core.on("action:test", slow)
            core.on("action:boom", boom)
    """
    make_plugin(plugins_root, entry=entry, settings=settings)
    h = make_host(plugins_root, failure_limit=1, short_timeout=0.05, action_timeout=0.05)
    await h.load_all()

    timed_out = await h.run_action("example", "test", {})
    assert timed_out["ok"] is False and "timed out" in timed_out["message"]
    failed = await h.run_action("example", "boom", {})
    assert failed["ok"] is False and "server is down" in failed["message"]

    loaded = h.plugins["example"]
    assert loaded.state == host_mod.STARTED and loaded.running
    assert loaded.failures == {}
    assert loaded.error is None
    assert h.status()["plugins"][0]["state"] == "started"


async def test_an_optional_field_without_a_default_passes_none_to_an_action(plugins_root):
    settings = """
    [settings]
    schema = 1
    [[settings.fields]]
    key = "url"
    type = "url"
    label = "URL"
    default = "https://example.com"
    [[settings.fields]]
    key = "port"
    type = "int"
    label = "Port"
    [[settings.fields]]
    key = "label"
    type = "string"
    label = "Label"
    [[settings.fields]]
    key = "enabled"
    type = "bool"
    label = "Enabled"
    [[settings.fields]]
    key = "ratio"
    type = "float"
    label = "Ratio"
    [[settings.fields]]
    key = "mode"
    type = "choice"
    label = "Mode"
    choices = ["simple", "advanced"]
    [settings.actions.test]
    label = "Test"
    fields = ["url", "port", "label", "enabled", "ratio", "mode"]
    """
    entry = """
        seen = []

        def handler(payload):
            seen.append(payload)
            return {"ok": True, "message": "ok"}

        def setup(core):
            core.on("action:test", handler)
    """
    make_plugin(plugins_root, entry=entry, settings=settings)
    h = make_host(plugins_root)
    await h.load_all()

    result = await h.run_action("example", "test", {})
    assert result == {"ok": True, "message": "ok"}
    assert h.plugins["example"].module.seen[-1]["values"] == {
        "url": "https://example.com", "port": None, "label": None,
        "enabled": None, "ratio": None, "mode": None,
    }

    await h.run_action("example", "test", {"port": 8080, "enabled": True})
    values = h.plugins["example"].module.seen[-1]["values"]
    assert values["port"] == 8080 and values["enabled"] is True
    with pytest.raises(manifest_mod.PluginError):
        await h.run_action("example", "test", {"port": "not a number"})


# ── upgrades, downgrades, uninstall ─────────────────────────────────────────

async def test_upgrade_keeps_data_and_downgrade_leaves_a_record(plugins_root):
    entry = """
        events = []

        def setup(core):
            global c
            c = core
            core.on("lifecycle:upgrade", lambda p: events.append(dict(p)))
    """
    d = make_plugin(plugins_root, entry=entry, version="1.0.0")
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    c.settings.set("url", "https://kept.example")
    c.settings.set_secret("token", "saved-token")
    c.storage.set("note", "kept")

    (d / "plugin.toml").write_text((d / "plugin.toml").read_text().replace("1.0.0", "2.0.0"))
    h2 = make_host(plugins_root)
    assert await h2.load_all() == ["example"]
    assert h2.plugins["example"].module.events == [
        {"from": "1.0.0", "version": "2.0.0", "plugin_id": "example"}]
    c2 = h2.plugins["example"].module.c
    assert c2.settings.get("url") == "https://kept.example"
    assert c2.settings.secret("token") == "saved-token"
    assert c2.storage.get("note") == "kept"
    assert not any(r["code"] == "downgraded" for r in diagnostics.recent_records())

    (d / "plugin.toml").write_text((d / "plugin.toml").read_text().replace("2.0.0", "1.5.0"))
    h3 = make_host(plugins_root)
    assert await h3.load_all() == ["example"]
    assert h3.plugins["example"].module.events[-1]["from"] == "2.0.0"
    assert h3.plugins["example"].module.events[-1]["version"] == "1.5.0"
    downgraded = [r for r in diagnostics.recent_records()
                  if r["subsystem"] == "plugin" and r["code"] == "downgraded"]
    assert len(downgraded) == 1
    assert "downgraded from 2.0.0 to 1.5.0" in downgraded[0]["message"]
    assert h3.plugins["example"].state == host_mod.STARTED


async def test_uninstall_keeps_data_unless_remove_data_is_asked(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    h.plugins["example"].module.c.storage.set("note", "kept")
    data_dir = data_mod.plugin_data_dir("example")
    assert (data_dir / "storage.json").exists()

    await h.uninstall("example")
    assert (data_dir / "storage.json").exists()

    h2 = make_host(plugins_root)
    await h2.load_all()
    await h2.uninstall("example", remove_data=True)
    assert not data_dir.exists()


# ── diagnostics redaction ───────────────────────────────────────────────────

async def test_decrypted_secrets_are_scrubbed_from_reports_and_records(plugins_root):
    make_plugin(plugins_root, entry=CAPTURE)
    h = make_host(plugins_root)
    await h.load_all()
    c = h.plugins["example"].module.c
    c.settings.set_secret("token", "hidden-value-123")
    assert c.settings.secret("token") == "hidden-value-123"
    diagnostics.record("plugin", "probe", "talked with hidden-value-123")
    diagnostics._buffer.append("12:00:00 token hidden-value-123")
    report = diagnostics.build_report()
    assert "hidden-value-123" not in report
