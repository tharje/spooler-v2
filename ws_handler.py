"""
Browser WebSocket handler: connection management and action dispatch.
"""

import asyncio
import ipaddress
import json
import logging
import os
import urllib.parse
import uuid

import power
import printer_actions
import power_vendors
import state
import buttons
import features
from auth import AUTH_ENABLED, _parse_sid, _session_user, _validate_session
import users


def _ws_user(ws) -> str:
    return getattr(ws, "_spooler_user", "")


def _ws_can_see(ws, printer_id: str) -> bool:
    user = _ws_user(ws)
    if not AUTH_ENABLED or not user:
        return True
    return users.can_see_printer(user, printer_id)


def _ws_has(ws, perm: str) -> bool:
    """Same rule as auth.has_permission: login off or no bound identity → allowed."""
    user = _ws_user(ws)
    if not AUTH_ENABLED or not user:
        return True
    return users.has_permission(user, perm)


# Permission each browser action needs. Anything not listed (including
# actions added later) needs printer.control, so a new action is never open
# to a viewer by accident.
ACTION_PERMISSIONS = {
    "list_printers": "view", "status": "view", "camera_on": "view",
    "list_files": "view", "get_file_info": "view",
    "discover": "printers.manage", "add_printer": "printers.manage",
    "remove_printer": "printers.manage", "update_printer": "printers.manage",
    "link_tray": "filament.manage",
    "start_print": "print.start",
    "delete_file": "print.queue", "delete_files": "print.queue",
    # T12 advanced control
    "set_temperature": "printer.advanced", "set_fan": "printer.advanced",
    "move_axis": "printer.advanced", "home": "printer.advanced",
    "auto_level": "printer.advanced", "heaters_off": "printer.advanced",
    "pid_calibrate": "printer.advanced", "shaper_calibrate": "printer.advanced",
    # Webhook buttons
    "list_buttons": "view", "run_button": "buttons.trigger",
    "save_button": "settings.manage", "delete_button": "settings.manage",
    "detect_power_vendor": "settings.manage",
    "list_power_targets": "settings.manage",
    "test_power_button": "settings.manage",
    "convert_button": "settings.manage",
    "cancel_auto_off": "buttons.trigger",
}
DEFAULT_ACTION_PERMISSION = "printer.control"
from discovery import discover_cc2_printers, discover_printers
from persistence import save_printers
from printers import PRINTER_TYPES, make_printer
from tray_links import set_tray_link

log = logging.getLogger(__name__)

MAX_WS_MSG = 1 * 1024 * 1024  # 1 MB


def _valid_ip_or_host(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        pass
    # Allow simple hostnames: letters, digits, hyphens, dots
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-.")
    return bool(value) and all(c in allowed for c in value) and not value.startswith(".")


def _hostname(value: str) -> str:
    """The host of a URL or a Host header, without scheme, port or case."""
    return (urllib.parse.urlsplit(value if "//" in value else f"//{value}").hostname or "").lower()


_origin_warned: set[str] = set()


def origin_allowed(headers) -> bool:
    """Whether a WebSocket handshake may come from the page that opened it.

    Browsers always send Origin on a WebSocket and a page can't change it, so a
    page on another site is refused (with login off, nothing else would stop
    it from driving the printers). Spooler's own page may sit on another port
    (8080 → the old 8765), so only the host is compared: with the Host header,
    with X-Forwarded-Host from a proxy that rewrites Host, and with any origin
    in WS_ALLOWED_ORIGINS. A client that sends no Origin is not a browser."""
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    allowed = {o.strip().rstrip("/").lower()
               for o in os.getenv("WS_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    if origin.rstrip("/").lower() in allowed:
        return True
    host = _hostname(origin)
    hosts = {_hostname(headers.get("host") or "")}
    hosts |= {_hostname(h) for h in (headers.get("x-forwarded-host") or "").split(",")}
    return bool(host) and host in hosts


async def browser_handler(websocket) -> None:
    try:
        headers = websocket.request.headers
    except AttributeError:
        headers = websocket.request_headers
    if not origin_allowed(headers):
        origin = str(headers.get("origin") or "")[:200]
        if origin not in _origin_warned and len(_origin_warned) < 100:
            _origin_warned.add(origin)
            log.warning(f"[Browser] Refused a WebSocket from the page at {origin}: it is not "
                        "this Spooler's address. Behind a proxy, pass the Host header on, or "
                        "add the address to WS_ALLOWED_ORIGINS.")
        await websocket.close(1008, "Origin not allowed")
        return
    if AUTH_ENABLED:
        cookie_header = headers.get("cookie", "")
        token = _parse_sid(cookie_header)
        valid = _validate_session(token)
        if not valid:
            # No token material here: even an 8-character prefix is a secret
            # fragment, and a stale cookie after a restart is routine.
            log.info("[Browser][Auth] Rejected WS connection — no valid session")
            await websocket.close(1008, "Unauthorized")
            return

    websocket._spooler_user = _session_user(token) if AUTH_ENABLED else ""
    state.browser_clients.add(websocket)
    log.info(f"[Browser] Client connected ({len(state.browser_clients)} total)")

    for p in state.printers.values():
        if _ws_can_see(websocket, p.id):
            await websocket.send(json.dumps({"type": "printer_update", "printer": p.to_dict()}))
    await websocket.send(json.dumps({"type": "tray_map", "tray_map": state.tray_map}))

    try:
        async for raw in websocket:
            if len(raw) > MAX_WS_MSG:
                await websocket.send(json.dumps({"type": "error", "message": "Message too large"}))
                continue
            await handle_browser_message(websocket, raw)
    except Exception:
        pass
    finally:
        state.browser_clients.discard(websocket)
        log.info(f"[Browser] Client disconnected ({len(state.browser_clients)} total)")


async def _dispatch_printer_action(action, printer, msg) -> str | None:
    """Route a per-printer action to printer_actions; returns an error message or None."""
    if action == "pause":
        return await printer_actions.pause(printer)
    if action == "resume":
        return await printer_actions.resume(printer)
    if action == "stop":
        return await printer_actions.stop(printer)
    if action == "status":
        return await printer_actions.request_status(printer)
    if action == "light_on":
        return await printer_actions.set_light(printer, True)
    if action == "light_off":
        return await printer_actions.set_light(printer, False)
    if action == "camera_on":
        return await printer_actions.camera_on(printer)
    if action == "list_files":
        return await printer_actions.list_files(printer)
    if action == "start_print":
        return await printer_actions.start_print(printer, msg.get("filename", ""), msg.get("print_opts"))
    if action == "delete_files":
        return await printer_actions.delete_files(printer, msg.get("files", []))
    if action == "delete_file":
        return await printer_actions.delete_file(printer, msg.get("filename", ""))
    if action == "get_file_info":
        printer_actions.get_file_info(printer, msg.get("filename", ""))
        return None
    if action == "set_speed":
        return await printer_actions.set_speed(printer, msg.get("speed"))
    if action == "set_temperature":
        return await printer_actions.set_temperature(printer, msg.get("heater"), msg.get("target"))
    if action == "set_fan":
        return await printer_actions.set_fan(printer, msg.get("fan"), msg.get("percent"))
    if action == "move_axis":
        return await printer_actions.move_axis(printer, msg.get("axis"), msg.get("distance"))
    if action == "home":
        return await printer_actions.home(printer, msg.get("axes", "XYZ"))
    if action == "auto_level":
        return await printer_actions.auto_level(printer)
    if action == "heaters_off":
        return await printer_actions.heaters_off(printer)
    if action == "pid_calibrate":
        return await printer_actions.pid_calibrate(printer, msg.get("target"))
    if action == "shaper_calibrate":
        return await printer_actions.shaper_calibrate(printer)
    return None


def _power_credentials(msg: dict) -> power_vendors.Credentials:
    """The credentials a detect/list/test request carries (never stored)."""
    return power_vendors.Credentials(
        token=msg.get("token") or None,
        username=msg.get("username") or None,
        password=msg.get("password") or None,
    )


async def _handle_button_action(ws, action, msg, printer_id, loop) -> None:
    """Webhook buttons: list, configure, and fire. Feature-gated; run_button
    and the CRUD responses broadcast the list so every client stays current."""
    if not features.is_enabled("webhook_buttons"):
        await ws.send(json.dumps({"type": "error", "message": "Webhook buttons are turned off"}))
        return

    if action == "list_buttons":
        full = _ws_has(ws, "settings.manage")
        listing = []
        for b in buttons.list_buttons():
            placement = b.get("placement")
            # A button on a printer this client cannot see must not leak that
            # printer (or the button) through the list.
            if placement is not None and not _ws_can_see(ws, placement):
                continue
            entry = b if full else buttons.public_view(b)
            if (b.get("kind") or "webhook") == "power":
                # The switch state is not sensitive; every client that may
                # see the button gets it, so all browsers show the same state.
                entry = {**entry, "state": buttons.get_state(b["id"]),
                         "auto_off_state": power.state_for(b["id"])}
            listing.append(entry)
        await ws.send(json.dumps({"type": "buttons", "buttons": listing}))
        return

    if action == "save_button":
        try:
            fields = {
                "label": msg.get("label"), "url": msg.get("url"),
                "method": msg.get("method") or "POST",
                "body": msg.get("body"),
                "when": msg.get("when") or "any",
                "kind": msg.get("kind") or "webhook",
                "confirm": bool(msg.get("confirm")),
                "placement": msg.get("placement") or None,
                "token": msg.get("token") or None,
                "vendor": msg.get("vendor") or "custom",
                "base_url": msg.get("base_url") or None,
                "target": msg.get("target") or None,
                "username": msg.get("username") or None,
                "password": msg.get("password") or None,
                "auto_off": bool(msg.get("auto_off")),
                "auto_off_delay_min": msg.get("auto_off_delay_min"),
            }
            placement = fields["placement"]
            if placement is not None and placement not in state.printers:
                await ws.send(json.dumps({"type": "error", "message": "Unknown printer"}))
                return
            if msg.get("id"):
                b = buttons.update_button(msg["id"], **fields)
                if b is None:
                    await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
                    return
            else:
                b = buttons.add_button(**fields)
        except ValueError as e:
            await ws.send(json.dumps({"type": "error", "message": str(e)}))
            return
        # A power button on a built-in vendor can be read right away; without
        # this the card says "state unknown" until the button is pressed.
        if b.get("kind") == "power" and b.get("vendor", "custom") != "custom":
            try:
                learned = await loop.run_in_executor(
                    None, power_vendors.read_state, b.get("vendor"),
                    b.get("base_url"), b.get("target") or "",
                    buttons.credentials_for(b))
            except power_vendors.VendorError:
                learned = None
            if learned:
                buttons.set_state(b["id"], learned)
                b = {**b, "state": learned}
                await state.broadcast_to_browsers({"type": "button_state",
                                                   "button_id": b["id"],
                                                   "state": learned})
        await ws.send(json.dumps({"type": "buttons_saved", "button": b}))
        # No button data in the broadcast: it reaches every browser, including
        # clients without settings.manage, and webhook URLs can carry tokens.
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        # A changed definition may retarget the switch: nothing pending survives.
        state.publish("buttons_changed", data={"button_id": b["id"]})
        return

    if action == "detect_power_vendor":
        creds = _power_credentials(msg)
        try:
            vendor = await loop.run_in_executor(None, power_vendors.detect,
                                                msg.get("base_url"), creds)
        except power_vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_vendor", "vendor": None,
                                      "base_url": msg.get("base_url"),
                                      "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_vendor", "vendor": vendor,
                                  "base_url": msg.get("base_url")}))
        return

    if action == "list_power_targets":
        try:
            targets = await loop.run_in_executor(
                None, power_vendors.list_targets, msg.get("vendor") or "",
                msg.get("base_url"), _power_credentials(msg))
        except power_vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_targets", "targets": [],
                                      "vendor": msg.get("vendor"),
                                      "base_url": msg.get("base_url"),
                                      "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_targets", "targets": targets,
                                  "vendor": msg.get("vendor"),
                                  "base_url": msg.get("base_url")}))
        return

    if action == "test_power_button":
        try:
            state_ = await loop.run_in_executor(
                None, power_vendors.read_state, msg.get("vendor") or "",
                msg.get("base_url"), msg.get("target") or "", _power_credentials(msg))
        except power_vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_test", "state": None,
                                      "vendor": msg.get("vendor"),
                                      "target": msg.get("target"), "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_test", "state": state_,
                                  "vendor": msg.get("vendor"),
                                  "target": msg.get("target")}))
        return

    if action == "cancel_auto_off":
        cancelled = await power.cancel(msg.get("button_id") or "")
        await ws.send(json.dumps({
            "type": "info" if cancelled else "error",
            "message": ("Automatic switch-off cancelled" if cancelled
                        else "No automatic switch-off is pending"),
        }))
        return

    if action == "convert_button":
        b = buttons.get_button(msg.get("button_id") or "")
        if not b:
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        try:
            converted = buttons.convert_to_home_assistant(b)
        except ValueError as e:
            await ws.send(json.dumps({"type": "error", "message": str(e)}))
            return
        await ws.send(json.dumps({"type": "buttons_saved", "button": converted}))
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        return

    if action == "delete_button":
        removed = msg.get("button_id") or ""
        buttons.remove_button(removed)
        await ws.send(json.dumps({"type": "info", "message": "Button removed"}))
        # No button data in the broadcast: it reaches every browser, including
        # clients without settings.manage, and webhook URLs can carry tokens.
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        state.publish("buttons_changed", data={"button_id": removed})
        return

    # run_button — a button has exactly one placement: the menu (fired without
    # a printer) or one printer's card (fired with that printer).
    b = buttons.get_button(msg.get("button_id") or "")
    if not b:
        await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
        return
    if printer_id:
        printer = state.printers.get(printer_id)
        if not printer or not _ws_can_see(ws, printer.id):
            await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
            return
        if b.get("placement") is None:
            await ws.send(json.dumps({"type": "error", "message": "This button is for the menu, not a printer"}))
            return
        if b["placement"] != printer_id:
            await ws.send(json.dumps({"type": "error", "message": "This button is not for this printer"}))
            return
    elif b.get("placement") is not None:
        await ws.send(json.dumps({"type": "error",
                                  "message": "This button is for a printer, not the menu"}))
        return
    elif b.get("when") == "idle":
        await ws.send(json.dumps({"type": "error",
                                  "message": "This button needs a printer context to check the idle guard"}))
        return
    else:
        printer = None
    # A manual press is a deliberate action: power.py drops any pending auto-off.
    state.publish("button_pressed", printer_id=printer_id or "", data={"button_id": b["id"]})
    res = await loop.run_in_executor(None, buttons.fire_button, b, printer, _ws_user(ws))
    await ws.send(json.dumps({"type": "button_result", "button_id": b["id"],
                              "label": b.get("label"), **res}))
    if res.get("state") is not None:
        await state.broadcast_to_browsers({"type": "button_state",
                                           "button_id": b["id"],
                                           "state": res["state"]})


async def handle_browser_message(ws, raw: str) -> None:
    try:
        msg = json.loads(raw)
    except Exception:
        return

    action     = msg.get("action")
    printer_id = msg.get("printer_id")
    printer    = state.printers.get(printer_id)
    loop       = asyncio.get_running_loop()

    need = ACTION_PERMISSIONS.get(action, DEFAULT_ACTION_PERMISSION)
    if not _ws_has(ws, need):
        await ws.send(json.dumps({"type": "error", "message": "You don't have permission to do that."}))
        return

    if action == "list_printers":
        for p in state.printers.values():
            if _ws_can_see(ws, p.id):
                await ws.send(json.dumps({"type": "printer_update", "printer": p.to_dict()}))
        return

    if action == "discover":
        await ws.send(json.dumps({"type": "info", "message": "Scanning network…"}))
        known_ips = {p.ip for p in state.printers.values()}

        # CC1 (UDP broadcast) and CC2 (MQTT port scan) run in parallel
        cc1_found, cc2_ips = await asyncio.gather(
            loop.run_in_executor(None, discover_printers),
            loop.run_in_executor(None, discover_cc2_printers, known_ips),
        )

        new_count = 0
        for dev in cc1_found:
            pid = dev.get("MainboardID") or dev.get("SerialNumber") or dev.get("_ip")
            if pid not in state.printers:
                name = dev.get("Name") or dev.get("MachineName") or f"Printer {len(state.printers)+1}"
                ip   = dev.get("MainboardIP") or dev.get("_ip")
                pc   = make_printer("cc1", pid, ip, name, mainboard_id=pid)
                state.printers[pid] = pc
                pc._task = asyncio.create_task(pc.start())
                new_count += 1
        if new_count:
            await loop.run_in_executor(None, save_printers, state.printers)

        total = len(cc1_found) + len(cc2_ips)
        await ws.send(json.dumps({"type": "info", "message": f"Found {total} device(s)"}))
        if cc2_ips:
            await ws.send(json.dumps({"type": "cc2_discovered", "ips": cc2_ips}))
        return

    if action == "add_printer":
        ip           = msg.get("ip", "").strip()
        name         = msg.get("name", f"Printer {len(state.printers)+1}").strip()
        printer_type = msg.get("printer_type", "cc1")
        access_code  = msg.get("access_code", "").strip()
        if not ip:
            await ws.send(json.dumps({"type": "error", "message": "IP address required"}))
            return
        if not _valid_ip_or_host(ip):
            await ws.send(json.dumps({"type": "error", "message": "Invalid IP address or hostname"}))
            return
        if printer_type not in PRINTER_TYPES:
            await ws.send(json.dumps({"type": "error", "message": f"Unknown printer type: {printer_type}"}))
            return
        if any(p.ip == ip for p in state.printers.values()):
            await ws.send(json.dumps({"type": "info", "message": "A printer with that IP is already added"}))
            return
        pid = uuid.uuid4().hex
        pc = make_printer(printer_type, pid, ip, name, access_code=access_code)
        pc.auto_light = bool(msg.get("auto_light")) and pc.supports_light
        state.printers[pid] = pc
        pc._task = asyncio.create_task(pc.start())
        await loop.run_in_executor(None, save_printers, state.printers)
        await ws.send(json.dumps({"type": "info", "message": f"Adding {name} ({ip})…"}))
        return

    if action == "remove_printer":
        p = state.printers.pop(printer_id, None)
        if p:
            p.stop()
        # Its buttons go with it: a button placed on a removed printer would be
        # invisible, un-fireable and still count against the caps.
        orphans = [b["id"] for b in buttons.list_buttons() if b.get("placement") == printer_id]
        for button_id in orphans:
            buttons.remove_button(button_id)
        await loop.run_in_executor(None, save_printers, state.printers)
        await state.broadcast_to_browsers({"type": "printer_removed", "printer_id": printer_id})
        if orphans:
            await state.broadcast_to_browsers({"type": "buttons_changed"})
        return

    if action == "update_printer":
        p = state.printers.get(printer_id)
        if not p:
            return
        new_name = msg.get("name", "").strip()
        if new_name:
            p.name = new_name
        needs_reconnect = False
        new_ip = msg.get("ip", "").strip()
        if new_ip and new_ip != p.ip:
            if any(q.ip == new_ip for q in state.printers.values() if q is not p):
                await ws.send(json.dumps({"type": "error", "message": "A printer with that IP is already added"}))
                return
            p.ip = new_ip
            needs_reconnect = True
        new_code = msg.get("access_code", "").strip()
        if new_code and new_code != p.access_code:
            p.access_code = new_code
            needs_reconnect = True
        if "auto_light" in msg:
            p.auto_light = bool(msg["auto_light"]) and p.supports_light
        if needs_reconnect:
            p.stop()
            p._task = asyncio.create_task(p.start())
        await loop.run_in_executor(None, save_printers, state.printers)
        await p._broadcast_state()
        return

    if action == "link_tray":
        pid      = printer_id
        tray_id  = msg.get("tray_id")
        spool_id = msg.get("spool_id")  # int or null
        mode     = msg.get("mode")
        if mode not in (None, "correct", "swap"):
            return
        if pid is None or tray_id is None or not _ws_can_see(ws, pid):
            return
        await set_tray_link(pid, tray_id, spool_id, mode=mode)
        return

    if action in ("list_buttons", "save_button", "delete_button", "run_button",
                  "detect_power_vendor", "list_power_targets", "test_power_button",
                  "convert_button", "cancel_auto_off"):
        await _handle_button_action(ws, action, msg, printer_id, loop)
        return

    if not printer or not _ws_can_see(ws, printer.id):
        await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
        return

    printer_actions.ACTOR.set(_ws_user(ws))
    err = await _dispatch_printer_action(action, printer, msg)
    if err:
        await ws.send(json.dumps({"type": "error", "message": err}))
