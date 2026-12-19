"""
Printer actions: one implementation per action a user can send to a printer.

Every function validates its input, calls the printer object and returns an
error message (str) or None when the action was accepted. ws_handler is a thin
router on top of this; nothing here knows about WebSockets.
"""

import asyncio
import contextvars

import plugins.checks as plugin_checks
import control
import features
import forensics

from printers.protocol import (
    CMD_CAMERA, CMD_DELETE_FILES, CMD_LIGHT,
    CMD_PAUSE, CMD_RESUME, CMD_STATUS, CMD_STOP,
)

# Who sent the action, for the control log. Set by the caller (ws_handler) for
# the duration of one request; an asyncio task keeps its own copy.
ACTOR: contextvars.ContextVar[str] = contextvars.ContextVar("printer_action_actor", default="")

ERR_NOT_CONNECTED = "Printer not connected"
ERR_NO_FILENAME = "No filename specified"
ERR_BAD_FILENAME = "Invalid filename"

MAX_DELETE_FILES = 50
SPEED_MIN, SPEED_MAX = 10, 200
# CC2 method 1031 takes a speed mode, not a percentage. The firmware indexes a
# table (50/100/130/160 %) with it without a bounds check, so only these go out.
CC2_SPEED_MODES = {50: 0, 100: 1, 130: 2, 160: 3}

# One pending light-refresh task per printer — cancelled when a new light command arrives
_light_refresh_tasks: dict = {}


async def _run_light_refresh(printer) -> None:
    try:
        if printer.printer_type == "cc2":
            await asyncio.sleep(0.5)
            await printer.send_cmd(1002)
            await asyncio.sleep(1.5)
            await printer.send_cmd(1002)
        else:
            await asyncio.sleep(0.4)
            await printer.send_cmd(CMD_STATUS, {})
    except asyncio.CancelledError:
        pass
    finally:
        _light_refresh_tasks.pop(printer.id, None)


def _schedule_light_refresh(printer) -> None:
    old = _light_refresh_tasks.pop(printer.id, None)
    if old:
        old.cancel()
    _light_refresh_tasks[printer.id] = asyncio.create_task(_run_light_refresh(printer))


def bad_filename(filename: str) -> bool:
    """A file name that climbs out of its folder (..), refused everywhere a name comes in."""
    return ".." in filename.replace("\\", "/").split("/")


async def _send(printer, cmd: int, data: dict) -> str | None:
    return None if await printer.send_cmd(cmd, data) else ERR_NOT_CONNECTED


async def pause(printer) -> str | None:
    err = await _send(printer, CMD_PAUSE, {})
    if err is None:
        # So state_reason attributes the resulting pause/stop to "spooler"
        # rather than "printer"/"unknown" when it's observed shortly after.
        printer.mark_spooler_command()
    return err


async def resume(printer) -> str | None:
    return await _send(printer, CMD_RESUME, {})


async def stop(printer) -> str | None:
    err = await _send(printer, CMD_STOP, {})
    if err is None:
        printer.mark_spooler_command()
    return err


async def request_status(printer) -> str | None:
    return await _send(printer, CMD_STATUS, {})


async def camera_on(printer) -> str | None:
    return await _send(printer, CMD_CAMERA, {"Enable": True})


async def set_light(printer, on: bool) -> str | None:
    err = await _send(printer, CMD_LIGHT, {"LightStatus": {"SecondLight": bool(on), "RgbLight": [0, 0, 0]}})
    if err is None:
        _schedule_light_refresh(printer)
    return err


async def set_speed(printer, speed) -> str | None:
    # Out-of-range or non-numeric values are ignored, as before.
    if not isinstance(speed, (int, float)) or not SPEED_MIN <= int(speed) <= SPEED_MAX:
        return None
    if printer.printer_type == "cc2":
        mode = CC2_SPEED_MODES.get(int(speed))
        if mode is None:
            return "Speed must be 50, 100, 130 or 160 % on this printer"
        await printer.send_cmd(1031, {"mode": mode})
    else:
        await printer.send_cmd(CMD_LIGHT, {"PrintSpeedPct": int(speed)})
    return None


async def list_files(printer) -> str | None:
    return None if await printer.request_file_list() else "Could not retrieve file list"


async def start_print(printer, filename, print_opts=None, *,
                      source: str = "direct", job_id: str | None = None,
                      print_id: str | None = None,
                      permissions: set[str] | frozenset[str],
                      owner: str | None = None, via: str | None = None) -> str | None:
    filename = (filename or "").strip()
    if not filename:
        return ERR_NO_FILENAME
    if bad_filename(filename):
        return ERR_BAD_FILENAME
    if not isinstance(print_opts, dict):
        print_opts = None
    reason = await plugin_checks.check_print_start(
        printer_id=printer.id, source=source, job_id=job_id, print_id=print_id,
        permissions=permissions)
    if reason is not None:
        raise plugin_checks.PrintStartBlocked(reason)
    # who started it, for the history ("Me" page); a direct print is not a queue
    # job; the levelling it asked for times its warm-up (#315)
    pending = {
        "owner": owner if owner is not None else (ACTOR.get() or None),
        "leveling": bool(print_opts.get("leveling")) if print_opts else None,
    }
    if via is not None:
        pending["via"] = via
    printer.set_pending_print(**pending)
    forensics.record(f"printer.{printer.printer_type}", "intent", "start_print",
                     {"filename": filename, "print_opts": print_opts or {}},
                     printer_id=printer.id)
    ok = False
    error = None
    try:
        ok = await printer.start_print_file(filename, print_opts=print_opts)
        if not ok:
            error = getattr(printer, "start_error", "") or "Could not start print"
    finally:
        if not ok:      # refused or raised: the next print must not be taken for this one
            printer.clear_pending_print()
            error = error or "Could not start print"
        forensics.record(f"printer.{printer.printer_type}", "decision", "start_print_result",
                         {"ok": bool(ok), "error": error},
                         printer_id=printer.id)
    return None if ok else error


async def delete_files(printer, files) -> str | None:
    # An invalid list is ignored silently, as before.
    if not (isinstance(files, list) and len(files) <= MAX_DELETE_FILES
            and all(isinstance(f, str) and f for f in files)):
        return None
    if printer.printer_type == "cc2":
        await printer.delete_files(files)
    else:
        await printer.send_cmd(CMD_DELETE_FILES, {"FileList": files})
    return None


async def delete_file(printer, filename) -> str | None:
    filename = (filename or "").strip()
    if not filename or bad_filename(filename):
        return ERR_BAD_FILENAME
    if printer.printer_type == "cc2":
        await printer.delete_files([filename])
    elif printer.printer_type == "prusa":
        await printer.delete_file_prusa(filename)
    elif printer.printer_type == "moonraker":
        await printer.delete_file_moonraker(filename)
    else:
        await printer.send_cmd(CMD_DELETE_FILES, {"FileList": [filename]})
    return None


def get_file_info(printer, filename) -> None:
    filename = (filename or "").strip()
    if not filename:
        return
    if "file_info" in printer.capabilities:
        asyncio.create_task(printer.fetch_file_info(filename))
    # A file Spooler never received: read it back while the dialog is open,
    # so its pauses and layer times are known before it starts (#156).
    if "read_back" in printer.capabilities:
        asyncio.create_task(printer.learn_file(filename))


# ── Advanced control (T12) ────────────────────────────────────────────────────

async def _advanced(printer, action: str, params: dict, run) -> str | None:
    err = control.validate_command(printer, action, params, features.is_enabled("advanced_control"))
    if err is None:
        ok = await run()
        err = None if ok else "Not supported by this printer yet"
    control.log_command(ACTOR.get() or "web", printer, action, params, err or "ok")
    return err


async def set_temperature(printer, heater, target) -> str | None:
    return await _advanced(printer, "set_temperature", {"heater": heater, "target": target},
                           lambda: printer.set_temperature(heater, float(target)))


async def set_fan(printer, fan, percent) -> str | None:
    return await _advanced(printer, "set_fan", {"fan": fan, "percent": percent},
                           lambda: printer.set_fan(fan, int(percent)))


async def move_axis(printer, axis, distance) -> str | None:
    return await _advanced(printer, "move_axis", {"axis": axis, "distance": distance},
                           lambda: printer.move_axis(axis, float(distance)))


async def home(printer, axes="XYZ") -> str | None:
    return await _advanced(printer, "home", {"axes": axes}, lambda: printer.home(axes))


async def auto_level(printer) -> str | None:
    return await _advanced(printer, "auto_level", {}, printer.auto_level)


async def pid_calibrate(printer, target) -> str | None:
    return await _advanced(printer, "pid_calibrate", {"target": target},
                           lambda: printer.pid_calibrate(round(float(target))))


async def shaper_calibrate(printer) -> str | None:
    return await _advanced(printer, "shaper_calibrate", {}, printer.shaper_calibrate)


async def heaters_off(printer) -> str | None:
    heaters = [h for h, cap in control.HEATERS.items() if cap in printer.capabilities]
    return await _advanced(printer, "heaters_off", {}, lambda: printer.heaters_off(heaters))


