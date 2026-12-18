"""The plugin host: discovery, ordering, loading, dispatch and lifecycle.

The #144 contract through §8: the host owns everything the draft says the
core owns: who is loaded, what state it is in, when a handler runs, how long
it may take, when it is disabled, and when it is suspended. Settings, secrets,
storage, UI slots, actions and notifications live here; HTTP routes belong to
the transport work (#184). Notifications (`[notify]`) admission, consent and
rate limits live in `plugins/notifications.py`.
"""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import copy
import importlib.util
import json
import logging
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import ModuleType

import capabilities
import diagnostics
import persistence
import prints
import state
import users

from . import checks
from . import data as data_mod
from . import manifest as manifest_mod
from . import notifications as notifications_mod
from . import signals
from . import ui as ui_mod

log = logging.getLogger(__name__)

NotifyError = notifications_mod.NotifyError

#: The draft's §2: setup/install/upgrade/start get 10 s, everything else 5 s.
LONG_TIMEOUT_S = 10.0
SHORT_TIMEOUT_S = 5.0
#: Settings test actions (e.g. Test connection) get a longer deadline; their
#: failures never count toward the plugin breaker.
ACTION_TIMEOUT_S = 15.0
#: Consecutive failures before a plugin is disabled (the breaker).
FAILURE_LIMIT = 5
#: `printers.on_change` is coalesced to at most one call per printer per second.
PRINTER_CHANGE_EVERY_S = 1.0
#: The pseudo-signal `core.printers.on_change` registers under.
PRINTER_CHANGE = "__printer_change__"


class PluginState(StrEnum):
    """Where a plugin is in its life. A StrEnum keeps `== "started"` working for logs."""

    INSTALLED = "installed"
    LOADED = "loaded"
    STARTED = "started"
    SUSPENDED = "suspended"
    STOPPED = "stopped"
    DISABLED = "disabled"
    FAILED = "failed"


INSTALLED = PluginState.INSTALLED
LOADED = PluginState.LOADED
STARTED = PluginState.STARTED
SUSPENDED = PluginState.SUSPENDED
STOPPED = PluginState.STOPPED
DISABLED = PluginState.DISABLED
FAILED = PluginState.FAILED

#: Sync plugin code runs here, not in the default executor: a hung plugin must not
#: starve `asyncio.to_thread` users in the rest of Spooler. Threads cannot be killed,
#: so a timed-out handler is abandoned; the pool bound keeps that damage small.
PLUGIN_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="spooler-plugin")

#: Modules a plugin may not import directly (the draft's §10).
FORBIDDEN_IMPORTS = frozenset({
    "state", "persistence", "store", "channels", "server", "job_queue", "printers",
    "prints", "spoolman", "ledger", "notify", "push", "records", "http_handler",
    "http_admin", "http_external", "http_common", "ws_handler", "mqtt_bridge",
    "plugins", "auth", "users", "api_tokens", "config", "control",
    "printer_actions", "features", "backup",
})

#: The canonical printer keys a plugin may read. A whitelist, so a protocol key
#: added to `to_dict()` for the browser (an IP, a serial, a raw frame) never
#: reaches a plugin by accident.
CANONICAL_PRINTER_KEYS = frozenset({
    "id", "name", "printer_type", "connected", "offline_reason", "offline_since",
    "state", "state_reason", "standalone_fault", "phase", "last_seen",
    "firmware_version", "firmware_tested", "firmware_note", "server_time",
    "supports_upload", "supports_light", "auto_light", "capabilities",
    "control_available", "limits", "controls_verified", "upload_unsupported_reason",
    "spaghetti", "dataset", "filament_mm", "filament_g", "filament_estimated",
    "filename", "filament_planned_g", "gcode_pauses", "gcode_layers",
    "nozzle_temp", "nozzle_target", "bed_temp", "bed_target", "chamber_temp",
    "chamber_target", "fan_part", "fan_aux", "fan_chamber", "progress", "layer",
    "total_layer", "time_remaining", "time_elapsed", "speed_factor", "tray_slots",
    "canvas", "tray_spools", "tray_choices",
})


def canonical_printer(printer) -> dict:
    """A deep, canonical snapshot of one printer, safe for a plugin to keep."""
    data = printer.to_dict()
    return copy.deepcopy({key: data[key] for key in CANONICAL_PRINTER_KEYS if key in data})

MARKER_NAME = ".spooler-plugin"


def _without_path(message: str, path: Path) -> str:
    """Replace a plugin's absolute path (and its resolved form) with its name.

    Records and the diagnostics report are pasted into public issues, and an
    absolute path can carry a user name. A symlinked plugins directory appears
    both ways depending on who resolved it."""
    for raw in {str(path), str(path.resolve())}:
        message = message.replace(raw, path.name)
    return message


def _register(handlers: list, handler) -> Callable[[], None]:
    """Append a handler and return its unsubscribe function."""
    handlers.append(handler)

    def unsubscribe() -> None:
        try:
            handlers.remove(handler)
        except ValueError:
            pass

    return unsubscribe


class PluginSuspended(RuntimeError):
    """A call into `core` while the plugin is suspended, stopped or disabled."""


class PluginLoadError(RuntimeError):
    """A plugin that cannot be loaded, with a message a person can act on."""


class PluginNotFound(LookupError):
    """No loaded plugin with that id (an HTTP 404, distinct from a KeyError bug)."""


class PluginRequired(RuntimeError):
    """Another installed plugin requires this one, so it cannot be removed."""


class ActionNotFound(data_mod.PluginDataError):
    """No settings action or UI button with that key for the plugin."""


@dataclass(frozen=True)
class ResolvedAction:
    kind: str
    plugin_id: str
    action_key: str
    permission: str
    context: dict = field(default_factory=dict)
    card_action: ui_mod.CardAction | None = None


@dataclass
class LoadedPlugin:
    manifest: manifest_mod.Manifest
    module: ModuleType | None = None
    core: Core | None = None
    state: PluginState = PluginState.INSTALLED
    handlers: dict[str, list] = field(default_factory=dict)
    #: Consecutive failures per handler (a handler's success clears only its own),
    #: so one always-failing handler is not hidden by another that succeeds.
    failures: dict[object, int] = field(default_factory=dict)
    tasks: set[asyncio.Future | concurrent.futures.Future] = field(default_factory=set)
    error: str | None = None
    error_key: object | None = None
    suspended_reason: str | None = None
    last_printer_change: dict[str, float] = field(default_factory=dict)
    #: Handler invocations still running, cancelled and awaited on stop/reload.
    in_flight: set[asyncio.Future] = field(default_factory=set)
    #: Set while stop() is draining, so dispatch stops selecting this plugin.
    stopping: bool = False

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def running(self) -> bool:
        return self.state == STARTED and not self.stopping


def plugins_dir() -> Path:
    """Where installed plugins live: `DATA_DIR/plugins` (resolved per call)."""
    return persistence.DATA_DIR / "plugins"


class PluginHost:
    """One host per process. `load_all` once at startup, `wire` from channels."""

    def __init__(self, directory: Path | None = None, *, failure_limit: int = FAILURE_LIMIT,
                 long_timeout: float = LONG_TIMEOUT_S, short_timeout: float = SHORT_TIMEOUT_S,
                 action_timeout: float = ACTION_TIMEOUT_S,
                 printer_change_every: float = PRINTER_CHANGE_EVERY_S):
        self._directory = directory
        self.failure_limit = failure_limit
        self.long_timeout = long_timeout
        self.short_timeout = short_timeout
        self.action_timeout = action_timeout
        self.printer_change_every = printer_change_every
        self.plugins: dict[str, LoadedPlugin] = {}
        self.errors: list[tuple[Path, str]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending_changes: set[tuple[str, str]] = set()
        self.ui = ui_mod.UIRegistry()
        self._ui_broadcast_pending = False
        self._ui_card_signatures: dict[str, tuple] = {}
        self.notifications = notifications_mod.PluginNotifications(self)

    # ── loading ──────────────────────────────────────────────────────────────

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else plugins_dir()

    async def load_all(self) -> list[str]:
        """Load every plugin in the directory. Returns the ids that started.

        A broken plugin is recorded in `errors` (and shows as failed); it never
        stops the others from loading.
        """
        for plugin_id in list(self.plugins):
            self.notifications.forget(plugin_id)
        self.plugins.clear()
        self.errors.clear()
        self.ui.clear_all()
        self._ui_card_signatures.clear()
        self._loop = asyncio.get_running_loop()
        try:
            found = await asyncio.to_thread(self._discover)
        except OSError as e:
            # An unreadable directory is a plugin failure too; the log alone is
            # not a report surface.
            self._record_failure(
                self.directory,
                f"cannot read the plugins directory: {_without_path(str(e), self.directory)}",
                "discovery_failed")
            log.exception("[Plugins] cannot read %s", self.directory)
            return []
        for m in self._ordered(found):
            await self._load_one(m)
        self._reset_card_signatures()
        return [p.id for p in self.plugins.values() if p.state == STARTED]

    def _record_failure(self, path: Path, message: str, code: str = "refused") -> None:
        """Keep a plugin that did not start in `errors` and in the records.

        The failure is an occurrence an operator must see without the log, so it
        becomes a `plugin/<code>` record."""
        self.errors.append((path, message))
        diagnostics.record("plugin", code, _without_path(message, path))

    def status(self) -> dict:
        """What the host knows, for the diagnostics report.

        `plugins` is every plugin that got as far as a load attempt, whatever
        its state (a disabled or failed one carries the reason in `error`).
        `refused` is a directory that never became a plugin (a bad manifest, a
        duplicate id, a broken requirement), so it has no `LoadedPlugin`.
        A `started` plugin's `error` is None: a failure that the next call
        cleared is not its state."""
        plugins = list(self.plugins.values())
        errors = list(self.errors)
        known = {p.manifest.directory for p in plugins}
        refused = [
            {"id": None, "directory": path.name, "state": "refused",
             "error": _without_path(message, path)}
            for path, message in errors if path not in known
        ]
        return {
            "plugins": [
                {
                    "id": p.id,
                    "directory": p.manifest.directory.name,
                    "name": p.manifest.name,
                    "version": p.manifest.version,
                    "api_version": p.manifest.api_version,
                    "state": str(p.state),
                    "error": _without_path(p.error, p.manifest.directory) if p.error else None,
                    "suspended_reason": p.suspended_reason,
                }
                for p in plugins
            ],
            "refused": refused,
        }

    def _discover(self) -> list[manifest_mod.Manifest]:
        """Read every manifest (blocking; `load_all` runs this in a thread)."""
        found: list[manifest_mod.Manifest] = []
        seen: dict[str, Path] = {}
        for path in sorted(self.directory.iterdir() if self.directory.is_dir() else []):
            if not path.is_dir() or path.name.startswith("."):
                continue
            try:
                m = manifest_mod.load(path, notify_ceiling=notifications_mod.notify_ceiling())
            except manifest_mod.PluginError as e:
                self._record_failure(path, str(e))
                log.warning("[Plugins] %s", e)
                continue
            if m.id in seen:
                message = (f"plugin id {m.id!r} is also declared by directory "
                           f"{seen[m.id].name!r}, so directory {path.name!r} is ignored")
                self._record_failure(path, message)
                log.warning("[Plugins] %s", message)
                continue
            seen[m.id] = path
            found.append(m)
        return found

    def _ordered(self, manifests: list[manifest_mod.Manifest]) -> list[manifest_mod.Manifest]:
        """Order by `plugin:<id>` requirements; a missing one or a cycle is refused."""
        by_id = {m.id: m for m in manifests}
        ordered: list[manifest_mod.Manifest] = []
        visiting: set[str] = set()
        done: set[str] = set()
        broken: set[str] = set()

        def visit(m: manifest_mod.Manifest, trail: list[str]) -> None:
            if m.id in done or m.id in broken or m.id in visiting:
                return
            visiting.add(m.id)
            ok = True
            for dep in m.plugin_requires:
                other = by_id.get(dep)
                if other is None:
                    self._record_failure(
                        m.directory, f"{m.id!r} requires plugin {dep!r}, which is not installed")
                    ok = False
                    continue
                if dep in visiting:
                    cycle = " -> ".join([*trail, m.id, dep])
                    broken.update([m.id, dep])
                    self._record_failure(m.directory, f"plugin requirement cycle: {cycle}")
                    ok = False
                    continue
                visit(other, [*trail, m.id])
                if dep in broken:
                    ok = False
            visiting.discard(m.id)
            if ok:
                done.add(m.id)
                ordered.append(m)
            else:
                broken.add(m.id)
                # Every plugin a break reaches is visible: a dependent that
                # never got its own error would otherwise vanish from the
                # status and the records.
                if not any(path == m.directory for path, _ in self.errors):
                    self._record_failure(
                        m.directory,
                        f"{m.id!r} cannot start: a plugin it requires failed")

        for m in manifests:
            visit(m, [])
        return ordered

    async def _load_one(self, m: manifest_mod.Manifest,
                        previous_version: object = ...) -> LoadedPlugin:
        loaded = LoadedPlugin(manifest=m)
        self.notifications.reset_plugin(m.id)
        in_lifecycle = False
        try:
            module, marker = await asyncio.to_thread(_prepare_plugin, m)
            loaded.module = module
            core = Core(self, loaded)
            loaded.core = core
            setup = getattr(module, "setup", None)
            if not callable(setup):
                raise PluginLoadError(f"{m.id}: {m.entry} has no setup(core)")
            in_lifecycle = True
            await self._run_sync(setup, core, timeout=self.long_timeout, plugin=loaded)
            loaded.state = LOADED
            self.plugins[m.id] = loaded
            steps: list[tuple[str, dict]] = []
            old_version = (previous_version if previous_version is not ...
                           else (marker.get("version") if marker else None))
            if old_version is None:
                steps.append(("install", {"version": m.version}))
            elif old_version != m.version:
                if _is_downgrade(old_version, m.version):
                    diagnostics.record(
                        "plugin", "downgraded",
                        _without_path(f"{m.id}: downgraded from {old_version} to {m.version}",
                                      m.directory))
                steps.append(("upgrade", {"from": old_version, "version": m.version}))
            steps.append(("start", {}))
            for name, payload in steps:
                if not await self._run_control(loaded, f"lifecycle:{name}", payload,
                                               timeout=self.long_timeout, required=True):
                    raise PluginLoadError(f"{m.id}: lifecycle:{name} failed")
            if loaded.state == LOADED:
                loaded.state = STARTED
            await asyncio.to_thread(_write_marker, m)
            self._reset_card_signatures()
            if (m.ui.nav_page is not None or m.ui.card_actions
                    or self.ui.items_for(m.id)):
                self._schedule_ui_broadcast()
            log.info("[Plugins] loaded %s %s (api %s)", m.id, m.version, m.api_version)
        except Exception as e:
            # Before setup: the plugin never ran (failed). In setup/install/
            # upgrade/start: the draft says it is disabled, so drop its work.
            # `_disable` may already have recorded the terminal state.
            already_recorded = loaded.state in (DISABLED, FAILED)
            loaded.state = DISABLED if in_lifecycle else FAILED
            loaded.error = loaded.error or f"{type(e).__name__}: {e}"
            self.notifications.forget(m.id)
            self._cancel_tasks(loaded)
            self._clear_plugin_ui(m.id)
            self.plugins[m.id] = loaded
            if not already_recorded:
                code = "disabled" if loaded.state == DISABLED else "load_failed"
                # The id first: an import or setup error does not always name
                # the plugin it came from, and the record has no other field.
                self._record_failure(m.directory, f"{m.id}: {loaded.error}", code)
            log.warning("[Plugins] %s failed to load: %s", m.id, loaded.error)
        return loaded

    # ── single-plugin loading and reloading (#324) ───────────────────────────

    def validate_manifest(self, directory: Path) -> manifest_mod.Manifest:
        """The startup loader's manifest and import checks, without loading."""
        m = manifest_mod.load(directory, notify_ceiling=notifications_mod.notify_ceiling())
        _refuse_forbidden_imports(m)
        return m

    def missing_plugin_requires(self, m: manifest_mod.Manifest) -> list[str]:
        """Declared `plugin:<id>` dependencies that are not installed/loaded."""
        return [dep for dep in m.plugin_requires if dep not in self.plugins]

    async def load_one(self, directory: Path) -> LoadedPlugin:
        """Load one plugin directory without clearing the others (install path).

        The manifest and forbidden-import checks run before anything enters
        `plugins`; a duplicate id or a missing plugin requirement is refused."""
        self._loop = asyncio.get_running_loop()
        directory = Path(directory)
        try:
            m = await asyncio.to_thread(self.validate_manifest, directory)
        except manifest_mod.PluginError as e:
            raise PluginLoadError(str(e)) from e
        if m.id in self.plugins:
            raise PluginLoadError(f"{m.id}: plugin id is already installed")
        missing = self.missing_plugin_requires(m)
        if missing:
            raise PluginLoadError(
                f"{m.id}: requires plugin {missing[0]!r}, which is not installed")
        return await self._load_one(m)

    async def reload(self, plugin_id: str) -> LoadedPlugin:
        """Stop a plugin fully and load its directory again (upgrade/reinstall).

        Other plugins stay loaded and running; the new copy receives
        `lifecycle:upgrade` from the version that was loaded. The caller swaps
        the directory before calling this (after `stop()`)."""
        old = self.plugins.get(plugin_id)
        if old is None:
            raise PluginNotFound(plugin_id)
        directory = old.manifest.directory
        previous = old.manifest.version
        if old.state not in (STOPPED, DISABLED, FAILED):
            await self.stop(plugin_id)
        try:
            m = await asyncio.to_thread(self.validate_manifest, directory)
        except manifest_mod.PluginError as e:
            raise PluginLoadError(str(e)) from e
        if m.id != plugin_id:
            raise PluginLoadError(
                f"{plugin_id}: the directory now declares plugin {m.id!r}")
        missing = [dep for dep in m.plugin_requires if dep not in self.plugins]
        if missing:
            raise PluginLoadError(
                f"{m.id}: requires plugin {missing[0]!r}, which is not installed")
        self._loop = asyncio.get_running_loop()
        return await self._load_one(m, previous_version=previous)

    async def remove_refused(self, name: str) -> bool:
        """Delete a refused plugin folder (one that never loaded) by directory name."""
        if not isinstance(name, str) or not name or "/" in name or "\\" in name \
                or name in (".", "..") or name.startswith("."):
            return False
        root = self.directory
        path = root / name
        if path.is_symlink() or not path.is_dir():
            return False
        try:
            resolved = path.resolve()
            root_resolved = root.resolve()
        except OSError:
            return False
        if resolved in {p.manifest.directory.resolve() for p in self.plugins.values()}:
            return False
        refused = [(p, m) for p, m in self.errors
                   if p.name == name and p.parent.resolve() == root_resolved]
        if not refused:
            return False
        await asyncio.to_thread(shutil.rmtree, path)
        self.errors = [(p, m) for p, m in self.errors if p.resolve() != resolved]
        return True

    async def discard(self, plugin_id: str) -> None:
        """Drop a plugin entry without uninstall signals (failed install rollback)."""
        loaded = self.plugins.pop(plugin_id, None)
        if loaded is None:
            return
        loaded.stopping = True
        self.notifications.forget(plugin_id)
        await self._cancel_and_wait_calls(loaded)
        await self._drain_tasks(loaded)
        self._drop_plugin_ui(loaded)
        self.errors = [(path, message) for path, message in self.errors
                       if path != loaded.manifest.directory]

    async def _run_control(self, loaded: LoadedPlugin, name: str, payload: dict,
                           timeout: float, *, required: bool = False) -> bool:
        """A lifecycle signal from the host itself, not from the bus.

        A failing handler is logged and counted. `required` steps (install,
        upgrade, start) stop at the first failure and report it, so the caller
        can disable the plugin; the rest (stop, suspend, uninstall) keep going,
        because a transition must not be aborted by a handler."""
        for handler in list(loaded.handlers.get(name, [])):
            try:
                await self._call(loaded, handler, {**payload, "plugin_id": loaded.id}, timeout)
            except Exception as e:
                log.warning("[Plugins] %s: %s handler failed: %s: %s",
                            loaded.id, name, type(e).__name__, e)
                if required:
                    # Keep the handler's own error for the status; the generic
                    # "a step failed" alone does not say what went wrong.
                    loaded.error = f"{name} failed: {type(e).__name__}: {e}"
                    return False
        return True

    async def _run_sync(self, fn, *args, timeout: float, plugin: LoadedPlugin | None = None):
        """Run a plugin's sync callable in the plugin executor, under the same deadline."""
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(PLUGIN_EXECUTOR, fn, *args), timeout)
        except TimeoutError:
            if plugin is not None and self._failed(
                    plugin, f"{getattr(fn, '__name__', fn)} timed out after {timeout:g}s", fn):
                await self._disable(plugin, "a start step timed out")
            raise

    # ── dispatch ─────────────────────────────────────────────────────────────

    def wire(self) -> None:
        """Forward the bus's occurrences to the plugins.

        Called from `channels.wire()`, which resets the bus first, so calling
        this again re-subscribes cleanly."""
        for name in signals.EVENTS:
            state.subscribe(name, self._forward(name))
        state.subscribe("status_update", self._forward_status)

    def _forward(self, name: str):
        async def handler(payload: dict) -> None:
            await self.dispatch(f"event:{name}", payload)
        return handler

    async def _forward_status(self, payload: dict) -> None:
        printer_id = payload.get("printer_id")
        if not printer_id:
            return
        pstate = payload.get("printer")
        self._refresh_card_actions(printer_id, pstate if isinstance(pstate, dict) else None)
        now = time.monotonic()
        due = []
        for loaded in list(self.plugins.values()):
            if not loaded.running or not loaded.handlers.get(PRINTER_CHANGE):
                continue
            last = loaded.last_printer_change.get(printer_id, 0.0)
            if now - last < self.printer_change_every:
                self._schedule_change(loaded, printer_id)
                continue
            due.append(self._deliver_change(loaded, printer_id))
        # In parallel, so one slow plugin does not add its deadline to the next.
        if due:
            await asyncio.gather(*due, return_exceptions=True)

    def _spawn(self, loaded: LoadedPlugin, coro) -> asyncio.Task:
        """Schedule a task on the host's loop and bind it to the plugin's life."""
        loop: asyncio.AbstractEventLoop | None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
        if loop is None or loop.is_closed():
            raise RuntimeError("no running event loop for a plugin task")
        task = loop.create_task(coro)
        loaded.tasks.add(task)
        task.add_done_callback(loaded.tasks.discard)
        return task

    def _schedule_change(self, loaded: LoadedPlugin, printer_id: str) -> None:
        """A change inside the coalescing window: deliver the state once it ends.

        Handlers re-read the state, so the trailing call is the only one that
        matters — dropping it would leave the last change unseen."""
        key = (loaded.id, printer_id)
        if key in self._pending_changes or self._loop is None or self._loop.is_closed():
            return
        self._pending_changes.add(key)
        delay = self.printer_change_every

        def fire() -> None:
            if self._loop is not None and not self._loop.is_closed():
                self._spawn(loaded, self._deliver_change(loaded, printer_id))

        self._loop.call_later(delay, fire)

    async def _deliver_change(self, loaded: LoadedPlugin, printer_id: str) -> None:
        self._pending_changes.discard((loaded.id, printer_id))
        if not loaded.running:
            return
        loaded.last_printer_change[printer_id] = time.monotonic()
        for handler in list(loaded.handlers.get(PRINTER_CHANGE, [])):
            try:
                await self._call(loaded, handler, {"printer_id": printer_id}, self.short_timeout)
            except Exception as e:
                log.debug("[Plugins] %s printer_change: %s: %s", loaded.id, type(e).__name__, e)

    async def check_print_start(self, *, printer_id: str, source: str,
                                permissions: set[str] | frozenset[str],
                                job_id: str | None = None, print_id: str | None = None) -> str | None:
        """Run every applicable `check:print_start` in parallel; return the blocking reason.

        Fail open: a timeout, exception, malformed result or a plugin that is not
        running contributes nothing and never blocks. Only an explicit
        `{"ok": False, "reason": ...}` blocks. Failures count toward the plugin
        breaker and are recorded as `plugin/check_failed`; a declared check whose
        plugin is disabled or suspended is recorded as `plugin/check_skipped`."""
        payload = checks.request_payload(
            printer_id=printer_id, source=source, job_id=job_id, print_id=print_id)
        allowed = set(permissions)
        candidates: list[tuple[LoadedPlugin, Callable]] = []
        for loaded in sorted(self.plugins.values(), key=lambda p: p.id):
            declared = loaded.manifest.check(checks.PRINT_START)
            if declared is None or declared.permission not in allowed:
                continue
            if not loaded.running:
                diagnostics.record(
                    "plugin", "check_skipped",
                    f"{loaded.id}: {checks.SIGNAL} skipped ({loaded.state})",
                    printer_id=payload.get("printer_id"))
                continue
            for handler in loaded.handlers.get(checks.SIGNAL, []):
                candidates.append((loaded, handler))
        if not candidates:
            return None
        results = await asyncio.gather(*[
            self._run_check_handler(loaded, handler, payload) for loaded, handler in candidates
        ])
        for result in results:
            if result is not None:
                return result
        return None

    async def _run_check_handler(self, loaded: LoadedPlugin, handler,
                                 payload: dict) -> str | None:
        """One check handler; any failure is recorded and counts toward the breaker.

        The result is validated before a success clears the handler's failures,
        so repeated malformed results still disable the plugin."""
        reason, failure, breaker = None, None, "a check failed"
        try:
            result = await self._invoke(handler, payload, self.short_timeout)
        except TimeoutError:
            failure = f"{checks.SIGNAL} timed out after {self.short_timeout:g}s"
            breaker = "a check timed out"
        except Exception as e:
            detail = _without_path(f"{type(e).__name__}: {e}", loaded.manifest.directory)
            failure = f"{checks.SIGNAL} failed: {detail}"
        else:
            try:
                reason = checks.result_reason(result)
            except checks.CheckError as e:
                failure = f"{checks.SIGNAL} returned an invalid result: {e}"
                breaker = "a check returned an invalid result"
        if failure is not None:
            diagnostics.record("plugin", "check_failed", f"{loaded.id}: {failure}",
                               printer_id=payload.get("printer_id"))
            if self._failed(loaded, failure, handler):
                await self._disable(loaded, breaker)
            return None
        loaded.failures.pop(handler, None)
        if loaded.state in (STARTED, LOADED) and loaded.error_key is handler:
            loaded.error = None
            loaded.error_key = None
        return reason

    async def dispatch(self, name: str, payload: dict) -> None:
        """Send one signal to every running plugin that registered for it."""
        signals.validate_payload(name, payload)
        tasks = []
        for loaded in list(self.plugins.values()):
            if not loaded.running:
                continue
            handlers = list(loaded.handlers.get(name, []))
            if handlers:
                tasks.append(self._deliver(loaded, handlers, name, payload))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _deliver(self, loaded: LoadedPlugin, handlers: list, name: str, payload: dict) -> None:
        for handler in handlers:
            if not loaded.running:
                return
            timeout = self.short_timeout
            try:
                await self._call(loaded, handler, payload, timeout)
            except Exception as e:
                # Counted by _call; the other handlers still run.
                log.debug("[Plugins] %s %s: %s: %s", loaded.id, name, type(e).__name__, e)

    async def _invoke(self, handler, payload: dict, timeout: float):
        """Call one plugin handler under a deadline, without breaker bookkeeping."""
        if asyncio.iscoroutinefunction(handler):
            return await asyncio.wait_for(handler(payload), timeout)
        loop = asyncio.get_running_loop()
        result = await asyncio.wait_for(
            loop.run_in_executor(PLUGIN_EXECUTOR, handler, payload), timeout)
        if asyncio.iscoroutine(result):
            result = await asyncio.wait_for(result, timeout)
        return result

    async def _call(self, loaded: LoadedPlugin, handler, payload: dict, timeout: float):
        task = asyncio.create_task(self._invoke(handler, payload, timeout))
        loaded.in_flight.add(task)
        try:
            result = await task
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            raise
        except TimeoutError:
            if self._failed(loaded, f"a handler timed out after {timeout:g}s", handler):
                await self._disable(loaded, "repeated timeouts")
            raise
        except Exception as e:
            if self._failed(loaded, f"{type(e).__name__}: {e}", handler):
                await self._disable(loaded, "repeated failures")
            raise
        else:
            # A handler's own success clears its failures (and the error it set);
            # another handler's run does not hide a broken one. Not once the
            # breaker has disabled the plugin: a call already in flight may
            # finish then, and the reason must stay on the status.
            loaded.failures.pop(handler, None)
            if loaded.state in (STARTED, LOADED) and loaded.error_key is handler:
                loaded.error = None
                loaded.error_key = None
            return result
        finally:
            loaded.in_flight.discard(task)

    def _failed(self, loaded: LoadedPlugin, reason: str, key: object) -> bool:
        """Count one handler's failure; True when the plugin should be disabled now."""
        count = loaded.failures.get(key, 0) + 1
        loaded.failures[key] = count
        loaded.error = reason
        loaded.error_key = key
        log.warning("[Plugins] %s: %s (%d/%d)", loaded.id, reason, count, self.failure_limit)
        return count >= self.failure_limit and loaded.state in (STARTED, LOADED)

    async def _disable(self, loaded: LoadedPlugin, reason: str) -> None:
        """The breaker's path: stop delivery and tasks, then tell the plugin once.

        The state is set first, so no further delivery reaches it while the
        stop handler runs."""
        if loaded.state in (DISABLED, FAILED):
            return
        loaded.state = DISABLED
        if loaded.core is not None:
            loaded.core._suspended = True
        failures = max(loaded.failures.values(), default=0)
        detail = loaded.error or reason
        if failures:
            message = (f"{loaded.id}: disabled after {failures} consecutive failures: {detail}")
        else:
            message = f"{loaded.id}: disabled: {detail}"
        diagnostics.record(
            "plugin", "disabled", _without_path(message, loaded.manifest.directory))
        log.warning("[Plugins] %s disabled after %d consecutive failures (%s)",
                    loaded.id, failures, reason)
        await self._run_control(loaded, "lifecycle:stop", {"reason": reason},
                                timeout=self.short_timeout)
        self._cancel_tasks(loaded)
        self._drop_plugin_ui(loaded)
        self.notifications.forget(loaded.id)

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def stop(self, plugin_id: str) -> None:
        loaded = self.plugins.get(plugin_id)
        if loaded is None or loaded.state in (STOPPED, DISABLED, FAILED):
            return
        loaded.stopping = True
        self.notifications.drop_pending(plugin_id)
        try:
            await self._run_control(loaded, "lifecycle:stop", {}, timeout=self.short_timeout)
            await self._cancel_and_wait_calls(loaded)
            await self._drain_tasks(loaded)
            loaded.state = STOPPED
            if loaded.core is not None:
                loaded.core._suspended = True
            self._drop_plugin_ui(loaded)
        finally:
            loaded.stopping = False

    async def suspend(self, plugin_id: str, reason: str | None = None) -> None:
        loaded = self.plugins.get(plugin_id)
        if loaded is None or loaded.state != STARTED:
            return
        loaded.state = SUSPENDED
        loaded.suspended_reason = reason
        if loaded.core is not None:
            loaded.core._suspended = True
        self.notifications.drop_pending(plugin_id)
        await self._run_control(loaded, "lifecycle:suspend", {"reason": reason},
                                timeout=self.short_timeout)
        await self._drain_tasks(loaded)
        self._drop_plugin_ui(loaded)

    async def resume(self, plugin_id: str) -> None:
        loaded = self.plugins.get(plugin_id)
        if loaded is None or loaded.state != SUSPENDED:
            return
        loaded.state = STARTED
        loaded.suspended_reason = None
        if loaded.core is not None:
            loaded.core._suspended = False
        await self._run_control(loaded, "lifecycle:resume", {}, timeout=self.short_timeout)
        self._reset_card_signatures()
        if loaded.manifest.ui.nav_page is not None or loaded.manifest.ui.card_actions:
            self._schedule_ui_broadcast()

    async def disable(self, plugin_id: str, reason: str | None = None) -> None:
        """Disable a plugin: the draft's "disable = stop", with tasks cancelled."""
        loaded = self.plugins.get(plugin_id)
        if loaded is not None:
            await self._disable(loaded, reason or "disabled")

    async def uninstall(self, plugin_id: str, remove_files: bool = False,
                        remove_data: bool = False) -> None:
        """Stop, tell the plugin, unload it. Code and data stay unless removal is explicit."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            return
        dependents = sorted(p.id for p in self.plugins.values()
                            if p.id != plugin_id and plugin_id in p.manifest.plugin_requires)
        if dependents:
            raise PluginRequired(
                f"{', '.join(dependents)} requires plugin {plugin_id!r}; "
                "remove the dependent plugin first.")
        if loaded.state != STOPPED:
            await self.stop(plugin_id)
        await self._run_control(loaded, "lifecycle:uninstall", {}, timeout=self.short_timeout)
        self._drop_plugin_ui(loaded)
        self.notifications.forget(plugin_id)
        notifications_mod.clear_consent(plugin_id)
        self.plugins.pop(plugin_id, None)
        # A removed plugin is not a refusal; leave no stale status behind.
        self.errors = [(path, message) for path, message in self.errors
                       if path != loaded.manifest.directory]
        if remove_files:
            await asyncio.to_thread(shutil.rmtree, loaded.manifest.directory)
        if remove_data:
            await asyncio.to_thread(data_mod.remove_plugin_data, plugin_id)

    async def printers_changed(self) -> None:
        """Printers were added, removed or changed their capabilities (§5).

        The activation report is computed on demand and is always current; this
        tells each plugin to re-read it."""
        for loaded in list(self.plugins.values()):
            if not loaded.running:
                continue
            await self._run_control(loaded, "lifecycle:printers_changed", {},
                                    timeout=self.short_timeout)
            await self._run_control(loaded, "lifecycle:capabilities_changed", {},
                                    timeout=self.short_timeout)
        self._reset_card_signatures()
        if self._ui_affected_by_printers():
            self._schedule_ui_broadcast()

    def _cancel_tasks(self, loaded: LoadedPlugin) -> None:
        for task in list(loaded.tasks):
            task.cancel()
        loaded.tasks.clear()

    async def _cancel_and_wait_calls(self, loaded: LoadedPlugin) -> None:
        tasks = list(loaded.in_flight)
        for task in tasks:
            task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=self.short_timeout)
            except TimeoutError:
                log.warning("[Plugins] %s: an in-flight handler ignored cancellation", loaded.id)
        loaded.in_flight.clear()

    async def _drain_tasks(self, loaded: LoadedPlugin) -> None:
        tasks = list(loaded.tasks)
        loaded.tasks.clear()
        waitable: list[asyncio.Future] = []
        for task in tasks:
            task.cancel()
            if isinstance(task, asyncio.Future):
                waitable.append(task)
            elif isinstance(task, concurrent.futures.Future):
                waitable.append(asyncio.wrap_future(task))
        if not waitable:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*waitable, return_exceptions=True),
                timeout=self.short_timeout)
        except TimeoutError:
            log.warning("[Plugins] %s: a task ignored cancellation", loaded.id)

    # ── settings, secrets, storage and actions ───────────────────────────────

    def data_for(self, plugin_id: str) -> data_mod.PluginData:
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        return data_mod.PluginData(plugin_id, loaded.manifest.settings)

    def settings_view(self, plugin_id: str) -> dict:
        """Everything the settings page needs for one plugin (never a secret value)."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        data = self.data_for(plugin_id)
        view = data.settings_view()
        view.update({
            "id": loaded.id,
            "name": loaded.manifest.name,
            "version": loaded.manifest.version,
            "state": str(loaded.state),
            "error": _without_path(loaded.error, loaded.manifest.directory)
            if loaded.error else None,
            "notify": self.notify_view(loaded),
        })
        return view

    def notify_view(self, loaded: LoadedPlugin) -> dict | None:
        """A plugin's notification declaration and consent state, or None."""
        spec = loaded.manifest.notify
        if spec is None:
            return None
        return {
            "enabled": notifications_mod.is_consented(loaded.id),
            "burst": spec.burst,
            "per_hour": spec.per_hour,
            "templates": [
                {
                    "id": template.id,
                    "event": notifications_mod.event_key(loaded.id, template.id),
                    "label": template.label,
                    "description": template.description,
                    "priority": template.priority,
                }
                for template in spec.templates
            ],
        }

    def set_notify_consent(self, plugin_id: str, enabled: bool) -> bool:
        """Admin consent for a plugin's notifications (PATCH .../notify)."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        spec = loaded.manifest.notify
        if spec is None:
            raise notifications_mod.NotifyError(
                f"plugin {plugin_id!r} declares no [notify] templates")
        value = notifications_mod.set_consent(plugin_id, bool(enabled), spec)
        if not value:
            self.notifications.drop_pending(plugin_id)
        return value

    def notify_metadata(self, *, user: str | None = None,
                        shared: bool = False) -> list[dict]:
        """Plugin notification templates for the notifications settings pages."""
        return notifications_mod.describe_plugins(
            self.plugins.values(), user=user, shared=shared)

    def patch_settings(self, plugin_id: str, values: dict, clear=(),
                       *, notify: bool = True) -> list[str]:
        """Apply a browser settings PATCH; returns the keys that changed."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        changed = self.data_for(plugin_id).patch(values, clear)
        if notify and changed:
            self.schedule_settings_changed(plugin_id, changed)
        return changed

    async def dispatch_settings_changed(self, plugin_id: str, keys: list[str],
                                        *, exclude: str | None = None) -> None:
        payload = {"plugin_id": plugin_id, "keys": list(keys)}
        tasks = []
        for loaded in list(self.plugins.values()):
            if not loaded.running or loaded.id == exclude:
                continue
            handlers = list(loaded.handlers.get("lifecycle:settings_changed", []))
            if handlers:
                tasks.append(self._deliver(
                    loaded, handlers, "lifecycle:settings_changed", payload))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _settings_changed_done(self, future) -> None:
        if future.cancelled():
            return
        error = future.exception()
        if error is not None:
            log.warning("[Plugins] settings_changed delivery failed: %s: %s",
                        type(error).__name__, error)

    def schedule_settings_changed(self, plugin_id: str, keys: list[str],
                                  *, exclude: str | None = None) -> None:
        """Deliver settings_changed from a sync caller (plugin or HTTP thread)."""
        if not keys:
            return
        coro = self.dispatch_settings_changed(plugin_id, keys, exclude=exclude)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None:
            task = running.create_task(coro)
            task.add_done_callback(self._settings_changed_done)
            return
        loop = self._loop
        if loop is not None and not loop.is_closed() and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            future.add_done_callback(self._settings_changed_done)
        else:
            coro.close()
            log.warning(
                "[Plugins] no running event loop; settings_changed for %s (%s) was not delivered",
                plugin_id, ", ".join(keys))

    async def run_action(self, plugin_id: str, action_key: str,
                         values: dict | None = None) -> dict:
        """Run one declared settings action with the form's public and secret values."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        if not loaded.running:
            raise data_mod.PluginDataError(
                f"plugin {plugin_id!r} is {loaded.state}; its actions cannot run")
        spec = loaded.manifest.settings
        if spec is None:
            raise data_mod.PluginDataError(
                f"plugin {plugin_id!r} declares no settings actions")
        action = spec.action(action_key)
        if action is None:
            raise data_mod.PluginDataError(
                f"plugin {plugin_id!r} has no action {action_key!r}")
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise data_mod.PluginDataError("action values must be an object")
        data = self.data_for(plugin_id)
        public_values: dict = {}
        secret_values: dict = {}
        for name in action.fields:
            field = spec.field(name)
            if field is None:
                continue
            if field.is_secret:
                raw = values.get(name)
                if raw is None or raw == "":
                    secret = await asyncio.to_thread(data.secret, name, strict=True)
                else:
                    secret = manifest_mod.validate_value(field, raw)
                    diagnostics.register_plugin_secret(secret)
                secret_values[name] = secret
            else:
                raw = values[name] if name in values else await asyncio.to_thread(data.get, name)
                if raw is None and not field.required:
                    public_values[name] = None
                else:
                    public_values[name] = manifest_mod.validate_value(field, raw)
        payload = {"values": public_values, "secrets": secret_values}
        return await self._run_action_handlers(loaded, action_key, payload)

    async def _run_action_handlers(self, loaded: LoadedPlugin, action_key: str,
                                   payload: dict) -> dict:
        handlers = list(loaded.handlers.get(f"action:{action_key}", []))
        if not handlers:
            raise data_mod.PluginDataError(
                f"plugin {loaded.id!r} registers no handler for action {action_key!r}")
        result = None
        for handler in handlers:
            try:
                result = await self._invoke(handler, payload, self.action_timeout)
            except TimeoutError:
                message = f"Action {action_key!r} timed out after {self.action_timeout:g}s"
                log.warning("[Plugins] %s: %s", loaded.id, message)
                return {"ok": False, "message": message}
            except Exception as e:
                message = diagnostics.redact(f"{type(e).__name__}: {e}")
                log.warning("[Plugins] %s: action %s failed: %s",
                            loaded.id, action_key, message)
                return {"ok": False, "message": message}
        return self._normalise_action_result(action_key, result)

    @staticmethod
    def _normalise_action_result(action_key: str, result) -> dict:
        if result is None:
            return {"ok": True, "message": ""}
        if not isinstance(result, dict):
            raise data_mod.PluginDataError(
                f"action {action_key!r} returned {type(result).__name__}; "
                'expected {"ok": bool, "message": str}')
        ok = result.get("ok", True)
        message = result.get("message", "")
        if not isinstance(ok, bool):
            raise data_mod.PluginDataError(f"action {action_key!r} returned a non-bool ok")
        if not isinstance(message, str):
            raise data_mod.PluginDataError(f"action {action_key!r} returned a non-string message")
        return {"ok": ok, "message": message}

    def resolve_action(self, plugin_id: str, action_key: str, *,
                       printer_id: str | None = None,
                       print_id: str | None = None) -> ResolvedAction:
        """Resolve a settings action or a UI button action before running it.

        Returns the kind and required permission plus its context; the HTTP
        layer checks permission and printer/print visibility before execution."""
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise PluginNotFound(plugin_id)
        if printer_id is not None and print_id is not None:
            raise data_mod.PluginDataError("an action takes only one of printer_id or print_id")
        if loaded.manifest.settings is not None and loaded.manifest.settings.action(action_key):
            if printer_id is not None or print_id is not None:
                raise data_mod.PluginDataError("settings actions take no context")
            return ResolvedAction("settings", plugin_id, action_key, "settings.manage")

        for action in loaded.manifest.ui.card_actions:
            if action.action != action_key:
                continue
            if printer_id is None:
                raise data_mod.PluginDataError(f"action {action_key!r} needs printer_id")
            if print_id is not None:
                raise data_mod.PluginDataError(f"action {action_key!r} takes printer_id, not print_id")
            return ResolvedAction("ui", plugin_id, action_key, action.permission,
                                  {"printer_id": printer_id}, action)

        if not loaded.running:
            raise data_mod.PluginDataError(
                f"plugin {plugin_id!r} is {loaded.state}; its actions cannot run")
        candidates = []
        for slot, candidate_key, item in self.ui.items_for(plugin_id):
            if slot not in (ui_mod.SETTINGS_PLUGIN, ui_mod.NAV_PAGE, ui_mod.PRINT_SECTION):
                continue
            if any(c.component == "button" and c.data.get("action") == action_key
                   for c in item.components):
                candidates.append((slot, candidate_key, item))
        if not candidates:
            raise ActionNotFound(f"plugin {plugin_id!r} has no action {action_key!r}")
        if printer_id is not None:
            if any(slot in (ui_mod.SETTINGS_PLUGIN, ui_mod.NAV_PAGE)
                   for slot, _, _ in candidates):
                raise data_mod.PluginDataError(f"action {action_key!r} takes no context")
            raise data_mod.PluginDataError(
                f"action {action_key!r} takes print_id, not printer_id")
        if print_id is not None:
            for slot, candidate_key, item in candidates:
                if slot == ui_mod.PRINT_SECTION and candidate_key == print_id:
                    return ResolvedAction("ui", plugin_id, action_key, item.permission,
                                          {"print_id": print_id})
            if any(slot in (ui_mod.SETTINGS_PLUGIN, ui_mod.NAV_PAGE)
                   for slot, _, _ in candidates):
                raise data_mod.PluginDataError(f"action {action_key!r} takes no context")
            raise data_mod.PluginDataError(
                f"plugin {plugin_id!r} has no action {action_key!r} for that print")
        for slot, _, item in candidates:
            if slot in (ui_mod.SETTINGS_PLUGIN, ui_mod.NAV_PAGE):
                return ResolvedAction("ui", plugin_id, action_key, item.permission)
        raise data_mod.PluginDataError(f"action {action_key!r} needs print_id")

    @staticmethod
    def _when_reason(when: str, pstate: dict) -> str:
        if not bool(pstate.get("connected", True)):
            return "The printer is offline."
        if when == "idle":
            return "This action is only available while the printer is idle."
        return "This action is only available while the printer is printing."

    async def run_resolved_action(self, resolved: ResolvedAction,
                                  values: dict | None = None) -> dict:
        if resolved.kind == "settings":
            return await self.run_action(resolved.plugin_id, resolved.action_key, values)
        loaded = self.plugins.get(resolved.plugin_id)
        if loaded is None:
            raise PluginNotFound(resolved.plugin_id)
        if not loaded.running:
            raise data_mod.PluginDataError(
                f"plugin {resolved.plugin_id!r} is {loaded.state}; its actions cannot run")
        context = dict(resolved.context)
        if resolved.card_action is not None:
            printer = state.printers.get(context.get("printer_id", ""))
            if printer is None:
                return {"ok": False, "message": "The printer is not available."}
            pstate = printer.to_dict()
            if not ui_mod.when_matches(resolved.card_action.when, pstate):
                return {"ok": False,
                        "message": self._when_reason(resolved.card_action.when, pstate)}
        return await self._run_action_handlers(loaded, resolved.action_key, context)

    def list_settings_views(self) -> list[dict]:
        """Every loaded plugin's settings view, for the Settings → Plugins list."""
        return [self.settings_view(loaded.id)
                for loaded in sorted(self.plugins.values(),
                                     key=lambda p: (p.manifest.name.casefold(), p.id))]

    def refused_plugins(self) -> list[dict]:
        """Manifest directories that never became a loadable plugin."""
        known = {p.manifest.directory for p in self.plugins.values()}
        return [
            {"directory": path.name, "state": "refused",
             "error": _without_path(message, path)}
            for path, message in self.errors if path not in known
        ]

    # ── plugin UI (#144 §6 / #182) ───────────────────────────────────────────

    def _taken_actions(self, loaded: LoadedPlugin) -> set[str]:
        actions: set[str] = set()
        if loaded.manifest.settings is not None:
            actions.update(a.key for a in loaded.manifest.settings.actions)
        actions.update(a.action for a in loaded.manifest.ui.card_actions)
        return actions

    def _clear_plugin_ui(self, plugin_id: str) -> None:
        if self.ui.clear_plugin(plugin_id):
            self._reset_card_signatures()
            self._schedule_ui_broadcast()

    def _drop_plugin_ui(self, loaded: LoadedPlugin) -> None:
        static = bool(loaded.manifest.ui.nav_page or loaded.manifest.ui.card_actions)
        cleared = self.ui.clear_plugin(loaded.id)
        if static or cleared:
            self._reset_card_signatures()
            self._schedule_ui_broadcast()

    def _has_running_card_actions(self) -> bool:
        return any(loaded.running and loaded.manifest.ui.card_actions
                   for loaded in self.plugins.values())

    def _ui_affected_by_printers(self) -> bool:
        if self._has_running_card_actions():
            return True
        return any(slot in (ui_mod.CARD_STATUS, ui_mod.PRINT_FACTS, ui_mod.PRINT_SECTION)
                   for _, slot, _, _ in self.ui.items())

    def set_ui_item(self, loaded: LoadedPlugin, slot: str, key: str, item) -> None:
        required = None
        if slot == ui_mod.NAV_PAGE:
            nav = loaded.manifest.ui.nav_page
            if nav is None:
                raise ui_mod.UIError("nav.page needs a nav.page entry in the manifest")
            required = nav.permission
        changed = self.ui.set(
            loaded.id, slot, key, item, taken_actions=self._taken_actions(loaded),
            required_permission=required)
        if changed:
            self._schedule_ui_broadcast()

    def clear_ui_item(self, loaded: LoadedPlugin, slot: str, key: str) -> None:
        if self.ui.clear(loaded.id, slot, key):
            self._schedule_ui_broadcast()

    def ui_snapshot_for_user(self, user: str = "") -> dict:
        """The `/api/ui` payload for one user ('' means login off / no identity)."""
        if user:
            permissions = set(users.permissions_for(user))
            visible = users.visible_printer_ids(user, list(state.printers))
            return self.ui_snapshot(
                permissions, visible, can_see_printer=lambda pid: users.can_see_printer(user, pid))
        return self.ui_snapshot(set(users.PERMISSION_KEYS), set(state.printers))

    def ui_snapshot(self, permissions: set[str], visible_printer_ids: set[str], *,
                    can_see_printer=None) -> dict:
        """Items from running plugins that this user may see, in stable slot order."""
        def printer_allowed(printer_id: str) -> bool:
            if can_see_printer is not None:
                return bool(can_see_printer(printer_id))
            return printer_id in visible_printer_ids

        live = {(pid, slot, key): item for pid, slot, key, item in self.ui.items()}

        def components_of(item) -> list[dict]:
            return [{"component": c.component, "data": dict(c.data)} for c in item.components]

        printers_state: dict[str, dict] = {}
        for printer_id in visible_printer_ids:
            printer = state.printers.get(printer_id)
            if printer is not None:
                printers_state[printer_id] = printer.to_dict()

        items: list[dict] = []
        for loaded in self.plugins.values():
            if not loaded.running:
                continue
            plugin_id = loaded.id
            manifest_ui = loaded.manifest.ui
            if manifest_ui.nav_page is not None:
                nav = manifest_ui.nav_page
                if nav.permission in permissions:
                    entry = {
                        "slot": ui_mod.NAV_PAGE, "plugin_id": plugin_id, "key": "main",
                        "permission": nav.permission, "label": nav.label,
                        "components": (components_of(live[(plugin_id, ui_mod.NAV_PAGE, "main")])
                                       if (plugin_id, ui_mod.NAV_PAGE, "main") in live else []),
                    }
                    if nav.icon:
                        entry["icon"] = nav.icon
                    items.append(entry)
            settings_item = live.get((plugin_id, ui_mod.SETTINGS_PLUGIN, "main"))
            if settings_item is not None and settings_item.permission in permissions:
                items.append({
                    "slot": ui_mod.SETTINGS_PLUGIN, "plugin_id": plugin_id, "key": "main",
                    "permission": settings_item.permission,
                    "components": components_of(settings_item),
                })
            for action in manifest_ui.card_actions:
                if action.permission not in permissions:
                    continue
                for printer_id, pstate in printers_state.items():
                    if not ui_mod.when_matches(action.when, pstate):
                        continue
                    data = {"label": action.label, "action": action.action}
                    if action.icon:
                        data["icon"] = action.icon
                    if action.confirm:
                        data["confirm"] = action.confirm
                    items.append({
                        "slot": ui_mod.CARD_ACTIONS, "plugin_id": plugin_id,
                        "key": printer_id, "permission": action.permission,
                        "components": [{"component": "button", "data": data}],
                    })

        for (plugin_id, slot, key), item in live.items():
            if slot in (ui_mod.NAV_PAGE, ui_mod.SETTINGS_PLUGIN):
                continue
            owner = self.plugins.get(plugin_id)
            if owner is None or not owner.running:
                continue
            if item.permission not in permissions:
                continue
            if slot == ui_mod.CARD_STATUS:
                if key not in visible_printer_ids:
                    continue
            elif slot in (ui_mod.PRINT_FACTS, ui_mod.PRINT_SECTION):
                record = prints.get(key)
                if record is None:
                    continue
                record_printer = record.get("printer_id")
                # Unattributed prints stay visible like `_visible_history` (#208).
                if record_printer and not printer_allowed(record_printer):
                    continue
            else:
                continue
            items.append({
                "slot": slot, "plugin_id": plugin_id, "key": key,
                "permission": item.permission, "components": components_of(item),
            })

        order = {name: i for i, name in enumerate(ui_mod.SLOTS)}
        items.sort(key=lambda entry: (
            order.get(entry["slot"], len(order)), entry["plugin_id"], entry["key"]))
        return {"contract": ui_mod.CONTRACT, "slots": items}

    def _card_signature(self, printer_id: str, pstate: dict | None = None) -> tuple | None:
        if not self._has_running_card_actions():
            return () if printer_id in state.printers else None
        if printer_id not in state.printers:
            return None
        if pstate is None:
            pstate = state.printers[printer_id].to_dict()
        signature = []
        for loaded in self.plugins.values():
            if not loaded.running:
                continue
            for action in loaded.manifest.ui.card_actions:
                if ui_mod.when_matches(action.when, pstate):
                    signature.append((loaded.id, action.action))
        return tuple(signature)

    def _reset_card_signatures(self) -> None:
        self._ui_card_signatures = {
            printer_id: self._card_signature(printer_id) or ()
            for printer_id in state.printers
        }

    def _refresh_card_actions(self, printer_id: str, pstate: dict | None = None) -> None:
        """A status change can make a `when` card action appear or disappear."""
        if not self._has_running_card_actions():
            return
        signature = self._card_signature(printer_id, pstate)
        if signature is None:
            previous = self._ui_card_signatures.pop(printer_id, None)
            if previous:
                self._schedule_ui_broadcast()
            return
        previous = self._ui_card_signatures.get(printer_id)
        self._ui_card_signatures[printer_id] = signature
        if previous != signature:
            self._schedule_ui_broadcast()

    def _schedule_ui_broadcast(self) -> None:
        if not state.browser_clients or self._ui_broadcast_pending:
            return
        self._ui_broadcast_pending = True
        coro = self.broadcast_ui()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None:
            task = running.create_task(coro)
            task.add_done_callback(self._ui_broadcast_done)
            return
        loop = self._loop
        if loop is not None and not loop.is_closed() and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            future.add_done_callback(self._ui_broadcast_done)
            return
        self._ui_broadcast_pending = False
        coro.close()

    def _ui_broadcast_done(self, future) -> None:
        self._ui_broadcast_pending = False
        if future.cancelled():
            return
        error = future.exception()
        if error is not None:
            log.warning("[Plugins] ui_update broadcast failed: %s: %s",
                        type(error).__name__, error)

    async def broadcast_ui(self) -> None:
        """Send the filtered snapshot to every browser client (for ui_update)."""
        self._ui_broadcast_pending = False
        self._reset_card_signatures()
        clients = list(state.browser_clients)
        if not clients:
            return
        payloads: dict[str, str] = {}
        dead = set()
        for client in clients:
            user = getattr(client, "_spooler_user", "")
            data = payloads.get(user)
            if data is None:
                snapshot = self.ui_snapshot_for_user(user)
                data = json.dumps({"type": "ui_update", **snapshot})
                payloads[user] = data
            try:
                await client.send(data)
            except Exception as e:
                log.debug("[Plugins] ui_update send failed: %s: %s", type(e).__name__, e)
                dead.add(client)
        state.browser_clients.difference_update(dead)

    # ── activation ───────────────────────────────────────────────────────────
    # ── activation ───────────────────────────────────────────────────────────

    def activation(self, plugin_id: str) -> dict:
        """Which printers can run this plugin (the draft's §5).

        Capabilities are per printer, so a printer that lacks one is reported,
        not a load failure. File capabilities are a per-file condition and do
        not gate activation.
        """
        loaded = self.plugins.get(plugin_id)
        if loaded is None:
            raise KeyError(plugin_id)
        return self.activation_for(loaded.manifest)

    def activation_for(self, m: manifest_mod.Manifest) -> dict:
        """The activation report for a manifest, loaded or only staged (#324)."""
        needed = []
        for name in m.capability_requires:
            cap = capabilities.get(name)
            if cap is not None and cap.scope == capabilities.PRINTER:
                needed.append(name)
        supported: list[str] = []
        unsupported: list[dict] = []
        for printer in state.printers.values():
            have: frozenset[str] = getattr(printer, "capabilities", frozenset())
            missing = [name for name in needed if name not in have]
            if missing:
                unsupported.append({"printer_id": printer.id, "missing": missing})
            else:
                supported.append(printer.id)
        return {"supported": supported, "unsupported": unsupported, "none": not supported}

    def capabilities_of(self, printer_id: str) -> dict[str, bool | None]:
        """Every registry name with a value: supported (True), not (False), file (None).

        An unknown or removed printer gets every name with None, so a reader can
        treat "not there" and "not known" the same way and never gets {}."""
        printer = state.printers.get(printer_id)
        if printer is None:
            # Nothing is known about a printer that is not there: null, not False.
            return {name: None for name in capabilities.CAPABILITIES}
        have: frozenset[str] = getattr(printer, "capabilities", frozenset())
        out: dict[str, bool | None] = {}
        for name, cap in capabilities.CAPABILITIES.items():
            out[name] = (name in have) if cap.scope == capabilities.PRINTER else None
        return out


# ── the core object ─────────────────────────────────────────────────────────

class Core:
    """The one object a plugin gets. Every call is checked against its state."""

    def __init__(self, host: PluginHost, loaded: LoadedPlugin):
        self._host = host
        self._loaded = loaded
        self._suspended = False
        self.plugin_id = loaded.id
        self.prints = PrintsAPI(self)
        self.printers = PrintersAPI(self)
        self.tasks = TasksAPI(self)
        self.settings = SettingsAPI(self)
        self.storage = StorageAPI(self)
        self.ui = UIAPI(self)
        self.notify = NotifyAPI(self)

    def on(self, name: str, handler):
        """Register a handler for one signal. The only core→plugin path."""
        self._check()
        name = signals.validate(name)
        if name.startswith("check:"):
            check_name = name.partition(":")[2]
            if self._loaded.manifest.check(check_name) is None:
                raise manifest_mod.PluginError(
                    f"plugin {self._loaded.id!r} does not declare check {check_name!r} "
                    f"in plugin.toml")
        if not callable(handler):
            raise TypeError("handler must be callable")
        handlers = self._loaded.handlers.setdefault(name, [])
        if handler in handlers:
            return lambda: None
        return _register(handlers, handler)

    def _check(self) -> None:
        if self._suspended or self._loaded.state in (SUSPENDED, STOPPED, DISABLED, FAILED):
            raise PluginSuspended(
                f"plugin {self._loaded.id!r} is {self._loaded.state}; calls into core are refused")


class PrintsAPI:
    """Read-only print records; `on_change` re-reads rather than carrying data."""

    def __init__(self, core: Core):
        self._core = core

    def current(self, printer_id: str) -> dict | None:
        self._core._check()
        return prints.current(printer_id)

    def get(self, print_id: str) -> dict | None:
        self._core._check()
        return prints.get(print_id)

    def recent(self, limit: int = 20) -> list[dict]:
        self._core._check()
        return prints.recent(limit)

    def query(self, *, printer_id: str | None = None, from_ts=None, to_ts=None,
              result: str | None = None, material: str | None = None,
              text: str | None = None, reference: str | None = None,
              ended_after=None, newest_first: bool = False,
              limit: int | None = None) -> list[dict]:
        """Finished records matching the store's filters (see `persistence.query_history`)."""
        self._core._check()
        return prints.query(printer_id=printer_id, from_ts=from_ts, to_ts=to_ts,
                            result=result, material=material, text=text,
                            reference=reference, ended_after=ended_after,
                            newest_first=newest_first, limit=limit)

    def on_change(self, handler):
        self._core._check()
        if not callable(handler):
            raise TypeError("handler must be callable")
        host = self._core._host
        loaded = self._core._loaded

        def adapter(payload: dict) -> None:
            # prints.notify is a sync call; run the handler under the same
            # deadline as any other, off the caller's stack, and bound to the
            # plugin's life so stop/suspend cancels a pending delivery.
            if not loaded.running:
                return
            coro = host._call(loaded, handler, payload, host.short_timeout)
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not None:
                host._spawn(loaded, coro)
                return
            loop = host._loop
            if loop is not None and not loop.is_closed():
                future = asyncio.run_coroutine_threadsafe(coro, loop)
                loaded.tasks.add(future)
                future.add_done_callback(loaded.tasks.discard)
                return
            # No loop anywhere (a script or a sync test): run it, count a failure.
            coro.close()
            try:
                result = handler(payload)
                if asyncio.iscoroutine(result):
                    result.close()
            except Exception as e:
                host._failed(loaded, f"{type(e).__name__}: {e}", handler)
            else:
                loaded.failures.pop(handler, None)
                if loaded.state in (STARTED, LOADED) and loaded.error_key is handler:
                    loaded.error = None
                    loaded.error_key = None

        return prints.subscribe(adapter)


class PrintersAPI:
    """Canonical printer state only: no protocol payloads, no serials."""

    def __init__(self, core: Core):
        self._core = core

    def list(self) -> list[dict]:
        self._core._check()
        return [canonical_printer(p) for p in state.printers.values()]

    def get(self, printer_id: str) -> dict | None:
        self._core._check()
        printer = state.printers.get(printer_id)
        return canonical_printer(printer) if printer is not None else None

    def capabilities(self, printer_id: str) -> dict[str, bool | None]:
        self._core._check()
        return self._core._host.capabilities_of(printer_id)

    def on_change(self, handler):
        """Called at most once per printer per second; read the state in it."""
        self._core._check()
        if not callable(handler):
            raise TypeError("handler must be callable")
        handlers = self._core._loaded.handlers.setdefault(PRINTER_CHANGE, [])
        return _register(handlers, handler)


class TasksAPI:
    """Tasks bound to the plugin's life: cancelled at stop or suspend."""

    def __init__(self, core: Core):
        self._core = core

    def spawn(self, coro, name: str | None = None):
        """Start a task in the host's loop, even when called from setup's thread.

        Returns an `asyncio.Task` from the loop's own thread and a thread-safe
        future when called from the worker thread `setup` runs in; both are
        cancelled at stop or suspend."""
        self._core._check()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        task: asyncio.Future | concurrent.futures.Future
        if loop is None:
            loop = self._core._host._loop
            if loop is None or loop.is_closed():
                raise RuntimeError("no running event loop for a plugin task")
            task = asyncio.run_coroutine_threadsafe(coro, loop)
        else:
            task = loop.create_task(coro)
        if name and isinstance(task, asyncio.Task):
            task.set_name(name)
        loaded = self._core._loaded
        loaded.tasks.add(task)
        task.add_done_callback(loaded.tasks.discard)
        return task


class SettingsAPI:
    """A plugin's declared public settings and write-only secrets."""

    def __init__(self, core: Core):
        self._core = core
        self._data = data_mod.PluginData(core.plugin_id, core._loaded.manifest.settings)

    def get(self, key: str):
        self._core._check()
        return self._data.get(key)

    def all(self) -> dict:
        self._core._check()
        return self._data.all()

    def set(self, key: str, value) -> None:
        self._core._check()
        self._data.set_public(key, value)
        # The plugin knows what it wrote; other plugins may care.
        self._core._host.schedule_settings_changed(
            self._core.plugin_id, [key], exclude=self._core.plugin_id)

    def secret(self, key: str) -> str | None:
        self._core._check()
        return self._data.secret(key)

    def set_secret(self, key: str, value: str | None) -> None:
        self._core._check()
        self._data.set_secret(key, value)


class UIAPI:
    """The plugin's declarative UI items: live, in memory, filtered by the core."""

    def __init__(self, core: Core):
        self._core = core

    def set(self, slot: str, key: str, item) -> None:
        self._core._check()
        self._core._host.set_ui_item(self._core._loaded, slot, key, item)

    def clear(self, slot: str, key: str) -> None:
        self._core._check()
        self._core._host.clear_ui_item(self._core._loaded, slot, key)


class StorageAPI:
    """The plugin's own bounded KV store and files namespace."""

    def __init__(self, core: Core):
        self._core = core
        self._data = data_mod.PluginData(core.plugin_id, core._loaded.manifest.settings)

    def get(self, key: str, default=None):
        self._core._check()
        return self._data.storage_get(key, default)

    def set(self, key: str, value) -> None:
        self._core._check()
        self._data.storage_set(key, value)

    def delete(self, key: str) -> None:
        self._core._check()
        self._data.storage_delete(key)

    def keys(self, prefix: str = "") -> list[str]:
        self._core._check()
        return self._data.storage_keys(prefix)

    def path(self, name: str) -> Path:
        self._core._check()
        return self._data.storage_path(name)


class NotifyAPI:
    """Synchronous notification admission for a plugin's declared templates."""

    def __init__(self, core: Core):
        self._core = core

    def send(self, intent: dict) -> str:
        """Validate, filter and enqueue one notification; returns the admission."""
        self._core._check()
        return self._core._host.notifications.send(self._core._loaded, intent)


# ── helpers ─────────────────────────────────────────────────────────────────

def _version_key(value: object):
    """A small ordering helper for the downgrade record (the plugin still gets
    lifecycle:upgrade and decides what to do). Numeric dotted versions compare
    numerically; a pre-release suffix sorts before the release."""
    if not isinstance(value, str):
        return ((), 0, "")
    base = value.split("+", 1)[0]
    main, _, pre = base.partition("-")
    parts = []
    for piece in main.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return (tuple(parts), 0 if pre else 1, pre)


def _is_downgrade(old: object, new: object) -> bool:
    return _version_key(new) < _version_key(old)


def is_downgrade(old: object, new: object) -> bool:
    """Whether changing from `old` to `new` is a version downgrade."""
    return _is_downgrade(old, new)


def _refuse_forbidden_imports(m: manifest_mod.Manifest) -> None:
    """The import check the draft asks the loader to enforce (§10)."""
    for path in sorted(m.directory.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError) as e:
            raise PluginLoadError(f"{m.id}: cannot read {path.name}: {e}") from e
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for name in names:
                root = name.split(".", 1)[0]
                if root in FORBIDDEN_IMPORTS:
                    raise PluginLoadError(
                        f"{m.id}: {path.relative_to(m.directory)} imports {name!r}; "
                        f"a plugin talks to Spooler through core only")


def _import_plugin(m: manifest_mod.Manifest) -> ModuleType:
    module_name = f"spooler_plugin_{m.id}"
    spec = importlib.util.spec_from_file_location(module_name, m.entry_path)
    if spec is None or spec.loader is None:
        raise PluginLoadError(f"{m.id}: cannot import {m.entry}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        raise PluginLoadError(f"{m.id}: {m.entry} raised {type(e).__name__}: {e}") from e
    return module


def _prepare_plugin(m: manifest_mod.Manifest) -> tuple[ModuleType, dict | None]:
    """The blocking part of loading: scan, import, read the install marker."""
    _refuse_forbidden_imports(m)
    return _import_plugin(m), _marker(m)


def _marker(m: manifest_mod.Manifest) -> dict | None:
    path = m.directory / MARKER_NAME
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("[Plugins] %s: unreadable %s (%s); treating it as a first install",
                    m.id, MARKER_NAME, e)
        return None


def _write_marker(m: manifest_mod.Manifest) -> None:
    try:
        (m.directory / MARKER_NAME).write_text(json.dumps({"version": m.version}))
    except OSError as e:
        log.warning("[Plugins] %s: cannot write %s: %s", m.id, MARKER_NAME, e)


#: The host the process runs. Tests build their own; channels wires this one.
host = PluginHost()
checks.set_host_provider(lambda: host)
