"""An example plugin: report every finished print to the Spooler log.

It shows the round-one contract only — `setup(core)`, lifecycle and event
signals, read-only state (`core.prints`, `core.printers`) and capabilities.
It stores nothing, sends nothing and touches no core module: what is not in
the contract is not needed for a plugin to be useful.

To try it, copy this directory into `DATA_DIR/plugins/print-log/` and restart
Spooler. The lines appear in the normal log with the "spooler.plugin.print-log"
logger name.
"""

import logging
from typing import Any

log = logging.getLogger("spooler.plugin.print-log")

_core: Any = None
_finished = ("event:print_complete", "event:print_cancelled", "event:print_error")


def setup(core):
    global _core
    _core = core
    core.on("lifecycle:start", on_start)
    core.on("lifecycle:stop", lambda payload: log.info("Stopped; no longer reporting prints"))
    core.on("event:print_started", on_started)
    for signal in _finished:
        core.on(signal, on_finished)


def on_start(payload):
    """Say which printers the plugin will work on, from their capabilities."""
    for printer in _core.printers.list():
        caps = _core.printers.capabilities(printer["id"])
        layers = "layer counts" if caps.get("printer.layer") else "no layer counts"
        log.info("%s: ready (%s)", printer.get("name") or printer["id"], layers)


def on_started(payload):
    record = _core.prints.get(payload["data"].get("print_id") or "")
    if record:
        log.info("Started: %s on %s", record["filename"], record["printer_name"])


def on_finished(payload):
    """Read the finished record back: an event carries ids, the record has the details."""
    print_id = payload["data"].get("print_id")
    record = _core.prints.get(print_id) if print_id else None
    if record is None:
        log.info("A print ended (%s) but its record is not there yet", payload["data"].get("end_state"))
        return
    log.info("Finished: %s — %s, %.1f g", record["filename"], record["end_state"],
             record["filament_g"] or 0)
