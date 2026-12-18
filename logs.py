"""Logging setup: level, format and destination in one place.

Modules use the standard library directly (`log = logging.getLogger(__name__)`);
this module only decides how those records reach the console. Called from
server startup and from the test fixture, so both a real run and the suite see
the same lines.

`SPOOLER_LOG_LEVEL`  DEBUG, INFO (default), WARNING or ERROR
`SPOOLER_LOG_FORMAT` a `logging` format string, e.g. "%(name)s: %(message)s"
"""

import logging
import os
import sys

DEFAULT_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_MARK = "_spooler_handler"


class _StdoutHandler(logging.StreamHandler):
    """Write to whatever `sys.stdout` is at emit time.

    The console stream changes under a supervisor (containers, systemd) and is
    replaced by pytest's capture; resolving it per record keeps the lines in
    the same place the users and tests read.
    """

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


def _level(level: str | None = None) -> int:
    name = level or os.environ.get("SPOOLER_LOG_LEVEL")
    if not name:
        # The pre-logging switch: DEBUG=1 meant "the verbose lines", which are
        # now the DEBUG level. Keep it working for existing deployments.
        legacy = os.environ.get("DEBUG", "").lower() in ("1", "true", "yes")
        name = "DEBUG" if legacy else "INFO"
    name = name.upper()
    value = getattr(logging, name, None)
    return value if isinstance(value, int) else logging.INFO


def setup(level: str | None = None) -> None:
    """(Re)install the console handler. Safe to call more than once: only the
    handler this module owns is replaced, so pytest's capture handler and any
    handler a deployment added survive."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _MARK, False):
            root.removeHandler(handler)

    fmt = os.environ.get("SPOOLER_LOG_FORMAT") or DEFAULT_FORMAT
    handler = _StdoutHandler()
    handler.setFormatter(logging.Formatter(fmt, DATE_FORMAT))
    setattr(handler, _MARK, True)
    root.addHandler(handler)
    root.setLevel(_level(level))

    # Third-party chatter: asyncio is noisy at DEBUG, the websockets server
    # announces every listener at INFO. urllib3 logs full request URLs at
    # DEBUG, which for Web Push includes the subscription token.
    logging.getLogger("asyncio").setLevel(max(root.level, logging.INFO))
    logging.getLogger("websockets").setLevel(max(root.level, logging.WARNING))
    logging.getLogger("urllib3").setLevel(max(root.level, logging.WARNING))


def log_startup(version: str, channel: str | None = None) -> None:
    """Log the running version and, for a beta/dev image, that it is not a release."""
    log = logging.getLogger("spooler.startup")
    log.info(f"[Startup] Spooler {version}")
    if channel:
        log.warning(f"[Startup] Unreleased {channel} build {version} — not a release; for testing only.")


def reset() -> None:
    """Remove the console handler (used by the test fixture to leave the root
    logger as it found it)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _MARK, False):
            root.removeHandler(handler)
