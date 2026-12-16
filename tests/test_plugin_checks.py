"""The print-start check contract: a plugin can refuse a start before it runs."""

import asyncio
import json
import textwrap
import threading
import time

import pytest

import diagnostics
import features
import job_queue
import persistence
import printer_actions
import state
import uploads
import users
import ws_handler
from plugins import checks
from plugins import host as host_mod


CHECK = '[[check]]\nname = "print_start"\npermission = "print.start"\n'
PERMS = frozenset(users.PERMISSION_KEYS)


@pytest.fixture(autouse=True)
def clear_diagnostics():
    diagnostics.clear_records()
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    yield


def write_plugin(root, entry, plugin_id="example", extra=CHECK):
    d = root / plugin_id
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(
        f'id = "{plugin_id}"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        f'entry = "plugin.py"\n{extra}')
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    return d


def make_host(root, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(root, **values)


def plugin_root():
    root = persistence.DATA_DIR / "plugins"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ── the host gate ───────────────────────────────────────────────────────────

async def test_a_declared_check_gets_the_request_and_blocks(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        seen = []
        def check(payload):
            seen.append(payload)
            return {"ok": False, "reason": "Plate is not clear"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    assert await h.load_all() == ["example"]

    reason = await h.check_print_start(
        printer_id="p1", source="queue", job_id="j1", print_id="h1",
                                     permissions=PERMS)

    assert reason == "Plate is not clear"
    assert h.plugins["example"].module.seen == [
        {"printer_id": "p1", "source": "queue", "job_id": "j1", "print_id": "h1"}]


async def test_an_ok_check_allows_the_start_and_omits_unknown_ids(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        seen = []
        def check(payload):
            seen.append(payload)
            return {"ok": True, "reason": ""}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS) is None
    assert h.plugins["example"].module.seen == [
        {"printer_id": "p1", "source": "direct"}]


async def test_checks_run_in_parallel_and_do_not_wait_for_a_slow_one(tmp_path):
    root = plugin_root()
    markers = tmp_path / "markers"
    markers.mkdir()

    def entry(name, other):
        return f"""
            import asyncio
            from pathlib import Path
            DIR = Path({str(markers)!r})
            async def check(payload):
                (DIR / {name!r}).write_text("1")
                for _ in range(100):
                    if (DIR / {other!r}).exists():
                        return {{"ok": True, "reason": ""}}
                    await asyncio.sleep(0.005)
                return {{"ok": False, "reason": {name!r} + " ran alone"}}
            def setup(core):
                core.on("check:print_start", check)
        """
    write_plugin(root, entry("alpha", "beta"), plugin_id="alpha")
    write_plugin(root, entry("beta", "alpha"), plugin_id="beta")
    h = make_host(root, short_timeout=1.0)
    await h.load_all()

    started = time.monotonic()
    reason = await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS)

    assert reason is None
    assert time.monotonic() - started < 0.4


async def test_every_check_runs_and_the_first_blocking_reason_wins(tmp_path):
    root = plugin_root()
    for pid, answer in (("beta", '{"ok": False, "reason": "beta says no"}'),
                        ("alpha", '{"ok": False, "reason": "alpha says no"}')):
        write_plugin(root, f"""
            calls = []
            def check(payload):
                calls.append(payload["source"])
                return {answer}
            def setup(core):
                core.on("check:print_start", check)
        """, plugin_id=pid)
    h = make_host(root)
    await h.load_all()

    reason = await h.check_print_start(printer_id="p1", source="upload", permissions=PERMS)

    assert reason == "alpha says no"
    assert h.plugins["alpha"].module.calls == ["upload"]
    assert h.plugins["beta"].module.calls == ["upload"]


async def test_a_check_only_runs_for_callers_with_its_declared_permission(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        calls = []
        def check(payload):
            calls.append(payload)
            return {"ok": False, "reason": "no"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="direct",
                                     permissions={"view"}) is None
    assert h.plugins["example"].module.calls == []
    assert await h.check_print_start(printer_id="p1", source="direct",
                                     permissions={"print.start"}) == "no"
    assert await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS) == "no"


async def test_a_check_timeout_fails_open_and_is_recorded(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        import asyncio
        async def check(payload):
            await asyncio.sleep(1)
            return {"ok": False, "reason": "too late"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root, short_timeout=0.05)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None
    assert h.plugins["example"].state == host_mod.STARTED
    records = diagnostics.recent_records()
    failed = [r for r in records if r["code"] == "check_failed"]
    assert failed and "example" in failed[-1]["message"]
    assert "timed out" in failed[-1]["message"]


async def test_a_check_exception_fails_open_and_is_recorded(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        def check(payload):
            raise RuntimeError("boom in check")
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None
    failed = [r for r in diagnostics.recent_records() if r["code"] == "check_failed"]
    assert failed and "boom in check" in failed[-1]["message"]


@pytest.mark.parametrize("answer, message", [
    ("None", "object"),
    ("{'ok': 'yes', 'reason': 'x'}", "true or false"),
    ("{'ok': False}", "reason"),
    ("{'ok': False, 'reason': '   '}", "reason"),
    ("{'ok': False, 'reason': 5}", "reason"),
])
async def test_invalid_check_results_fail_open_and_are_recorded(tmp_path, answer, message):
    root = plugin_root()
    write_plugin(root, f"""
        def check(payload):
            return {answer}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root, failure_limit=10)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None
    failed = [r for r in diagnostics.recent_records() if r["code"] == "check_failed"]
    assert failed and message in failed[-1]["message"]


async def test_invalid_check_results_count_toward_the_breaker(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        def check(payload):
            return {"ok": "sometimes"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root, failure_limit=2)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None
    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None

    assert h.plugins["example"].state == host_mod.DISABLED
    assert await h.check_print_start(printer_id="p1", source="queue", permissions=PERMS) is None


async def test_a_suspended_or_disabled_plugin_does_not_block(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        calls = []
        def check(payload):
            calls.append(payload["source"])
            return {"ok": False, "reason": "no"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()

    assert await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS) == "no"
    await h.suspend("example", "test")
    diagnostics.clear_records()
    assert await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS) is None
    assert h.plugins["example"].module.calls == ["direct"]
    skipped = [r for r in diagnostics.recent_records() if r["code"] == "check_skipped"]
    assert skipped and "example" in skipped[-1]["message"]
    assert "suspended" in skipped[-1]["message"]
    await h.disable("example", "off")
    assert await h.check_print_start(printer_id="p1", source="direct", permissions=PERMS) is None
    assert h.plugins["example"].module.calls == ["direct"]


async def test_a_plugin_must_declare_a_check_before_registering_it(tmp_path):
    root = plugin_root()
    write_plugin(root, """
        def setup(core):
            core.on("check:print_start", lambda payload: {"ok": True, "reason": ""})
    """, extra="")
    h = make_host(root)

    assert await h.load_all() == []
    loaded = h.plugins["example"]
    assert loaded.state == host_mod.DISABLED
    assert "does not declare check" in (loaded.error or "")


async def test_check_input_must_name_a_known_source(tmp_path):
    root = plugin_root()
    h = make_host(root)
    with pytest.raises(checks.CheckError, match="source"):
        await h.check_print_start(printer_id="p1", source="from-mars", permissions=PERMS)


async def test_the_fake_host_runs_the_check(tmp_path):
    from plugins.testing import FakeHost
    entry = tmp_path / "plugin.py"
    entry.write_text(textwrap.dedent("""
        def check(payload):
            return {"ok": False, "reason": "not this printer"}
        def setup(core):
            core.on("check:print_start", check)
    """))
    host = FakeHost(checks={"print_start": "print.start"})
    host.load(entry)

    assert await host.check_print_start(
        printer_id="p1", source="queue", job_id="j1", permissions=PERMS) == "not this printer"
    assert await host.check_print_start(
        printer_id="p2", source="direct", permissions={"view"}) is None


# ── every start path goes through the gate ──────────────────────────────────

class _QueuePrinter:
    printer_type = "cc1"
    connected = True

    def __init__(self, printer_id="p1"):
        self.id = printer_id
        self.name = "Printer p1"
        self.uploaded = None
        self.started = None
        self._pending_owner = None
        self._pending_job_id = None
        self._pending_labels = None

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": self.printer_type,
                "connected": True, "state": "idle"}

    def _tray_spool(self):
        return None

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None, leveling=None):
        self._pending_owner, self._pending_job_id = owner, job_id
        self._pending_labels = dict(labels) if labels else None

    def clear_pending_print(self):
        self._pending_owner = self._pending_job_id = self._pending_labels = None

    async def upload_file(self, local_path, remote_name, start_after=False):
        self.uploaded = (local_path, remote_name, start_after)
        return True

    async def start_print_file(self, filename, print_opts=None):
        self.started = (filename, print_opts)
        return True


async def test_a_queue_start_is_blocked_and_the_job_stays_assigned(tmp_path, monkeypatch):
    root = plugin_root()
    write_plugin(root, """
        seen = []
        def check(payload):
            seen.append(payload)
            return {"ok": False, "reason": "Plate not clear"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()
    monkeypatch.setattr(host_mod, "host", h)
    printer = _QueuePrinter()
    state.printers["p1"] = printer
    path = tmp_path / "a.gcode"
    path.write_text("G28\n")
    job = job_queue.add_job(path, "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()

    with pytest.raises(job_queue.QueueError, match="Plate not clear"):
        await job_queue.confirm_plate_cleared("p1", permissions={"print.start"})

    assert printer.uploaded is None and printer.started is None
    assert job_queue.list_jobs()[0]["status"] == "assigned"
    assert h.plugins["example"].module.seen == [{
        "printer_id": "p1", "source": "queue", "job_id": job["id"]}]


async def test_a_queue_start_check_uses_the_callers_permissions(tmp_path, monkeypatch):
    root = plugin_root()
    write_plugin(root, """
        def check(payload):
            return {"ok": False, "reason": "blocked"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()
    monkeypatch.setattr(host_mod, "host", h)
    printer = _QueuePrinter()
    state.printers["p1"] = printer
    path = tmp_path / "a.gcode"
    path.write_text("G28\n")
    job_queue.add_job(path, "a.gcode", {"printer_id": "p1"})
    job_queue.assign_ready_jobs()

    await job_queue.confirm_plate_cleared("p1", permissions={"view"})

    assert printer.uploaded is not None
    assert job_queue.list_jobs()[0]["status"] == "printing"


class _DirectPrinter:
    id = "p1"
    printer_type = "cc1"

    def __init__(self):
        self.pending = None
        self.started = []

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None, leveling=None):
        self.pending = (owner, job_id, labels)

    def clear_pending_print(self):
        self.pending = None

    async def start_print_file(self, filename, print_opts=None):
        self.started.append((filename, print_opts))
        return True


async def test_a_direct_start_is_blocked_before_anything_is_sent(tmp_path, monkeypatch):
    root = plugin_root()
    write_plugin(root, """
        seen = []
        def check(payload):
            seen.append(payload)
            return {"ok": False, "reason": "Wrong filament loaded"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()
    monkeypatch.setattr(host_mod, "host", h)
    printer = _DirectPrinter()

    with pytest.raises(checks.PrintStartBlocked, match="Wrong filament loaded"):
        await printer_actions.start_print(
            printer, "a.gcode", source="direct", permissions={"print.start"})

    assert printer.started == [] and printer.pending is None
    assert h.plugins["example"].module.seen == [
        {"printer_id": "p1", "source": "direct"}]


async def test_the_websocket_start_route_returns_the_plugin_reason(tmp_path, monkeypatch):
    root = plugin_root()
    write_plugin(root, """
        def check(payload):
            return {"ok": False, "reason": "The plugin says no"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()
    monkeypatch.setattr(host_mod, "host", h)
    printer = _DirectPrinter()
    state.printers["p1"] = printer
    sent = []

    class WS:
        async def send(self, message):
            sent.append(json.loads(message))

    await ws_handler.handle_browser_message(
        WS(), json.dumps({"action": "start_print", "printer_id": "p1", "filename": "a.gcode"}))

    assert sent == [{"type": "error", "message": "The plugin says no"}]
    assert printer.started == []


class _UploadPrinter:
    id = "p1"

    def __init__(self):
        self.pending_owner = None
        self.uploaded = None

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None, leveling=None):
        self.pending_owner = owner

    def clear_pending_print(self):
        self.pending_owner = None

    async def upload_file(self, local_path, remote_name, start_after=False):
        self.uploaded = (local_path, remote_name, start_after)
        return True


@pytest.fixture
def running_loop():
    lp = asyncio.new_event_loop()
    thread = threading.Thread(target=lp.run_forever, daemon=True)
    thread.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    thread.join(2)


def test_an_upload_and_start_is_blocked_and_a_plain_upload_is_not(tmp_path, monkeypatch, running_loop):
    root = plugin_root()
    write_plugin(root, """
        seen = []
        def check(payload):
            seen.append(payload)
            return {"ok": False, "reason": "No room on the plate"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    asyncio.run(h.load_all())
    monkeypatch.setattr(host_mod, "host", h)
    printer = _UploadPrinter()
    path = tmp_path / "a.gcode"
    path.write_bytes(b"G28\n")

    with pytest.raises(checks.PrintStartBlocked, match="No room on the plate"):
        uploads.send(printer, path, "a.gcode", True, "emma", running_loop,
                     source="upload", permissions={"print.start"})

    assert printer.uploaded is None and printer.pending_owner is None
    assert h.plugins["example"].module.seen == [{
        "printer_id": "p1", "source": "upload"}]

    assert uploads.send(printer, path, "a.gcode", False, "emma", running_loop,
                        source="upload", permissions={"print.start"}) is True
    assert printer.uploaded is not None
    assert len(h.plugins["example"].module.seen) == 1       # no check for a plain upload


def test_the_card_upload_route_returns_the_reason_and_drops_the_temp_file(
        tmp_path, monkeypatch, running_loop):
    import http_admin  # noqa: F401 — ensure the mixin module is loaded
    import http_common
    import http_handler

    root = plugin_root()
    write_plugin(root, """
        def check(payload):
            return {"ok": False, "reason": "Plate blocked"}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    asyncio.run(h.load_all())
    monkeypatch.setattr(host_mod, "host", h)
    local = tmp_path / "a.gcode"
    local.write_bytes(b"G28\n")
    monkeypatch.setattr(uploads, "save_stream", lambda rfile, length, name: local)
    monkeypatch.setattr(uploads, "on_file_uploaded", lambda *args, **kwargs: None)
    monkeypatch.setattr(http_common, "ws_loop", lambda: running_loop)
    got = []
    handler = http_handler.SPHandler.__new__(http_handler.SPHandler)
    handler.headers = {"Content-Length": "4"}
    handler.rfile = None
    handler._json = lambda body, code=200: got.append((code, body))

    printer = _UploadPrinter()
    handler._upload_to_printer(printer, "p1", {"name": ["a.gcode"]}, True)

    assert got == [(409, {"error": "Plate blocked"})]
    assert printer.uploaded is None and printer.pending_owner is None
    assert not local.exists()


async def test_a_long_blocking_reason_still_blocks(tmp_path):
    root = plugin_root()
    reason = "x" * 350
    write_plugin(root, f"""
        def check(payload):
            return {{"ok": False, "reason": {reason!r}}}
        def setup(core):
            core.on("check:print_start", check)
    """)
    h = make_host(root)
    await h.load_all()

    assert await h.check_print_start(
        printer_id="p1", source="queue", permissions=PERMS) == reason


async def test_fake_host_refuses_a_check_it_did_not_declare(tmp_path):
    from plugins.testing import FakeHost
    entry = tmp_path / "plugin.py"
    entry.write_text(textwrap.dedent("""
        def setup(core):
            core.on("check:print_start", lambda payload: {"ok": True, "reason": ""})
    """))
    host = FakeHost()
    with pytest.raises(ValueError, match="declare check"):
        host.load(entry)
