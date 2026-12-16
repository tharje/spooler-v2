"""The print-start check contract (#144 / #182).

A plugin declares a check in ``plugin.toml`` and registers a handler for
``check:print_start``. The core runs every applicable check in parallel before a
print starts and fails open: only an explicit ``{"ok": False, "reason": ...}``
blocks, while a timeout, exception or malformed result is recorded and lets the
start continue.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from . import signals

log = logging.getLogger(__name__)

PRINT_START = "print_start"
SIGNAL = f"check:{PRINT_START}"
SOURCES = frozenset({"queue", "upload", "direct", "scheduled"})

_host_provider: Callable[[], Any] | None = None


def set_host_provider(provider: Callable[[], Any]) -> None:
    """Point the core at the current plugin host (the plugins import it)."""
    global _host_provider
    _host_provider = provider


class CheckError(ValueError):
    """A check request or result that does not match the contract."""


class PrintStartBlocked(Exception):
    """A plugin's print-start check refused the start; ``str()`` is the reason."""


def request_payload(*, printer_id: str, source: str, job_id: str | None = None,
                    print_id: str | None = None) -> dict:
    """Validate and build the payload a check handler receives."""
    if not isinstance(printer_id, str) or not printer_id:
        raise CheckError("a print-start check needs a printer_id")
    if not isinstance(source, str) or source not in SOURCES:
        raise CheckError(
            f"unknown print-start source {source!r}; must be one of {', '.join(sorted(SOURCES))}")
    payload = {"printer_id": printer_id, "source": source}
    for key, value in (("job_id", job_id), ("print_id", print_id)):
        if value is not None:
            if not isinstance(value, str) or not value:
                raise CheckError(f"{key} must be a non-empty string when given")
            payload[key] = value
    signals.validate_payload(SIGNAL, payload)
    return payload


def result_reason(result) -> str | None:
    """Return the blocking reason for an explicit ``ok: false``, else None.

    Raises CheckError for anything that is not a valid check result."""
    if not isinstance(result, dict):
        raise CheckError(f"expected an object with ok and reason, got {type(result).__name__}")
    ok = result.get("ok")
    if not isinstance(ok, bool):
        raise CheckError("'ok' must be true or false")
    reason = result.get("reason", "")
    if not isinstance(reason, str):
        raise CheckError("'reason' must be a string")
    if ok:
        return None
    text = reason.strip()
    if not text:
        raise CheckError("a blocking check needs a non-empty reason")
    return text


def _host():
    return _host_provider() if _host_provider is not None else None


async def check_print_start(*, printer_id: str, source: str,
                            permissions: set[str] | frozenset[str],
                            job_id: str | None = None, print_id: str | None = None) -> str | None:
    """Run the core's print-start gate; returns the blocking reason or None."""
    host = _host()
    if host is None:
        return None
    return await host.check_print_start(
        printer_id=printer_id, source=source, job_id=job_id, print_id=print_id,
        permissions=permissions)


def check_print_start_sync(loop, *, printer_id: str, source: str,
                           permissions: set[str] | frozenset[str],
                           job_id: str | None = None, print_id: str | None = None) -> str | None:
    """Run the gate from a sync HTTP thread against the main event loop.

    Fail open if the bridge itself cannot get the result in time."""
    host = _host()
    if host is None:
        return None
    coro = host.check_print_start(
        printer_id=printer_id, source=source, job_id=job_id, print_id=print_id,
        permissions=permissions)
    try:
        future = asyncio.run_coroutine_threadsafe(coro, loop)
    except Exception:
        coro.close()
        raise
    try:
        return future.result(timeout=host.short_timeout + 5.0)
    except TimeoutError:
        future.cancel()
        log.warning("[Plugins] print_start check bridge timed out; continuing")
        return None
