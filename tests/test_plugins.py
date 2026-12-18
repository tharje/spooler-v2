"""The plugin contract, round one of #144: loading, dispatch, lifecycle, capabilities.

Every test drives the same surface a plugin sees (`core`) or the loader's own
rules; nothing reaches into a plugin's module except to read what its handlers
recorded.
"""

import asyncio
import textwrap
import time
from pathlib import Path

import pytest

import capabilities
import diagnostics
import prints
import state
from plugins import host as host_mod
from plugins import signals


class FakePrinter:
    """The shape the plugin API reads: canonical state and a capability set."""

    def __init__(self, printer_id="p1", caps=("printer.layer",)):
        self.id = printer_id
        self.name = f"Printer {printer_id}"
        self.capabilities = frozenset(caps)

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": "idle", "printing": False}


@pytest.fixture
def plugins_root(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    return root


def make_plugin(root, plugin_id="example", body="", *, version="1.0.0", requires=(),
                entry="def setup(core):\n    pass\n"):
    d = root / plugin_id
    d.mkdir()
    manifest = (
        f'id = "{plugin_id}"\nname = "Example"\nversion = "{version}"\napi_version = 1\n'
        f'entry = "plugin.py"\n'
    )
    if requires:
        manifest += "requires = [" + ", ".join(f'"{r}"' for r in requires) + "]\n"
    (d / "plugin.toml").write_text(manifest)
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    (d / "extra.py").write_text(textwrap.dedent(body))
    return d


def make_host(root, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(root, **values)


# ── loading ─────────────────────────────────────────────────────────────────

async def test_a_plugin_is_loaded_started_and_receives_a_signal(plugins_root):
    entry = """
        seen = []

        def on_start(payload):
            seen.append(payload)

        def setup(core):
            core.on("lifecycle:start", on_start)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    assert await h.load_all() == ["example"]
    loaded = h.plugins["example"]
    assert loaded.state == host_mod.STARTED
    assert loaded.module.seen and loaded.module.seen[0]["plugin_id"] == "example"


async def test_an_unknown_signal_is_refused_at_registration(plugins_root):
    entry = """
        def setup(core):
            core.on("event:not_a_thing", lambda payload: None)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    assert loaded.state == host_mod.DISABLED         # setup started, so it is disabled
    assert "no event 'not_a_thing'" in (loaded.error or "")


async def test_a_plugin_without_setup_is_refused(plugins_root):
    make_plugin(plugins_root, entry="value = 1\n")
    h = make_host(plugins_root)
    await h.load_all()
    assert h.plugins["example"].state == host_mod.FAILED
    assert "no setup(core)" in (h.plugins["example"].error or "")


async def test_a_forbidden_import_is_refused(plugins_root):
    make_plugin(plugins_root, entry="import state\n\ndef setup(core):\n    pass\n")
    h = make_host(plugins_root)
    await h.load_all()
    assert h.plugins["example"].state == host_mod.FAILED
    assert "core only" in (h.plugins["example"].error or "")


async def test_plugins_load_in_the_order_their_requirements_ask_for(plugins_root):
    order = str(plugins_root / "order.txt")
    make_plugin(plugins_root, "alpha", version="1.0.0",
                entry=f"def setup(core):\n    open({order!r}, 'a').write('a')")
    make_plugin(plugins_root, "beta", requires=["plugin:alpha"], version="1.0.0",
                entry=f"def setup(core):\n    open({order!r}, 'a').write('b')")
    h = make_host(plugins_root)
    assert await h.load_all() == ["alpha", "beta"]
    assert (plugins_root / "order.txt").read_text() == "ab"


async def test_a_cycle_is_refused(plugins_root):
    make_plugin(plugins_root, "alpha", requires=["plugin:beta"])
    make_plugin(plugins_root, "beta", requires=["plugin:alpha"])
    h = make_host(plugins_root)
    assert await h.load_all() == []
    assert any("cycle" in error for _, error in h.errors)


async def test_a_missing_plugin_dependency_is_refused(plugins_root):
    make_plugin(plugins_root, "beta", requires=["plugin:alpha"])
    h = make_host(plugins_root)
    assert await h.load_all() == []
    assert any("not installed" in error for _, error in h.errors)


async def test_a_refused_manifest_is_a_record_and_a_status_entry(plugins_root):
    """A directory that never becomes a plugin is still visible without the log."""
    (plugins_root / "broken").mkdir()
    (plugins_root / "broken" / "plugin.toml").write_text('id = "broken"\n')
    h = make_host(plugins_root)

    await h.load_all()

    refused = h.status()["refused"]
    assert [entry["directory"] for entry in refused] == ["broken"]
    assert refused[0]["state"] == "refused" and refused[0]["id"] is None
    assert "has no 'name'" in refused[0]["error"]
    record = diagnostics.recent_records()[-1]
    assert (record["subsystem"], record["code"]) == ("plugin", "refused")
    assert "broken" in record["message"]
    # The report is pasted into public issues: no local path.
    assert str(plugins_root) not in record["message"]


async def test_a_failed_load_is_a_record_and_a_status_entry(plugins_root):
    make_plugin(plugins_root, entry="raise RuntimeError('boom at import')\n"
                                   "\ndef setup(core):\n    pass\n")
    h = make_host(plugins_root)

    await h.load_all()

    plugin = h.status()["plugins"][0]
    assert plugin["id"] == "example" and plugin["directory"] == "example"
    assert plugin["state"] == "failed"
    assert "boom at import" in plugin["error"]
    assert h.status()["refused"] == []
    record = diagnostics.recent_records()[-1]
    assert (record["subsystem"], record["code"]) == ("plugin", "load_failed")
    assert record["message"].startswith("example:")     # the record names the plugin
    assert "boom at import" in record["message"]


async def test_a_plugin_error_never_carries_the_users_home(plugins_root):
    secret = Path.home() / "private" / "orders.gcode"
    make_plugin(plugins_root, entry=(
        "def setup(core):\n"
        f"    raise FileNotFoundError(2, 'No such file', {str(secret)!r})\n"))
    h = make_host(plugins_root)

    await h.load_all()

    record = diagnostics.recent_records()[-1]
    assert str(Path.home()) not in record["message"]
    assert "<home>" in record["message"]


async def test_the_breaker_is_a_record_and_a_disabled_status(plugins_root):
    entry = """
        def boom(payload):
            raise RuntimeError("nope")

        def on_stop(payload):
            pass

        def setup(core):
            core.on("event:print_started", boom)
            core.on("lifecycle:stop", on_stop)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=2)
    await h.load_all()

    await h.dispatch("event:print_started", {"printer_id": "p1"})
    await h.dispatch("event:print_started", {"printer_id": "p1"})

    plugin = h.status()["plugins"][0]
    assert plugin["state"] == "disabled"
    assert "nope" in (plugin["error"] or "")
    record = diagnostics.recent_records()[-1]
    assert (record["subsystem"], record["code"]) == ("plugin", "disabled")
    assert "nope" in record["message"]


async def test_a_failed_start_step_keeps_the_handlers_own_error(plugins_root):
    """The status says why, not only that a lifecycle step failed."""
    entry = """
        def boom(payload):
            raise RuntimeError("no start")

        def setup(core):
            core.on("lifecycle:start", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)

    assert await h.load_all() == []

    plugin = h.status()["plugins"][0]
    assert plugin["state"] == "disabled"
    assert "no start" in (plugin["error"] or "")
    record = diagnostics.recent_records()[-1]
    assert (record["subsystem"], record["code"]) == ("plugin", "disabled")
    assert "no start" in record["message"]


async def test_a_cycle_leaves_every_plugin_it_breaks_visible(plugins_root):
    make_plugin(plugins_root, "alpha", requires=["plugin:beta"])
    make_plugin(plugins_root, "beta", requires=["plugin:alpha"])
    h = make_host(plugins_root)

    assert await h.load_all() == []

    refused = {entry["directory"]: entry["error"] for entry in h.status()["refused"]}
    assert set(refused) == {"alpha", "beta"}
    assert "cycle" in refused["beta"] and "cannot start" in refused["alpha"]


async def test_a_dependent_of_a_missing_plugin_is_visible_too(plugins_root):
    make_plugin(plugins_root, "alpha", requires=["plugin:beta"])
    make_plugin(plugins_root, "beta", requires=["plugin:gamma"])
    h = make_host(plugins_root)

    await h.load_all()

    refused = {entry["directory"]: entry["error"] for entry in h.status()["refused"]}
    assert set(refused) == {"alpha", "beta"}
    assert "cannot start" in refused["alpha"]
    assert "not installed" in refused["beta"]


async def test_a_discovery_failure_is_a_record_and_a_status_entry(plugins_root, monkeypatch):
    h = make_host(plugins_root)

    def unreadable():
        raise PermissionError(13, "Permission denied", str(plugins_root))

    monkeypatch.setattr(h, "_discover", unreadable)

    assert await h.load_all() == []

    assert h.status()["refused"][0]["directory"] == "plugins"
    record = diagnostics.recent_records()[-1]
    assert (record["subsystem"], record["code"]) == ("plugin", "discovery_failed")
    assert str(plugins_root) not in record["message"]


async def test_uninstall_drops_the_plugins_failure_from_the_status(plugins_root):
    make_plugin(plugins_root, entry="value = 1\n")       # no setup: failed
    h = make_host(plugins_root)
    await h.load_all()

    await h.uninstall("example")

    status = h.status()
    assert status["plugins"] == [] and status["refused"] == []


async def test_a_running_plugin_does_not_keep_a_transient_failure(plugins_root):
    entry = """
        calls = []

        def flaky(payload):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("once")

        def setup(core):
            core.on("event:print_started", flaky)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=2)
    await h.load_all()

    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert "once" in (h.status()["plugins"][0]["error"] or "")

    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.status()["plugins"][0]["error"] is None


async def test_one_handlers_success_does_not_hide_another_that_always_fails(plugins_root):
    """The breaker counts per handler: a healthy event must not reset a broken one."""
    entry = """
        def fine(payload):
            pass

        def broken(payload):
            raise RuntimeError("never works")

        def setup(core):
            core.on("event:print_started", fine)
            core.on("event:print_paused", broken)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=2)
    await h.load_all()

    for _ in range(2):
        await h.dispatch("event:print_started", {"printer_id": "p1"})
        await h.dispatch("event:print_paused", {"printer_id": "p1"})

    assert h.plugins["example"].state == host_mod.DISABLED
    assert "never works" in (h.status()["plugins"][0]["error"] or "")
    disabled = [r for r in diagnostics.recent_records()
                if r["subsystem"] == "plugin" and r["code"] == "disabled"]
    assert len(disabled) == 1 and "never works" in disabled[0]["message"]


async def test_a_lifecycle_failure_records_the_disable_once(plugins_root):
    entry = """
        def boom(payload):
            raise RuntimeError("no start")

        def setup(core):
            core.on("lifecycle:start", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=1)          # the first failure disables

    assert await h.load_all() == []

    disabled = [r for r in diagnostics.recent_records()
                if r["subsystem"] == "plugin" and r["code"] == "disabled"]
    assert len(disabled) == 1
    assert h.status()["plugins"][0]["state"] == "disabled"


async def test_a_success_after_the_breaker_keeps_a_disabled_plugins_reason(plugins_root):
    """A call that was in flight when the breaker tripped may finish; it must
    not erase the state that the plugin was disabled for."""
    entry = """
        import asyncio

        async def handler(payload):
            if payload.get("fail"):
                raise RuntimeError("already disabled")
            await asyncio.sleep(0.2)

        def setup(core):
            core.on("event:print_started", handler)
            core.on("event:print_paused", handler)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=1)
    await h.load_all()

    in_flight = asyncio.create_task(
        h.dispatch("event:print_started", {"printer_id": "p1"}))
    await asyncio.sleep(0.05)                                  # still running
    await h.dispatch("event:print_paused", {"printer_id": "p1", "fail": True})
    assert h.plugins["example"].state == host_mod.DISABLED

    await in_flight

    assert h.plugins["example"].state == host_mod.DISABLED
    assert "already disabled" in (h.status()["plugins"][0]["error"] or "")


async def test_install_then_upgrade_follows_the_marker(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.on("lifecycle:install", lambda p: seen.append(("install", p["version"])))
            core.on("lifecycle:upgrade", lambda p: seen.append(("upgrade", p["from"], p["version"])))
    """
    d = make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    assert h.plugins["example"].module.seen == [("install", "1.0.0")]

    # a new version of the same plugin
    (d / "plugin.toml").write_text((d / "plugin.toml").read_text().replace("1.0.0", "1.1.0"))
    h2 = make_host(plugins_root)
    await h2.load_all()
    assert h2.plugins["example"].module.seen == [("upgrade", "1.0.0", "1.1.0")]


# ── dispatch, timeouts, breaker ─────────────────────────────────────────────

async def test_a_failing_handler_disables_the_plugin_after_the_limit(plugins_root):
    entry = """
        calls = []

        def boom(payload):
            calls.append(1)
            raise RuntimeError("nope")

        def setup(core):
            core.on("event:print_started", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, failure_limit=2)
    await h.load_all()
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.plugins["example"].state == host_mod.STARTED
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.plugins["example"].state == host_mod.DISABLED
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert len(h.plugins["example"].module.calls) == 2      # no delivery once disabled


async def test_a_slow_sync_handler_does_not_delay_another_plugin(plugins_root):
    slow = """
        import time
        handled = []

        def slow(payload):
            time.sleep(0.5)
            handled.append(True)

        def setup(core):
            core.on("event:print_started", slow)
    """
    fast = """
        handled = []

        def setup(core):
            core.on("event:print_started", lambda payload: handled.append(True))
    """
    make_plugin(plugins_root, "slow", entry=slow)
    make_plugin(plugins_root, "fast", entry=fast)
    h = make_host(plugins_root, short_timeout=0.2)
    await h.load_all()
    started = time.monotonic()
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.plugins["fast"].module.handled == [True]
    assert h.plugins["slow"].module.handled == []
    assert list(h.plugins["slow"].failures.values()) == [1]   # the timeout is counted
    assert time.monotonic() - started < 0.5


async def test_an_async_handler_gets_the_same_deadline(plugins_root):
    entry = """
        import asyncio

        async def slow(payload):
            await asyncio.sleep(1)

        def setup(core):
            core.on("event:print_started", slow)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, short_timeout=0.05)
    await h.load_all()
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.plugins["example"].failures == {h.plugins["example"].module.slow: 1}


# ── core reads, capabilities, activation ────────────────────────────────────

async def test_reads_are_snapshots_and_cannot_mutate_core_state(plugins_root, monkeypatch):
    printer = FakePrinter("p1", caps=("printer.layer",))
    monkeypatch.setattr(state, "printers", {"p1": printer})
    entry = """
        printers_api = []
        states = []

        def on_start(payload):
            listed = printers_api[0].list()
            listed[0]["name"] = "changed"
            states.append(printers_api[0].get("p1")["name"])

        def setup(core):
            printers_api.append(core.printers)
            core.on("lifecycle:start", on_start)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    assert h.plugins["example"].module.states == ["Printer p1"]


async def test_capabilities_carry_every_registry_name(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p1": FakePrinter("p1", caps=("printer.layer",))})
    h = make_host(None)
    caps = h.capabilities_of("p1")
    assert set(caps) == set(capabilities.CAPABILITIES)
    assert caps["printer.layer"] is True
    assert caps["printer.light"] is False
    assert caps["file.pauses_by_layer"] is None


async def test_the_activation_report_names_the_missing_capability(monkeypatch):
    monkeypatch.setattr(state, "printers", {
        "p1": FakePrinter("p1", caps=("printer.layer",)),
        "p2": FakePrinter("p2", caps=("printer.upload",)),
    })
    h = make_host(None)
    h.plugins["example"] = host_mod.LoadedPlugin(
        manifest=host_mod.manifest_mod.Manifest(
            id="example", name="Example", version="1.0.0", api_version=1,
            entry="plugin.py", requires=("printer.layer",), directory=None))
    report = h.activation("example")
    assert report["supported"] == ["p1"]
    assert report["unsupported"] == [{"printer_id": "p2", "missing": ["printer.layer"]}]
    assert report["none"] is False


async def test_no_matching_printer_is_none(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p2": FakePrinter("p2", caps=("printer.upload",))})
    h = make_host(None)
    h.plugins["example"] = host_mod.LoadedPlugin(
        manifest=host_mod.manifest_mod.Manifest(
            id="example", name="Example", version="1.0.0", api_version=1,
            entry="plugin.py", requires=("printer.layer",), directory=None))
    assert h.activation("example")["none"] is True


async def test_a_print_change_reaches_the_plugin(plugins_root):
    entry = """
        changes = []

        def setup(core):
            core.prints.on_change(lambda payload: changes.append(payload))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    prints.notify("p1", "h1")
    for _ in range(50):
        if h.plugins["example"].module.changes:
            break
        await asyncio.sleep(0.01)
    assert h.plugins["example"].module.changes == [{"printer_id": "p1", "print_id": "h1"}]


# ── lifecycle: suspend, resume, stop ────────────────────────────────────────

async def test_suspension_stops_delivery_refuses_core_and_cancels_tasks(plugins_root):
    entry = """
        import asyncio

        seen = []
        task = None

        async def forever():
            await asyncio.sleep(60)

        def setup(core):
            core.on("event:print_started", lambda payload: seen.append(payload))
            global task
            task = core.tasks.spawn(forever())
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert loaded.module.seen

    await h.suspend("example")
    assert loaded.state == host_mod.SUSPENDED
    await asyncio.sleep(0)
    assert loaded.module.task.cancelled()
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert len(loaded.module.seen) == 1
    with pytest.raises(host_mod.PluginSuspended):
        loaded.core.prints.recent()

    await h.resume("example")
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert len(loaded.module.seen) == 2
    assert loaded.core.prints.recent() is not None


async def test_stop_refuses_core_calls(plugins_root):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    await h.stop("example")
    assert loaded.state == host_mod.STOPPED
    with pytest.raises(host_mod.PluginSuspended):
        loaded.core.printers.list()


# ── the bus and startup ─────────────────────────────────────────────────────

async def test_channels_wire_forwards_events_and_startup_to_the_host(plugins_root, monkeypatch):
    """The assembly: channels.wire() is what connects the bus to the plugins."""
    from notify import channels
    from plugins import host as host_mod
    entry = """
        seen = []

        def setup(core):
            core.on("event:print_started", lambda payload: seen.append(("print", payload["data"])))
            core.on("event:startup_complete", lambda payload: seen.append(("startup", None)))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    monkeypatch.setattr(host_mod, "host", h)
    state.reset_subscriptions()
    channels.wire()
    try:
        state.publish("print_started", printer_id="p1", data={"print_id": "h1"})
        for _ in range(50):
            if ("print", {"print_id": "h1"}) in h.plugins["example"].module.seen:
                break
            await asyncio.sleep(0.01)
        state.publish("startup_complete")          # what server.py does once loaded
        for _ in range(50):
            if ("startup", None) in h.plugins["example"].module.seen:
                break
            await asyncio.sleep(0.01)
    finally:
        state.reset_subscriptions()
    assert h.plugins["example"].module.seen == [("print", {"print_id": "h1"}), ("startup", None)]


# ── the example plugin and the fake host ────────────────────────────────────

async def test_the_example_plugin_loads_and_is_started(plugins_root):
    import shutil
    from pathlib import Path
    source = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "print-log"
    shutil.copytree(source, plugins_root / "print-log")
    h = make_host(plugins_root)
    assert await h.load_all() == ["print-log"]
    await h.dispatch("event:print_started", {"printer_id": "p1", "data": {"print_id": "h1"}})
    assert h.plugins["print-log"].state == host_mod.STARTED


async def test_the_fake_host_drives_a_plugin_without_spooler(tmp_path):
    from plugins.testing import FakeHost
    entry = tmp_path / "plugin.py"
    entry.write_text(textwrap.dedent("""
        seen = []

        def setup(core):
            core.on("event:print_started", lambda payload: seen.append(payload["data"]))

    """))
    host = FakeHost(printers=[{"id": "p1", "name": "Bench",
                               "capabilities": ["printer.layer"]}])
    module = host.load(entry)
    await host.emit("event:print_started", {"printer_id": "p1", "data": {"print_id": "h1"}})
    assert module.seen == [{"print_id": "h1"}]
    assert host.printers.capabilities("p1")["printer.layer"] is True
    assert host.printers.capabilities("p1")["printer.light"] is False
    await host.close()


# ── the rest of the round-one contract ─────────────────────────────────────

async def test_a_sync_handler_that_returns_a_coroutine_is_awaited(plugins_root):
    entry = """
        seen = []

        async def inner(payload):
            seen.append(True)

        def setup(core):
            core.on("event:print_started", lambda payload: inner(payload))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    await h.dispatch("event:print_started", {"printer_id": "p1"})
    assert h.plugins["example"].module.seen == [True]


async def test_disabling_runs_the_stop_signal_and_cancels_tasks(plugins_root):
    entry = """
        import asyncio
        seen = []
        task = None

        def setup(core):
            core.on("lifecycle:stop", lambda payload: seen.append(payload["reason"]))
            global task
            task = core.tasks.spawn(asyncio.sleep(60))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    await h.disable("example", "test")
    assert loaded.state == host_mod.DISABLED
    assert loaded.module.seen == ["test"]
    await asyncio.sleep(0)
    assert loaded.module.task.cancelled()


async def test_uninstall_stops_tells_the_plugin_and_unloads(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.on("lifecycle:stop", lambda payload: seen.append("stop"))
            core.on("lifecycle:uninstall", lambda payload: seen.append("uninstall"))
    """
    directory = make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    await h.uninstall("example")
    assert h.plugins.get("example") is None          # unloaded
    assert directory.exists()                         # files stay unless asked
    assert h.errors == []


async def test_suspension_carries_its_reason_and_clears_on_resume(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.on("lifecycle:suspend", lambda payload: seen.append(payload["reason"]))
            core.on("lifecycle:resume", lambda payload: seen.append("resumed"))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    await h.suspend("example", "an upgrade is running")
    assert h.plugins["example"].suspended_reason == "an upgrade is running"
    assert h.plugins["example"].module.seen == ["an upgrade is running"]
    await h.resume("example")
    assert h.plugins["example"].suspended_reason is None
    assert h.plugins["example"].module.seen == ["an upgrade is running", "resumed"]


async def test_printers_changed_reaches_the_plugin(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.on("lifecycle:printers_changed", lambda payload: seen.append("printers"))
            core.on("lifecycle:capabilities_changed", lambda payload: seen.append("capabilities"))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    await h.printers_changed()
    assert h.plugins["example"].module.seen == ["printers", "capabilities"]


async def test_a_malformed_payload_is_refused_before_delivery(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.on("lifecycle:start", lambda payload: seen.append(payload))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    with pytest.raises(signals.BadPayload):
        await h.dispatch("lifecycle:start", {})


async def test_two_directories_with_one_id_are_refused(plugins_root):
    make_plugin(plugins_root, "example")
    other = plugins_root / "duplicate"
    other.mkdir()
    (other / "plugin.toml").write_text('id = "example"\nname = "Dup"\nversion = "1.0.0"\n'
                                       'api_version = 1\nentry = "plugin.py"\n')
    (other / "plugin.py").write_text("def setup(core):\n    pass\n")
    h = make_host(plugins_root)
    assert await h.load_all() == ["example"]
    assert any("also declared by" in error for _, error in h.errors)


async def test_a_print_change_inside_the_window_is_delivered_once_more(plugins_root):
    entry = """
        seen = []

        def setup(core):
            core.printers.on_change(lambda payload: seen.append(payload["printer_id"]))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root, printer_change_every=0.05)
    await h.load_all()
    monkeypatch_printers = {"p1": FakePrinter("p1")}
    state.printers.update(monkeypatch_printers)
    try:
        await h._forward_status({"printer_id": "p1"})     # delivered now
        await h._forward_status({"printer_id": "p1"})     # inside the window: scheduled
        assert h.plugins["example"].module.seen == ["p1"]
        for _ in range(50):
            if len(h.plugins["example"].module.seen) == 2:
                break
            await asyncio.sleep(0.01)
        assert h.plugins["example"].module.seen == ["p1", "p1"]
    finally:
        state.printers.clear()


# ── the 2026-12-14 review: required lifecycle steps, canonical state, bounds ──

async def test_a_failing_install_disables_the_plugin(plugins_root):
    entry = """
        def boom(payload):
            raise RuntimeError("no install")

        def setup(core):
            core.on("lifecycle:install", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    assert await h.load_all() == []
    loaded = h.plugins["example"]
    assert loaded.state == host_mod.DISABLED
    assert "lifecycle:install failed" in loaded.error


async def test_a_failing_start_disables_the_plugin(plugins_root):
    entry = """
        def boom(payload):
            raise RuntimeError("no start")

        def setup(core):
            core.on("lifecycle:start", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    assert await h.load_all() == []
    loaded = h.plugins["example"]
    assert loaded.state == host_mod.DISABLED
    assert "lifecycle:start failed" in loaded.error


async def test_a_failing_stop_still_reaches_stopped(plugins_root):
    """A stop handler may not abort the transition; the plugin is stopped anyway."""
    entry = """
        def boom(payload):
            raise RuntimeError("no stop")

        def setup(core):
            core.on("lifecycle:stop", boom)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    await h.stop("example")
    assert h.plugins["example"].state == host_mod.STOPPED


class RichPrinter(FakePrinter):
    """A printer whose to_dict() has protocol keys the plugin API must not pass on."""

    def __init__(self, printer_id="p1"):
        super().__init__(printer_id, caps=("printer.layer",))
        self.limits = {"max_x": 220}
        self.source = None

    def to_dict(self):
        self.source = {
            **super().to_dict(), "nozzle_temp": 200,
            "ip": "10.0.0.9", "mainboard_id": "serial-1",
            "attrs": {"BrandName": "Elegoo"}, "camera_url": "http://printer/cam",
            "status": {"TempOfNozzle": 200}, "limits": self.limits,
        }
        return self.source


async def test_plugins_get_canonical_printers_and_deep_snapshots(plugins_root, monkeypatch):
    printer = RichPrinter("p1")
    monkeypatch.setattr(state, "printers", {"p1": printer})
    entry = """
        got = []

        def on_start(payload):
            d = apis[0].get("p1")
            d["limits"]["max_x"] = 1
            got.append(d)

        def setup(core):
            apis.append(core.printers)
            core.on("lifecycle:start", on_start)
    """
    make_plugin(plugins_root, entry="apis = []\n" + textwrap.dedent(entry))
    h = make_host(plugins_root)
    await h.load_all()
    got = h.plugins["example"].module.got[0]
    for raw in ("ip", "mainboard_id", "attrs", "camera_url", "status"):
        assert raw not in got
    assert got["nozzle_temp"] == 200 and got["name"] == "Printer p1"
    # The plugin's mutation must not reach the live state, nor the next snapshot.
    assert printer.limits == {"max_x": 220}
    assert (printer.to_dict())["limits"] == {"max_x": 220}


async def test_an_unknown_printer_gets_every_capability_as_none(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    h = make_host(None)
    caps = h.capabilities_of("gone")
    assert set(caps) == set(capabilities.CAPABILITIES)
    assert all(value is None for value in caps.values())


async def test_an_event_without_its_printer_is_refused(plugins_root):
    make_plugin(plugins_root)
    h = make_host(plugins_root)
    await h.load_all()
    with pytest.raises(signals.BadPayload):
        await h.dispatch("event:print_started", {})


async def test_a_slow_printer_change_does_not_add_its_deadline_to_the_next(plugins_root):
    """Both plugins are due for the same status: their deadlines run together."""
    def slow_plugin():
        return """
            import time
            seen = []

            def slow(payload):
                time.sleep(0.3)
                seen.append(payload["printer_id"])

            def setup(core):
                core.printers.on_change(slow)
        """
    make_plugin(plugins_root, "one", entry=slow_plugin())
    make_plugin(plugins_root, "two", entry=slow_plugin())
    h = make_host(plugins_root, short_timeout=2.0, printer_change_every=0)
    await h.load_all()
    started = time.monotonic()
    await h._forward_status({"printer_id": "p1"})
    assert time.monotonic() - started < 0.5      # two 0.3 s handlers, in parallel
    assert h.plugins["one"].module.seen == ["p1"]
    assert h.plugins["two"].module.seen == ["p1"]


async def test_suspend_cancels_a_pending_print_change(plugins_root):
    entry = """
        import asyncio
        seen = []

        async def slow(payload):
            await asyncio.sleep(5)
            seen.append(payload)

        def setup(core):
            core.prints.on_change(slow)
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    prints.notify("p1", "h1")
    await asyncio.sleep(0)
    assert loaded.tasks, "the pending delivery must be tracked"
    pending = list(loaded.tasks)
    await h.suspend("example")
    await asyncio.sleep(0)
    assert all(task.cancelled() for task in pending)
    assert loaded.module.seen == []


# ── hot load, reload and a full stop (#324) ─────────────────────────────────

async def test_load_one_adds_a_plugin_without_touching_the_others(plugins_root):
    make_plugin(plugins_root, "alpha", entry="seen = []\ndef setup(core):\n    seen.append('a')\n")
    h = make_host(plugins_root)
    await h.load_all()

    beta = make_plugin(plugins_root, "beta",
                       entry="seen = []\ndef setup(core):\n    seen.append('b')\n")
    loaded = await h.load_one(beta)

    assert loaded.id == "beta" and loaded.state == host_mod.STARTED
    assert set(h.plugins) == {"alpha", "beta"}
    assert h.plugins["alpha"].state == host_mod.STARTED
    assert h.plugins["beta"].module.seen == ["b"]


async def test_load_one_refuses_a_duplicate_id_and_a_missing_plugin_requirement(plugins_root):
    make_plugin(plugins_root, "alpha")
    h = make_host(plugins_root)
    await h.load_all()
    duplicate = make_plugin(plugins_root, "other")
    (duplicate / "plugin.toml").write_text(
        (duplicate / "plugin.toml").read_text().replace('id = "other"', 'id = "alpha"'))
    with pytest.raises(host_mod.PluginLoadError, match="already installed"):
        await h.load_one(duplicate)

    dependent = make_plugin(plugins_root, "needs", requires=["plugin:missing"])
    with pytest.raises(host_mod.PluginLoadError, match="not installed"):
        await h.load_one(dependent)
    assert "needs" not in h.plugins


async def test_stop_cancels_and_awaits_in_flight_handlers_and_tasks(plugins_root):
    entry = """
        import asyncio
        started = set()
        async def slow(payload):
            started.add(1)
            await asyncio.sleep(60)
            started.add("after")
        def setup(core):
            core.on("event:print_started", slow)
            core.tasks.spawn(asyncio.sleep(60))
    """
    make_plugin(plugins_root, entry=entry)
    h = make_host(plugins_root)
    await h.load_all()
    loaded = h.plugins["example"]
    assert loaded.module.started == set()
    in_flight = asyncio.create_task(
        h.dispatch("event:print_started", {"printer_id": "p1"}))
    for _ in range(50):
        if loaded.module.started:
            break
        await asyncio.sleep(0.01)
    assert loaded.module.started == {1}
    task = next(iter(loaded.tasks))

    await h.stop("example")

    assert loaded.state == host_mod.STOPPED
    assert in_flight.done() and task.cancelled()
    assert loaded.module.started == {1}


async def test_reload_upgrades_in_place_without_a_restart(plugins_root):
    d = make_plugin(plugins_root, "example", version="1.0.0", entry="""
        import asyncio
        seen = []
        async def slow(payload):
            seen.append(("old", payload["printer_id"]))
            await asyncio.sleep(60)
            seen.append(("old-done", payload["printer_id"]))
        def on_stop(payload):
            seen.append(("stop", payload.get("reason")))
        def setup(core):
            core.on("event:print_started", slow)
            core.on("lifecycle:stop", on_stop)
    """)
    other = make_plugin(plugins_root, "other",
                        entry="def setup(core):\n    pass\n")
    h = make_host(plugins_root)
    await h.load_all()
    old = h.plugins["example"].module
    in_flight = asyncio.create_task(
        h.dispatch("event:print_started", {"printer_id": "p1"}))
    for _ in range(50):
        if old.seen:
            break
        await asyncio.sleep(0.01)

    (d / "plugin.toml").write_text((d / "plugin.toml").read_text().replace("1.0.0", "1.1.0"))
    (d / "plugin.py").write_text(textwrap.dedent("""
        seen = []
        def setup(core):
            core.on("lifecycle:upgrade", lambda p: seen.append(("upgrade", p["from"], p["version"])))
            core.on("event:print_started", lambda p: seen.append(("new", p["printer_id"])))
    """))
    loaded = await h.reload("example")
    await in_flight
    await h.dispatch("event:print_started", {"printer_id": "p2"})

    assert loaded.state == host_mod.STARTED and loaded.manifest.version == "1.1.0"
    assert loaded.module.seen == [("upgrade", "1.0.0", "1.1.0"), ("new", "p2")]
    assert ("old-done", "p1") not in old.seen
    assert ("stop", None) in old.seen or any(item[0] == "stop" for item in old.seen)
    assert h.plugins["other"].state == host_mod.STARTED
    assert other.exists()


async def test_reload_of_an_unknown_plugin_is_refused(plugins_root):
    h = make_host(plugins_root)
    with pytest.raises(host_mod.PluginNotFound):
        await h.reload("missing")
