"""
CC1 printer connection via WebSocket (SDCP protocol).
"""

import asyncio
import json
import logging
import re
import time
from typing import Any

import forensics
import state
from persistence import dump_raw_message
from printers.base import PrinterConnection, classify_offline_reason
from uploads import CC1_UPLOAD_CHUNK, UploadError, forward_timeout, post_multipart_chunked
from printers.protocol import (
    CMD_ATTRS, CMD_CAMERA, CMD_CANVAS, CMD_HOME_AXIS, CMD_LIGHT, CMD_LIST_FILES, CMD_MOVE_AXIS, CMD_SET_STATUS,
    CMD_PAUSE, CMD_RESUME, CMD_START, CMD_STATUS, CMD_STOP, decode_printinfo, make_msg,
)
from spoolman import spoolman_set_location

log = logging.getLogger(__name__)

try:
    from websockets.asyncio.client import connect as ws_connect
except ImportError:     # websockets < 13 legacy layout
    from websockets.client import connect as ws_connect  # type: ignore[attr-defined, no-redef]

PRINTER_PORT = 3030

# What a busy CC1 is doing, from Elegoo's SDK enums. 20 = leveling was seen on a
# real CC1 (2026-10-07: PrintInfo.Status 20 with nozzle 140 and bed 60 already at
# target while the printer was leveling); the SDK-derived labels for 15, 16 and 19
# are not verified and disagree with printers/base.py's comments. PrintInfo.Status first
# (a print's own steps), then the machine-level CurrentStatus mode.
_PHASE_BY_PRINT_STATUS = {
    1: "Homing", 10: "Checking file", 11: "Checking printer", 15: "Leveling",
    16: "Heating", 17: "Resonance test", 18: "Starting print", 19: "Leveling",
    20: "Leveling", 21: "Homing", 22: "Resonance test",
    23: "Loading filament", 24: "Unloading filament",
    25: "Filament unload problem", 26: "Filament unload paused",
}
_PHASE_BY_MACHINE_MODE = {
    4: "Self-check", 5: "Leveling", 6: "Resonance test", 7: "Busy",
    8: "Checking file", 9: "Homing", 10: "Unloading filament", 11: "PID calibration",
}
# Rejected-command reasons (Data.Ack), from Elegoo's SDK; 0 means accepted.
_ACK_MESSAGES = {
    1: "the printer is busy or refused the command",
    2: "the file wasn't found on the printer",
    3: "the file failed the printer's MD5 check",
    4: "the printer couldn't read the file",
    5: "the file's format or resolution doesn't match the printer",
    6: "the file is for a different printer model",
}
# Starting a just-uploaded file: retries while the printer still says "file not found".
START_RETRIES     = 5
START_RETRY_DELAY = 2.0
START_ACK_TIMEOUT = 5.0
# Liveness. A power cut sends no FIN and WebSocket pings are off (the firmware
# ignores them), so the socket alone kept a powered-off CC1 "connected" for
# about 16 minutes, until the kernel gave up retransmitting. The printer answers
# the status request, so silence is the honest test: two missed answers and a
# bit of margin means it is gone.
POLL_INTERVAL_S  = 5
STATUS_EVERY_S   = 20
STATUS_SILENCE_S = 45
_CMD_NAMES = {128: "Start print", 129: "Pause", 130: "Stop", 131: "Resume"}

_TIME_RE = re.compile(r'_(?:(\d+)h)?(\d+)m(?:(\d+)s)?\.[^.]+$')

def _parse_print_time(filename: str) -> int | None:
    """Extract estimated print time in seconds from Elegoo slicer filename."""
    m = _TIME_RE.search(filename)
    if m:
        h    = int(m.group(1) or 0)
        mins = int(m.group(2))
        secs = int(m.group(3) or 0)
        total = h * 3600 + mins * 60 + secs
        return total if total > 0 else None
    return None


# Spooler fan name -> SDCP CurrentFanSpeed / TargetFanSpeed key (both in %).
_FAN_KEYS = {"part": "ModelFan", "aux": "AuxiliaryFan", "chamber": "BoxFan"}


def _fan_percents(fans) -> dict:
    if not isinstance(fans, dict):
        return {}
    out = {}
    for name, key in _FAN_KEYS.items():
        v = fans.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[name] = round(max(0, min(100, v)))
    return out


class CC1Connection(PrinterConnection):
    # PrintInfo.Status 20 was seen on a real CC1 while it levelled (2026-10-07, with
    # nozzle 140 and bed 60 already at target; see _PHASE_BY_PRINT_STATUS). Elegoo's
    # SDK also names 15 and 19 levelling; unverified on a printer, so not counted (#325).
    LEVELLING_STATUSES = frozenset({20})
    # Advanced control over SDCP: the commands the printer's own web page
    # (port 80) sends -- 403 for temperatures and fans, 401 to jog, 402 to home.
    # Leveling, PID and the resonance test exist in the firmware but have no
    # SDCP command. Limits are assumed (printer.cfg allows more).
    capabilities = frozenset({"temp_nozzle", "temp_bed", "fan_part", "fan_aux", "fan_chamber",
                              "move", "home", "home_axes", "upload", "light", "layer"})
    tray_slots = 4
    limits = {"nozzle": {"max": 300, "assumed": True}, "bed": {"max": 100, "assumed": True}}

    def __init__(self, printer_id: str, ip: str, name: str,
                 mainboard_id: str = "", access_code: str = "") -> None:
        super().__init__(printer_id, ip, name, mainboard_id,
                         printer_type="cc1", access_code=access_code)
        self.ws: Any = None
        self._cached_filename     = ""
        self._prev_active_tray_id = -2   # sentinel: not yet seen
        self._canvas_poll_task: asyncio.Task | None = None
        self._warned_slots        = False
        self._start_ack: asyncio.Future | None = None   # Future for the Ack of the pending start command

    async def connect(self) -> None:
        self._prev_active_tray_id = -2
        url = f"ws://{self.ip}:{PRINTER_PORT}/websocket"
        try:
            self._plog(f"Connecting to {url} …")
            # Disable WS-level pings — CC1 firmware doesn't respond to them,
            # which causes spurious disconnects. App-level keepalive handles this.
            self.ws = await ws_connect(url, ping_interval=None)
            self._mark_seen()       # the handshake is the printer talking
            self.connected = True
            self._mark_online()
            self._warned_slots = False
            log.info(f"[Printer {self.name}] Connected!")
            await self._broadcast_state()
            await self.send_cmd(CMD_ATTRS, {})
            await self.send_cmd(CMD_STATUS, {})
            await self.send_cmd(CMD_CAMERA, {"Enable": True})
            await self.send_cmd(CMD_CANVAS, {})
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, self._sync_spoolman_locations)
        except Exception as e:
            self._plog(f"Connection failed: {e}")
            self._mark_offline(classify_offline_reason(e))
            if " 500" in str(e):
                # The CC1 accepts at most 5 WebSocket clients and answers the
                # 6th with HTTP 500 "too many client" (reported by pycentauri).
                log.warning(f"[Printer {self.name}] HTTP 500 usually means the printer's 5 connection "
                      f"slots are taken (slicer, Elegoo app, web UI, Home Assistant ...). "
                      f"Close one of them and Spooler will connect on the next retry.")
                if not self._warned_slots:
                    self._warned_slots = True
                    await state.broadcast_to_browsers({
                        "type": "error",
                        "message": f"{self.name}: the printer refused the connection — all 5 of its "
                                   f"connection slots may be in use (slicer, Elegoo app, web UI, Home Assistant).",
                    })
            self.connected = False
            await self._broadcast_state()
            return

        self._canvas_poll_task = asyncio.create_task(self._keepalive_poller())
        dropped: Exception | None = None
        try:
            async for raw in self.ws:
                await self._handle_message(raw)
        except Exception as e:
            dropped = e
            log.info(f"[Printer {self.name}] Disconnected: {e}")
        finally:
            if self._canvas_poll_task:
                self._canvas_poll_task.cancel()
                try:
                    await self._canvas_poll_task
                except asyncio.CancelledError:
                    pass
            self.connected = False
            # The outage starts now, not at the next failed connect. The liveness
            # watchdog may already have marked it "silent" before closing the
            # socket, so a reason that is already set wins.
            if self.offline_reason is None:
                self._mark_offline(classify_offline_reason(dropped) if dropped else "error")
            self.ws = None
            await self._broadcast_state()

    def _update_phase(self) -> None:
        pi = decode_printinfo(self.status.get("PrintInfo") or {}) if isinstance(self.status.get("PrintInfo"), dict) else {}
        label = _PHASE_BY_PRINT_STATUS.get(pi.get("Status"), "")  # type: ignore[arg-type]  # raw payload: an absent Status is a valid miss
        if not label and pi.get("Status") in (0, None):
            arr = self.status.get("CurrentStatus")
            if isinstance(arr, list) and arr:
                mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
                label = _PHASE_BY_MACHINE_MODE.get(mode, "")
        self.phase = label

    def _protocol_reason_hint(self) -> dict | None:
        # Nothing in Elegoo's SDK or the SDCP spec tells us where (or whether)
        # CC1 reports the codes its screen shows (101, 304, ...; see
        # printers/error_codes.py CC1_ERROR_CODES), so only what the status
        # itself says is used: PrintInfo.Status 14 means "stopped because of an
        # error", and a non-zero ErrorNumber (SDCP spec field) is kept raw.
        pi = decode_printinfo(self.status.get("PrintInfo") or {}) if isinstance(self.status.get("PrintInfo"), dict) else {}
        err = pi.get("ErrorNumber")
        if pi.get("Status") != 14 and not err:
            return None
        return {
            "code":     err if err else "",
            "category": "unknown",
            "message":  ("The printer stopped the print because of an error. "
                         "The details are shown on the printer's screen.") if pi.get("Status") == 14 else "",
            "action":   "",
            "raw":      {"Status": pi.get("Status"), "ErrorNumber": err,
                         "CurrentStatus": self.status.get("CurrentStatus")},
        }

    async def _keepalive_poller(self) -> None:
        """Ask for status every STATUS_EVERY_S, and drop a silent connection.

        `connect()` has just asked, so the first request waits a full interval.
        """
        last_ask = time.monotonic()
        while True:
            await asyncio.sleep(POLL_INTERVAL_S)
            if not self.connected:
                break
            if self.last_seen is not None and time.time() - self.last_seen > STATUS_SILENCE_S:
                await self._drop_silent_connection()
                break
            if time.monotonic() - last_ask >= STATUS_EVERY_S:
                last_ask = time.monotonic()
                await self.send_cmd(CMD_STATUS, {})
                if self.status.get("AmsConnectStatus"):
                    await self.send_cmd(CMD_CANVAS, {})

    async def _drop_silent_connection(self) -> None:
        """Show the printer offline now, then close the dead socket so the
        reconnect loop in `start()` takes over and finds it when it is back."""
        log.info(f"[Printer {self.name}] No answer for {STATUS_SILENCE_S} s — marking disconnected")
        self.connected = False
        self._mark_offline("silent")
        await self._broadcast_state()
        ws = self.ws
        if ws is not None:
            try:
                await ws.close()
            except Exception as e:
                log.debug("[Printer %s] closing the silent socket: %s", self.name, e)

    async def set_light(self, on: bool) -> bool:
        return await self.send_cmd(CMD_LIGHT, {"LightStatus": {"SecondLight": bool(on), "RgbLight": [0, 0, 0]}})

    async def set_temperature(self, heater: str, target: float) -> bool:
        key = {"nozzle": "TempTargetNozzle", "bed": "TempTargetHotbed"}.get(heater)
        if key is None:
            return False
        return await self.send_cmd(CMD_SET_STATUS, {key: round(target)})

    async def heaters_off(self, heaters: list) -> bool:
        return await self.send_cmd(CMD_SET_STATUS, {"TempTargetNozzle": 0, "TempTargetHotbed": 0})

    async def set_fan(self, fan: str, percent: int) -> bool:
        key = _FAN_KEYS.get(fan)
        if key is None:
            return False
        return await self.send_cmd(CMD_SET_STATUS, {"TargetFanSpeed": {key: int(max(0, min(100, percent)))}})

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        return await self.send_cmd(CMD_MOVE_AXIS, {"Axis": axis.upper(), "Step": distance_mm})

    async def home(self, axes: str = "XYZ") -> bool:
        # The web page homes "X", "Y", "Z" or "XYZ"; anything else goes one axis at a time.
        axes = axes.upper()
        if axes in ("X", "Y", "Z", "XYZ"):
            return await self.send_cmd(CMD_HOME_AXIS, {"Axis": axes})
        results = [await self.send_cmd(CMD_HOME_AXIS, {"Axis": a}) for a in axes]
        return bool(results) and all(results)

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        # SDCP v3 upload form (S-File-MD5/Check/Offset/Uuid/TotalSize/File), in 1 MB
        # pieces: checked against a real CC1 with an 8.5 MB file, which it refuses
        # (connection reset) when sent as one piece.
        size = local_path.stat().st_size
        loop = asyncio.get_running_loop()

        def _send():
            post_multipart_chunked(self.ip, 80, "/uploadFile/upload", local_path, remote_name,
                                   timeout=forward_timeout(min(size, CC1_UPLOAD_CHUNK)))
        try:
            await loop.run_in_executor(None, _send)
        except OSError as e:
            raise UploadError(f"Could not reach the printer: {e}") from e
        log.info(f"[Printer {self.name}] CC1 upload of {remote_name} ({size} bytes) done")
        if start_after:
            return await self.start_print_file(remote_name)
        return True

    async def start_print_file(self, filename: str, print_opts: dict | None = None) -> bool:
        if filename.startswith("/usb/"):
            prefix, bare = "/usb", filename[5:]
        elif filename.startswith("/local/"):
            prefix, bare = "/local", filename[7:]
        else:
            prefix, bare = "/local", filename
        self._cached_filename = bare
        opts = print_opts or {}
        log.info(f"[Printer {self.name}] CC1 start print: prefix={prefix!r} file={bare!r} opts={opts}")
        data = {
            "Filename":           bare,
            "StartLayer":         0,
            "Calibration_switch": 1 if opts.get("leveling")     else 0,
            "PrintPlatformType":  1 if opts.get("smooth_plate") else 0,
            "Tlp_Switch":         1 if opts.get("timelapse")    else 0,
            "slot_map":           [],
            "path_prefix":        prefix,
        }
        # Right after an upload the printer answers "file not found" (Ack 2) for a
        # moment while it registers the new file, so wait for the Ack and retry that one.
        for attempt in range(START_RETRIES + 1):
            ack = await self._send_start(data)
            if ack != 2 or attempt == START_RETRIES:
                break
            await asyncio.sleep(START_RETRY_DELAY)
        if ack is False:
            return False
        if ack in (0, None):     # accepted, or no answer in time (older behaviour: assume sent)
            return True
        why = _ACK_MESSAGES.get(ack, f"error code {ack}")
        log.warning(f"[Printer {self.name}] CC1 command {CMD_START} rejected, Ack={ack}")
        await state.broadcast_to_browsers({
            "type": "error",
            "message": f"{self.name}: {_CMD_NAMES[CMD_START]} was rejected — {why}.",
        })
        return False

    async def _send_start(self, data: dict):
        """Send a start command and return its Ack: a number, None if none came in
        time, or False if the command could not be sent at all."""
        self._start_ack = asyncio.get_running_loop().create_future()
        try:
            if not await self.send_cmd(CMD_START, data):
                return False
            try:
                return await asyncio.wait_for(asyncio.shield(self._start_ack), START_ACK_TIMEOUT)
            except TimeoutError:
                return None
        finally:
            self._start_ack = None

    async def send_cmd(self, cmd: int, data: dict) -> bool:
        if not self.ws or not self.connected:
            return False
        msg = make_msg(cmd, data, self.mainboard_id)
        text = json.dumps(msg)
        try:
            await self.ws.send(text)
            forensics.record_wire(self.id, "cc1_ws", "tx", text, decoded=msg,
                                  method=cmd, correlation_id=msg.get("Id"),
                                  print_id=self.forensic_print_id())
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Send error: {e}")
            return False

    def _sync_spoolman_locations(self) -> None:
        for spool_id in (state.tray_map.get(self.id) or {}).values():
            if spool_id is not None:
                spoolman_set_location(spool_id, self.id)

    def _apply_canvas(self, ci: dict) -> None:
        """Store canvas_info in status and account for a tray change."""
        self.status["canvas_info"] = ci
        active_tray = ci.get("active_tray_id", -1)
        if active_tray != self._prev_active_tray_id:
            from_idle = self._prev_active_tray_id < 0
            prev_active = self._prev_active_tray_id
            self._prev_active_tray_id = active_tray
            spool_id = (state.tray_map.get(self.id) or {}).get(str(active_tray)) if active_tray >= 0 else None
            forensics.record("printer.cc1", "state", "active_tray_changed",
                             {"previous": prev_active, "active_tray": active_tray,
                              "spool_id": spool_id, "from_idle": from_idle},
                             printer_id=self.id, print_id=self.forensic_print_id())
            self._on_tray_change(spool_id, from_idle=from_idle)
            log.info(f"[Printer {self.name}] Active tray changed → {active_tray}, spool {spool_id}")

    async def _handle_message(self, raw: str | bytes) -> None:
        self._mark_seen()
        dump_raw_message(self.id, "cc1_ws", raw)
        try:
            msg = json.loads(raw)
        except Exception:
            forensics.record_wire(self.id, "cc1_ws", "rx", raw, decoded=None,
                                  print_id=self.forensic_print_id())
            return
        forensics.record_wire(self.id, "cc1_ws", "rx", raw, decoded=msg,
                              correlation_id=msg.get("Id"),
                              print_id=self.forensic_print_id())
        log.debug("[Printer %s] cc1 message: %s (%d B)", self.name,
                  ",".join(sorted(msg)[:4]) or "?", len(raw))

        if "Status" in msg and isinstance(msg["Status"], dict):
            prev_canvas = self.status.get("canvas_info")
            self.status = msg["Status"]
            self.status["FanSpeed"] = _fan_percents(self.status.get("CurrentFanSpeed"))
            # Preserve canvas_info — it comes from CMD_CANVAS, not status pushes
            if prev_canvas and "canvas_info" not in self.status:
                self.status["canvas_info"] = prev_canvas
            if self._cached_filename and isinstance(self.status.get("PrintInfo"), dict):
                pi_decoded = decode_printinfo(self.status["PrintInfo"])
                if not pi_decoded.get("Filename"):
                    self.status["PrintInfo"]["Filename"] = self._cached_filename
            self._update_phase()
            await self._check_print_transition()
            await self._broadcast_state()
            return

        if "Attributes" in msg and isinstance(msg["Attributes"], dict):
            self.attrs = msg["Attributes"]
            mbid = self.attrs.get("MainboardID")
            if mbid and not self.mainboard_id:
                self.mainboard_id = mbid
            self._note_firmware()
            await self._broadcast_state()
            return

        data    = msg.get("Data", {})
        cmd     = data.get("Cmd")
        payload = data.get("Data", {})

        if cmd == CMD_ATTRS:
            if payload and payload != {"Ack": 0}:
                self.attrs = payload
                mbid = payload.get("MainboardID")
                if mbid and not self.mainboard_id:
                    self.mainboard_id = mbid
                self._note_firmware()
        elif cmd == CMD_STATUS:
            if payload and payload != {"Ack": 0}:
                self.status = payload
                self.status["FanSpeed"] = _fan_percents(self.status.get("CurrentFanSpeed"))
                self._update_phase()
                # This is the keepalive poller's CMD_STATUS response, not the
                # printer's unsolicited "Status" push handled above — it still
                # carries fresh PrintInfo, so transitions must be checked here
                # too or a print start/end seen only via polling is missed.
                await self._check_print_transition()
        elif cmd in (CMD_START, CMD_PAUSE, CMD_STOP, CMD_RESUME):
            ack = payload.get("Ack") if isinstance(payload, dict) else None
            if cmd == CMD_START and self._start_ack is not None and not self._start_ack.done():
                self._start_ack.set_result(ack)     # start_print_file reports (and retries) it
            elif ack not in (0, None):
                why = _ACK_MESSAGES.get(ack, f"error code {ack}")
                log.warning(f"[Printer {self.name}] CC1 command {cmd} rejected, Ack={ack}")
                await state.broadcast_to_browsers({
                    "type": "error",
                    "message": f"{self.name}: {_CMD_NAMES.get(cmd, 'Command')} was rejected — {why}.",
                })
        elif cmd == CMD_CAMERA:
            url = payload.get("VideoUrl") or payload.get("Url")
            if url:
                self.camera_url = url if url.startswith("http") else f"http://{url}"
        elif cmd in (CMD_LIGHT, CMD_MOVE_AXIS, CMD_HOME_AXIS):
            ack = payload.get("Ack") if isinstance(payload, dict) else None
            if ack not in (0, None):
                log.info(f"[Printer {self.name}] CC1 command {cmd} rejected, Ack={ack}")
                what = {CMD_MOVE_AXIS: "Move", CMD_HOME_AXIS: "Homing"}.get(cmd, "Setting")
                await state.broadcast_to_browsers({
                    "type": "error", "message": f"{self.name}: {what} was rejected by the printer (code {ack}).",
                })
            await self.send_cmd(CMD_STATUS, {})
        elif cmd == CMD_CANVAS:
            ack = payload.get("Ack", 0)
            if ack != 0:
                log.warning(f"[Printer {self.name}] Canvas cmd error Ack={ack}")
            else:
                # Response may wrap data under a key or be flat
                ci = (payload.get("canvas_info")
                      or payload.get("CanvasInfo")
                      or payload.get("AmsInfo"))
                if ci is None and "canvas_list" in payload:
                    ci = payload  # flat — the payload IS the canvas_info
                if isinstance(ci, dict) and ci.get("canvas_list"):
                    self._apply_canvas(ci)
                    log.debug(f"[Printer {self.name}] Canvas: {len(ci.get('canvas_list', []))} canvas(es), "
                              f"active_tray={ci.get('active_tray_id', -1)}")
                else:
                    log.debug(f"[Printer {self.name}] Canvas cmd 324 raw payload: {json.dumps(payload)[:400]}")
        elif cmd == CMD_LIST_FILES:
            file_list = payload.get("FileList") or []
            if file_list and all(f.get("type") == 0 for f in file_list):
                await self.send_cmd(CMD_LIST_FILES, {"Url": "/local", "IsDir": True})
                return
            if file_list:
                log.debug(f"[CC1 file_list] first item keys: {list(file_list[0].keys())}")
                log.debug(f"[CC1 file_list] first item: {json.dumps(file_list[0])[:400]}")
            files = []
            for f in file_list:
                if not isinstance(f, dict) or not f.get("name"):
                    continue
                raw_name  = f["name"]
                full_path = raw_name if raw_name.startswith("/") else f"/local/{raw_name}"
                filament_mm = f.get("EstFilamentLength") or 0
                bare_name   = full_path.rsplit("/", 1)[-1]
                files.append({
                    "name":        bare_name,
                    "path":        full_path,
                    "size":        f.get("FileSize", 0),
                    "is_dir":      f.get("type") == 0,
                    "print_time":  _parse_print_time(bare_name),
                    "layers":      f.get("TotalLayers"),
                    "filament_mm": filament_mm if filament_mm else None,
                    "filament_g":  None,
                })
            await state.broadcast_to_browsers({
                "type":       "file_list",
                "printer_id": self.id,
                "files":      files,
            })
            return

        await self._broadcast_state()
