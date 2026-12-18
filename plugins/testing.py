"""A fake host for plugin authors: the same `core` surface, in memory.

Run a plugin's ``setup`` against it, emit signals and read what it did — no
Spooler, no printer, no data folder. It is a development aid, not a security
boundary and not a second implementation of the contract: the real loader and
its contract tests are the reference.

    host = FakeHost(printers=[{"id": "p1", "name": "Bench",
                               "capabilities": ["printer.layer"]}])
    module = host.load("path/to/plugin.py")
    await host.emit("event:print_started", {"data": {"print_id": "h1"}})
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import inspect
import shutil
import tempfile
from pathlib import Path

import capabilities

from . import checks as checks_mod
from . import notifications as notifications_mod
from . import signals
from . import ui as ui_mod


class FakeHost:
    """The core object a plugin sees, backed by dictionaries."""

    def __init__(self, printers: list[dict] | None = None, prints: list[dict] | None = None,
                 *, checks: dict[str, str] | None = None,
                 notify_result: object = "accepted",
                 notify_results: list[str] | object = None):
        self.plugin_id = "fake"
        self.prints = Prints(prints or [])
        self.printers = Printers(printers or [])
        self.tasks = Tasks()
        self.settings = Settings()
        self.storage = Storage()
        self.ui = UI()
        self.notify = Notify(notify_results if notify_results is not None else notify_result)
        self._checks = dict(checks or {})
        self._handlers: dict[str, list] = {}
        self._closed = False

    # ── the plugin's side ────────────────────────────────────────────────────

    def on(self, name: str, handler):
        signals.validate(name)
        if name.startswith("check:"):
            check_name = name.partition(":")[2]
            if check_name not in self._checks:
                raise ValueError(
                    f"declare check {check_name!r} with FakeHost(checks={{...}})")
        if not callable(handler):
            raise TypeError("handler must be callable")
        handlers = self._handlers.setdefault(name, [])
        handlers.append(handler)

        def unsubscribe() -> None:
            try:
                handlers.remove(handler)
            except ValueError:
                pass

        return unsubscribe

    def load(self, path: str | Path):
        """Import an entry module and call its ``setup(core)``."""
        path = Path(path)
        spec = importlib.util.spec_from_file_location(f"fake_plugin_{path.stem}", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot import {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise RuntimeError(f"{path} has no setup(core)")
        setup(self)
        return module

    # ── driving it ───────────────────────────────────────────────────────────

    async def emit(self, name: str, payload: dict | None = None) -> None:
        data = payload or {}
        signals.validate(name)
        signals.validate_payload(name, data)
        for handler in list(self._handlers.get(name, [])):
            if inspect.iscoroutinefunction(handler):
                await handler(data)
            else:
                handler(data)

    async def check_print_start(self, *, printer_id: str, source: str,
                                permissions: set[str] | frozenset[str],
                                job_id: str | None = None, print_id: str | None = None) -> str | None:
        """Run the registered `check:print_start` handlers; first reason blocks."""
        payload = checks_mod.request_payload(
            printer_id=printer_id, source=source, job_id=job_id, print_id=print_id)
        declared = self._checks.get("print_start")
        if declared is None or declared not in permissions:
            return None

        async def call(handler):
            result = handler(payload)
            if inspect.isawaitable(result):
                result = await result
            return checks_mod.result_reason(result)

        results = await asyncio.gather(*[
            call(handler) for handler in list(self._handlers.get(checks_mod.SIGNAL, []))
        ])
        for reason in results:
            if reason is not None:
                return reason
        return None

    async def lifecycle(self, name: str) -> None:
        await self.emit(f"lifecycle:{name}", {"plugin_id": self.plugin_id})

    async def close(self) -> None:
        self._closed = True
        self.tasks.cancel_all()
        self.storage.cleanup()

    def _check(self) -> None:
        if self._closed:
            raise RuntimeError("the fake host is closed")


class Prints:
    """In-memory print records with change notifications."""

    def __init__(self, records: list[dict]):
        self._records = {r["print_id"]: dict(r) for r in records}
        self._changes: list = []

    def current(self, printer_id: str) -> dict | None:
        return next((dict(r) for r in self._records.values()
                     if r.get("printer_id") == printer_id and r.get("state") != "finished"), None)

    def get(self, print_id: str) -> dict | None:
        record = self._records.get(print_id)
        return dict(record) if record is not None else None

    def recent(self, limit: int = 20) -> list[dict]:
        """Newest first, like the real registry."""
        return [dict(r) for r in list(self._records.values())[-limit:][::-1]]

    def query(self, *, printer_id: str | None = None, from_ts=None, to_ts=None,
              result: str | None = None, material: str | None = None,
              text: str | None = None, reference: str | None = None,
              ended_after=None, newest_first: bool = False,
              limit: int | None = None) -> list[dict]:
        given = {"printer_id": printer_id, "result": result, "material": material,
                 "reference": reference}
        rows = [dict(r) for r in self._records.values()
                if all(r.get(k) == v for k, v in given.items() if v is not None)]
        if newest_first:
            rows.reverse()
        return rows[:limit] if limit is not None else rows

    def on_change(self, handler):
        self._changes.append(handler)

        def unsubscribe() -> None:
            try:
                self._changes.remove(handler)
            except ValueError:
                pass

        return unsubscribe

    def add(self, record: dict) -> None:
        """Make a record (and tell the plugin, as the core would)."""
        self._records[record["print_id"]] = dict(record)
        for handler in list(self._changes):
            handler({"print_id": record["print_id"]})


class Printers:
    """In-memory printer state; capabilities use the real registry."""

    def __init__(self, printers: list[dict]):
        self._printers = {p["id"]: dict(p) for p in printers}
        self._changes: list = []

    def list(self) -> list[dict]:
        return [dict(p) for p in self._printers.values()]

    def get(self, printer_id: str) -> dict | None:
        printer = self._printers.get(printer_id)
        return dict(printer) if printer is not None else None

    def capabilities(self, printer_id: str) -> dict[str, bool | None]:
        printer = self._printers.get(printer_id)
        if printer is None:
            return {name: None for name in capabilities.CAPABILITIES}
        have = set(printer.get("capabilities") or ())
        return {name: (name in have) if cap.scope == capabilities.PRINTER else None
                for name, cap in capabilities.CAPABILITIES.items()}

    def on_change(self, handler):
        self._changes.append(handler)

        def unsubscribe() -> None:
            try:
                self._changes.remove(handler)
            except ValueError:
                pass

        return unsubscribe

    def change(self, printer: dict) -> None:
        """Replace a printer's state and tell the plugin."""
        self._printers[printer["id"]] = dict(printer)
        for handler in list(self._changes):
            handler({"printer_id": printer["id"]})


class Settings:
    """In-memory stand-in for `core.settings` (no manifest validation)."""

    def __init__(self):
        self._values: dict = {}
        self._secrets: dict = {}

    def get(self, key: str):
        if key in self._secrets:
            return None
        return copy.deepcopy(self._values.get(key))

    def all(self) -> dict:
        return copy.deepcopy(self._values)

    def set(self, key: str, value) -> None:
        self._values[key] = copy.deepcopy(value)

    def secret(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set_secret(self, key: str, value: str | None) -> None:
        if value is None or value == "":
            self._secrets.pop(key, None)
        else:
            self._secrets[key] = value


class UI:
    """In-memory stand-in for `core.ui`, with the contract's slot validation."""

    def __init__(self):
        self._items: dict[tuple[str, str], ui_mod.UIItem] = {}

    def set(self, slot: str, key: str, item) -> None:
        ui_mod.validate_key(slot, key)
        self._items[(slot, key)] = ui_mod.validate_live_item(slot, item)

    def clear(self, slot: str, key: str) -> None:
        ui_mod.validate_key(slot, key)
        if slot not in ui_mod.LIVE_SLOTS:
            raise ui_mod.UIError(f"{slot} only accepts static entries in the manifest")
        self._items.pop((slot, key), None)


class Notify:
    """In-memory `core.notify`: records intents and returns configured results.

    ``result`` may be one of "accepted", "muted", "rate_limited", a callable
    taking the intent, or a list consumed in order. Each call validates the
    intent's basic contract shape (unknown keys, flat variables, priority,
    image kind) and records a deep copy in ``sent`` (also aliased as
    ``intents``)."""

    RESULTS = frozenset({"accepted", "muted", "rate_limited"})

    def __init__(self, result: object = "accepted"):
        if result is None:
            result = "accepted"
        self.result = result
        self.sent: list[dict] = []

    @property
    def intents(self) -> list[dict]:
        return self.sent

    def send(self, intent: dict) -> str:
        # Same shape validation as the real host; templates/printers are not
        # checked because FakeHost has no manifest or registry.
        notifications_mod.validate_intent_basics(intent)
        configured = self.result
        if callable(configured):
            outcome = configured(copy.deepcopy(intent))
        elif isinstance(configured, list):
            outcome = configured.pop(0) if configured else "accepted"
        else:
            outcome = configured
        if outcome not in self.RESULTS:
            raise ValueError(f"configured notification result {outcome!r} is not valid")
        self.sent.append(copy.deepcopy(intent))
        return str(outcome)


class Storage:
    """In-memory KV and a temporary files folder for `core.storage`."""
    def __init__(self):
        self._values: dict = {}
        self._root = Path(tempfile.mkdtemp(prefix="spooler-fake-plugin-"))

    def get(self, key: str, default=None):
        return copy.deepcopy(self._values.get(key, default))

    def set(self, key: str, value) -> None:
        self._values[key] = copy.deepcopy(value)

    def delete(self, key: str) -> None:
        self._values.pop(key, None)

    def keys(self, prefix: str = "") -> list[str]:
        return sorted(k for k in self._values if k.startswith(prefix))

    def path(self, name: str) -> Path:
        relative = Path(name)
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
            raise ValueError(f"storage path {name!r} must stay inside files/")
        candidate = (self._root / relative).resolve()
        if self._root.resolve() not in candidate.parents:
            raise ValueError(f"storage path {name!r} leaves files/")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def cleanup(self) -> None:
        shutil.rmtree(self._root, ignore_errors=True)


class Tasks:
    """Tasks bound to the fake host, cancelled on close."""

    def __init__(self):
        self._tasks: set[asyncio.Task] = set()

    def spawn(self, coro, name: str | None = None):
        task = asyncio.ensure_future(coro)
        if name:
            task.set_name(name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def cancel_all(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
