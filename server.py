#!/usr/bin/env python3
"""
Spooler – Elegoo Centauri Carbon GUI backend
Entry point: starts HTTP, HTTPS, and WebSocket servers.
"""

import asyncio
import contextlib
import logging
import os
import ssl as _ssl
import signal
import sys
import threading
from pathlib import Path


def _load_dotenv() -> None:
    """Load KEY=value pairs from .env files into os.environ.

    Checks /data/.env (persistent volume) then the app directory.
    Existing env vars (from docker -e or --env-file) are never overwritten.
    """
    candidates = [
        Path(os.getenv("DATA_DIR", "/data")) / ".env",
        Path(__file__).parent / ".env",
    ]
    for path in candidates:
        try:
            for raw in path.read_text().splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key and key not in os.environ:
                    os.environ[key] = val.strip()
        except FileNotFoundError:
            pass


_load_dotenv()

try:
    from websockets.asyncio.server import serve as ws_serve
    from websockets.asyncio.server import Server as _WSServer
    from websockets.asyncio.server import ServerConnection as _WSServerConnection
    from websockets.server import ServerProtocol as _WSServerProtocol
    from websockets.protocol import OPEN as _WS_OPEN
    from websockets.frames import CloseCode as _WSCloseCode
except ImportError:
    try:
        from websockets.server import serve as ws_serve  # type: ignore[attr-defined,no-redef]
    except ImportError:
        ws_serve = None  # type: ignore
    _WSServer = None  # type: ignore

import auth
import state
from auth import AUTH_ENABLED, BCRYPT_AVAILABLE, session_cleanup_loop

from notify import channels
import diagnostics
import spaghetti
import dataset
import job_queue
import planned
import print_requests
import idle_guard
import spoolman
from notify import telegram_commands
import update_check
import logs
import uploads
from plugins import host as plugin_host
from backup import check_startup_backup, daily_backup_loop
from http_handler import run_http, run_https, set_ws_adopter
from persistence import (DATA_DIR, cleanup_orphan_snapshots, current_version, load_printers,
                         load_tray_map, migrate_history_ids, open_store, version_channel)
import printaccount
import prints
from printers import PRINTER_TYPES, make_printer
from notify.push import init_vapid
from ws_handler import browser_handler

# Suppress the noisy-but-harmless "did not receive a valid HTTP request"
# error that websockets logs whenever a TCP connection drops before the
# WebSocket handshake completes (browser reconnect races, port scanners, etc.)
class _SuppressIncompleteHandshake(logging.Filter):
    _PHRASES = (
        "did not receive a valid HTTP request",
        "opening handshake failed",
        "invalid Connection header",
    )

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(p in msg for p in self._PHRASES)

logging.getLogger("websockets.server").addFilter(_SuppressIncompleteHandshake())
logging.getLogger("websockets.asyncio.server").addFilter(_SuppressIncompleteHandshake())

HTTP_PORT     = int(os.getenv("HTTP_PORT",  "8080"))
HTTPS_PORT    = int(os.getenv("HTTPS_PORT", "8443"))
WS_PORT       = int(os.getenv("WS_PORT",   "8765"))
WSS_PORT      = int(os.getenv("WSS_PORT",  "8766"))
log = logging.getLogger(__name__)

HTTPS_ENABLED = os.getenv("HTTPS_ENABLED", "true").lower() != "false"

# Wire the auth file path now that DATA_DIR is resolved
auth.set_auth_file(DATA_DIR / "auth.json")

# Create users.json on first run and migrate the legacy single login into it.
import users

users.ensure_initialised()


async def _ledger_sender() -> None:
    """Keep trying to deliver filament deductions to Spoolman (see ledger.py)."""
    import ledger
    import spoolman
    from features import is_enabled
    loop = asyncio.get_running_loop()

    def on_sent(entry, result):
        spoolman._notify_spool_level(result, entry["printer_id"], loop)
        # The tray inventory (the card's grams and gauge) is otherwise only
        # rebuilt by the 60 s refresher; after a booking, refresh it now and
        # repaint that printer instead of leaving the pre-deduction amount.
        spoolman.refresh_after_deduction()
        printer = state.printers.get(entry["printer_id"])
        if printer is not None:
            asyncio.run_coroutine_threadsafe(
                state.broadcast_to_browsers({"type": "printer_update",
                                             "printer": printer.to_dict()}), loop)

    def on_change(summary):
        asyncio.run_coroutine_threadsafe(
            state.broadcast_to_browsers({"type": "ledger_update", **summary}), loop)

    import config
    config.on_change("spoolman.", lambda key, value: ledger.kick())     # new URL/credentials: try again now
    await ledger.sender_loop(lambda: is_enabled("spoolman"), spoolman.spoolman_use,
                             spoolman.find_spool_at_location, on_sent, on_change)


async def _service_daily() -> None:
    """Reminders that count days come due without a print ending; check a few times a day."""
    await asyncio.sleep(120)
    while True:
        for p in list(state.printers.values()):
            p._announce_service_due()
        await asyncio.sleep(6 * 3600)


async def main() -> None:
    diagnostics.install_log_capture()
    logs.setup()
    version, channel = current_version(), version_channel()
    logs.log_startup(version, channel)
    if ws_serve is None:
        print("\n[ERROR] Please install the 'websockets' package first.")
        print("  python3 -m venv venv && . venv/bin/activate && pip install websockets")
        sys.exit(1)

    if not AUTH_ENABLED:
        log.warning("[Auth] AUTH_ENABLED=false – Spooler is open to everyone on the network!")
    elif not BCRYPT_AVAILABLE:
        log.warning("[Auth] 'bcrypt' package not installed – authentication will not work.")
        print("       Install it: pip install bcrypt")
    elif not users.any_users():
        log.info("[Auth] No users configured – first-time setup required via the web UI")
    else:
        n = len(users.list_users())
        log.info(f"[Auth] Authentication enabled ({n} user{'s' if n != 1 else ''})")

    init_vapid()
    # The pre-upgrade snapshot is taken before the first store access, so it
    # copies the store as it was (without migrating it). Then the startup
    # migrations touch the store; keep them all off the loop like every other
    # blocking store call. Opening the store is the one-time step that
    # creates/migrates the schema and imports the 2.x JSON files.
    await asyncio.to_thread(check_startup_backup)
    await asyncio.to_thread(open_store)
    await asyncio.to_thread(migrate_history_ids)
    # One-time: fill labels older prints lack from the job that started them
    # (#240 step 3). Backs the store up first; no-op once it has run.
    await asyncio.to_thread(prints.repair_labels)
    await asyncio.to_thread(printaccount.migrate_active_prints)
    removed = await asyncio.to_thread(cleanup_orphan_snapshots)
    if removed:
        log.info(f"[Snapshots] Removed {removed} orphaned picture file(s)")
    uploads.remove_stale_uploads()

    # Load saved printers
    for entry in load_printers():
        ptype = entry.get("printer_type", "cc1")
        if ptype not in PRINTER_TYPES:
            log.warning(f"[Config] Skipping unknown printer type '{ptype}' for {entry.get('name')}")
            continue
        pc = make_printer(
            ptype,
            entry["id"],
            entry["ip"],
            entry["name"],
            access_code=entry.get("access_code", ""),
        )
        pc.auto_light = bool(entry.get("auto_light", False))
        state.printers[pc.id] = pc
        pc._task = asyncio.create_task(pc.start())
    if state.printers:
        log.info(f"[Config] Loaded {len(state.printers)} saved printer(s)")

    state.tray_map = load_tray_map()
    # Keep the shared Spoolman inventory fresh in the background; the config,
    # the external API and the MQTT/HA projection all read the same snapshot.
    spoolman.start_refresher()

    # Event bus: record the main loop (publish from threads) and
    # subscribe the channels. Before any printer task starts, so the very
    # first events have their subscribers.
    state.remember_loop()
    channels.wire()
    try:
        await plugin_host.host.load_all()
    except Exception:
        # A host bug must be visible with its traceback; Spooler still starts.
        log.exception("[Plugins] loading failed; continuing without plugins")

    asyncio.create_task(session_cleanup_loop())
    asyncio.create_task(daily_backup_loop())
    asyncio.create_task(_ledger_sender())
    asyncio.create_task(spaghetti.watch_loop())
    asyncio.create_task(dataset.collect_loop())
    asyncio.create_task(job_queue.assign_loop())
    asyncio.create_task(planned.watch_loop())
    asyncio.create_task(print_requests.sync_loop())
    asyncio.create_task(idle_guard.watch_loop())
    asyncio.create_task(update_check.check_loop())
    asyncio.create_task(telegram_commands.poll_loop())

    # Startup is done: the bus tells every channel that wants to do one-shot
    # startup work (power reads the switch states). Fire-and-forget, so a slow
    # plug never delays the server.
    state.publish("startup_complete")
    asyncio.create_task(_service_daily())

    # Let the plain HTTP server (port HTTP_PORT) also adopt WebSocket upgrade
    # requests it sees — combo mode, so single-port tunnels/proxies work.
    # Must be registered before the HTTP thread starts accepting connections.
    #
    # This drives websockets' Server/ServerConnection/ServerProtocol directly
    # (the same pieces serve() itself uses internally) since there's no public
    # API for handing it a socket that was accepted outside the library. That
    # internal wiring has changed shape between websockets releases before —
    # requirements.txt pins the version this was written against — so the
    # whole thing is wrapped in a try/except: if it ever breaks again, combo
    # mode is disabled but the app (and printer monitoring) keeps running.
    if _WSServer is not None:
        try:
            async def _combo_create_server():
                raise RuntimeError("combo WS server has no listening socket of its own")

            async def _combo_protocol_handler(connection) -> None:
                try:
                    async with asyncio.timeout(10):
                        await connection.handshake()
                    if connection.protocol.state is not _WS_OPEN:
                        connection.transport.abort()
                        return
                    combo_ws_server.all_connections.add(connection)
                    connection.start_keepalive()
                    try:
                        await browser_handler(connection)
                    except Exception:
                        await connection.close(_WSCloseCode.INTERNAL_ERROR)
                    else:
                        await connection.close()
                    finally:
                        combo_ws_server.all_connections.discard(connection)
                except Exception:
                    connection.transport.abort()
                finally:
                    combo_ws_server.handler_tasks.discard(asyncio.current_task())

            combo_ws_server = _WSServer(_combo_create_server, _combo_protocol_handler)

            # Server.is_serving() delegates to the real asyncio.Server that
            # serve() normally creates via create_server() — we never call
            # that (sockets are adopted individually), so stub in a
            # always-serving stand-in.
            class _AlwaysServing:
                def is_serving(self) -> bool:
                    return True
            combo_ws_server.server = _AlwaysServing()  # type: ignore[assignment]

            def _combo_connection_factory():
                protocol = _WSServerProtocol(max_size=2**20)
                return _WSServerConnection(
                    protocol, combo_ws_server,
                    ping_interval=20, ping_timeout=10, close_timeout=10,
                )

            set_ws_adopter(asyncio.get_running_loop(), _combo_connection_factory)
        except Exception as e:
            log.warning(f"[WS] Combo (same-port) WebSocket support failed to initialize: {e}")
    else:
        log.warning("[WS] Combo (same-port) WebSocket support unavailable — needs a newer 'websockets' package.")

    http_thread = threading.Thread(target=run_http, args=(HTTP_PORT,), daemon=True)
    http_thread.start()

    # Build WSS SSL context — required for WebSocket when accessed via HTTPS
    ssl_ctx = None
    if HTTPS_ENABLED:
        from http_handler import CERT_FILE, KEY_FILE, ensure_ssl_cert
        ensure_ssl_cert()
        if CERT_FILE.exists() and KEY_FILE.exists():
            try:
                ssl_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
                ssl_ctx.load_cert_chain(str(CERT_FILE), str(KEY_FILE))
            except Exception as e:
                log.warning(f"[WSS] SSL context error: {e}")

        https_thread = threading.Thread(target=run_https, args=(HTTPS_PORT,), daemon=True)
        https_thread.start()

    log.info(f"[WS]   Browser WebSocket on ws://0.0.0.0:{WS_PORT}")
    if ssl_ctx:
        log.info(f"[WSS]  Browser WebSocket on wss://0.0.0.0:{WSS_PORT}")

    async with contextlib.AsyncExitStack() as stack:
        await stack.enter_async_context(
            ws_serve(browser_handler, "0.0.0.0", WS_PORT, ping_interval=20, ping_timeout=10)
        )
        if ssl_ctx:
            await stack.enter_async_context(
                ws_serve(browser_handler, "0.0.0.0", WSS_PORT, ssl=ssl_ctx, ping_interval=20, ping_timeout=10)
            )
        print("\n" + "─" * 50)
        print(f"  Spooler {version} is running!")
        if channel:
            print(f"  Unreleased {channel} build — not a release; for testing only.")
        print(f"  HTTP:  http://localhost:{HTTP_PORT}")
        if HTTPS_ENABLED:
            print(f"  HTTPS: https://localhost:{HTTPS_PORT}  ← use this for PWA")
        else:
            print("  HTTPS: disabled (HTTPS_ENABLED=false)")
        print("─" * 50 + "\n")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        await stop.wait()   # run until docker stop / Ctrl-C
        # Save the running prints' filament figures so the next start carries on from here.
        for p in list(state.printers.values()):
            try:
                await p.save_accounting_now()
            except Exception as e:
                log.warning(f"[Shutdown] Could not save accounting for {p.name}: {e}")
        log.info("Shutting down.")


if __name__ == "__main__":
    if "--hash-password" in sys.argv:
        if not BCRYPT_AVAILABLE:
            print("Error: bcrypt is not installed. Run: pip install bcrypt")
            sys.exit(1)
        import getpass
        import bcrypt as _bcrypt  # type: ignore
        pw  = getpass.getpass("Password: ")
        pw2 = getpass.getpass("Confirm:  ")
        if pw != pw2:
            print("Passwords do not match.")
            sys.exit(1)
        print(_bcrypt.hashpw(pw.encode(), _bcrypt.gensalt()).decode())
        sys.exit(0)

    if "--export-history" in sys.argv:
        from export import export_history
        sys.exit(export_history(sys.argv[sys.argv.index("--export-history") + 1:]))

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nShutting down.")
