"""
Shared runtime state — imported by every other module.

Keeping this separate from the rest of the codebase breaks all potential
circular imports: nothing here imports from within this project.
"""

import asyncio
import json
import logging
import threading
import time

log = logging.getLogger(__name__)


# Set once, the first time this module is imported — which happens very early
# in process startup — so (time.time() - START_TIME) is the server's uptime.
START_TIME: float = time.time()

# { printer_id: PrinterConnection }
printers: dict = {}

# Connected browser WebSocket clients
browser_clients: set = set()

# { printer_id: { str(tray_id): spoolman_spool_id } }
tray_map: dict = {}

# { printer_id: [ {tray_id, spool_id, name, ..., link_status, stale} ] }
# The joined tray→Spoolman inventory (spoolman.rebuild_tray_spools()); a plain
# memory read for to_dict() and the channels, never a network call.
tray_spools: dict = {}

# { printer_id: { str(tray_id): [spoolman_spool_id, ...] } }
# Slots where Canvas auto-link asks which spool it is, with the spools to pick
# from. Any link to the slot answers it. Memory only.
tray_choices: dict = {}

# ── print-field actor ────────────────────────────────────────────────────────
# One lock for every write to a print's person-editable fields (the running
# record's labels, the finished history row and its queue-job mirror), and the
# prints whose end-of-print path has begun. An edit in that gap is refused
# with a clear message until the row exists (or the print left none).
print_fields_lock = threading.RLock()
_finishing_prints: set[str] = set()


def mark_print_finishing(print_id: str) -> None:
    with print_fields_lock:
        _finishing_prints.add(print_id)


def clear_print_finishing(print_id: str) -> None:
    with print_fields_lock:
        _finishing_prints.discard(print_id)


def is_print_finishing(print_id: str) -> bool:
    with print_fields_lock:
        return print_id in _finishing_prints


def reset_print_finishing() -> None:
    """Test isolation: forget any print left mid-ending by a failed test."""
    with print_fields_lock:
        _finishing_prints.clear()


# ── event bus ────────────────────────────────────────────────────────────────
# Printers publish; channels subscribe. Fire-and-
# forget: every subscriber runs in its own task, a subscriber's exception is
# logged and never reaches the publisher or other subscribers, there is no
# ordering guarantee between subscribers, and nothing is retained. Channels
# register explicitly (channels.wire() at startup), never at import time.

_subscriptions: dict = {}   # event name -> [callback]
_dispatched: set = set()    # strong refs to in-flight dispatch tasks
_main_loop: asyncio.AbstractEventLoop | None = None


def subscribe(event: str, callback) -> None:
    """Register a channel callback for an event. Call from wire(), never
    at import time, so tests reset cleanly."""
    _subscriptions.setdefault(event, []).append(callback)


def reset_subscriptions() -> None:
    """Test isolation and re-wiring: forget every subscription."""
    _subscriptions.clear()


# printer id -> the card notice for the print running there: "Too little
# filament: …" (#141). Set and cleared by the filament-check channel.
filament_notices: dict[str, str] = {}
# #315: per printer, how long it takes to get ready (warmup.py's view, read by
# the printer's to_dict). Written only by warmup.py.
warmups: dict[str, dict] = {}
# #313: per printer, the print planned to start there later (planned.py's view,
# read by the printer's to_dict). Written only by planned.py.
planned: dict[str, dict] = {}

# What the loaded spools have left now, during a print (#148): printer id ->
# {str(spool id): grams}, only for spools the print is known to draw from.
# Spoolman's own weight moves when the print ends; this is an estimate.
spool_estimates: dict[str, dict[str, int]] = {}


def remember_loop() -> None:
    """Record the main loop so publish() works from non-loop threads too.
    Called once from server startup, inside the running loop."""
    global _main_loop
    _main_loop = asyncio.get_running_loop()


def main_loop() -> asyncio.AbstractEventLoop | None:
    """The loop publish() dispatches on, or None before startup / after
    shutdown. Lets background jobs schedule work on the main loop from sync
    or thread contexts."""
    if _main_loop is not None and _main_loop.is_closed():
        return None
    return _main_loop


def publish(event: str, printer_id: str = "", printer: dict | None = None,
            data: dict | None = None) -> None:
    """Fire-and-forget dispatch of one event to its subscribers. Sync-safe:
    called from sync code inside the event loop it returns immediately, and
    from other threads it hands the dispatch to the remembered loop."""
    payload = {"printer_id": printer_id, "event": event, "printer": printer,
               "data": data or {}}
    subs = list(_subscriptions.get(event, []))
    if not subs:
        log.debug("[Events] %s (%s): no subscriber", event, printer_id or "-")
        return
    log.debug("[Events] %s (%s) -> %d subscriber(s)", event, printer_id or "-", len(subs))
    try:
        loop = asyncio.get_running_loop()
        for cb in subs:
            task = loop.create_task(_dispatch(cb, payload))
            _dispatched.add(task)
            task.add_done_callback(_dispatched.discard)
    except RuntimeError:
        if _main_loop is not None and not _main_loop.is_closed():
            for cb in subs:
                asyncio.run_coroutine_threadsafe(_dispatch(cb, payload), _main_loop)
            return
        # No loop anywhere (sync context: a plain script, a thread before the
        # server started, a sync test). Run subscribers to completion inline
        # on a throwaway loop — the delivery guarantee the old _emit fallback
        # gave. Never dropped silently.
        loop = asyncio.new_event_loop()
        try:
            for cb in subs:
                loop.run_until_complete(_dispatch(cb, payload))
        finally:
            loop.close()


async def publish_now(event: str, printer_id: str = "", printer: dict | None = None,
                      data: dict | None = None) -> None:
    """Awaited dispatch: subscribers run sequentially (subscription order),
    each error-isolated, and publish_now returns only when all have run.

    For machine-coupled consumers — where the state machine's next
    observable step depends on the subscriber having completed. Everything
    else uses publish() (the fire-and-forget mode; publish_now() is the awaited one)."""
    payload = {"printer_id": printer_id, "event": event, "printer": printer,
               "data": data or {}}
    subs = list(_subscriptions.get(event, []))
    log.debug("[Events] %s (%s) -> %d subscriber(s), awaited",
              event, printer_id or "-", len(subs))
    for cb in subs:
        await _dispatch(cb, payload)


async def _dispatch(cb, payload: dict) -> None:
    try:
        result = cb(payload)
        if asyncio.iscoroutine(result):
            await result
    except Exception as e:
        log.warning(f"[Events] subscriber {getattr(cb, '__name__', repr(cb))} failed "
              f"on {payload['event']}: {type(e).__name__}: {e}")


def _client_can_see(client, printer_id: str) -> bool:
    """A browser WS client may only receive updates for printers its user can see.
    The user (or '' for login-off / single-admin) is stashed on the socket at
    connect time; '' sees everything."""
    user = getattr(client, "_spooler_user", "")
    if not user:
        return True
    try:
        import users
        return users.can_see_printer(user, printer_id)
    except Exception:
        return True


async def broadcast_to_browsers(msg: dict) -> None:
    if not browser_clients:
        return
    # Printer-specific messages are filtered per client by visibility.
    pid = msg.get("printer_id")
    if pid is None and isinstance(msg.get("printer"), dict):
        pid = msg["printer"].get("id")
    if pid is None and isinstance(msg.get("entry"), dict):
        pid = msg["entry"].get("printer_id")      # a history entry
    data = json.dumps(msg)
    dead = set()
    for client in list(browser_clients):
        try:
            if pid is not None and not _client_can_see(client, pid):
                continue
            await client.send(data)
        except Exception:
            dead.add(client)
    browser_clients.difference_update(dead)
