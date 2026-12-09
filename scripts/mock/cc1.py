"""A made-up Elegoo Centauri Carbon (CC1) that speaks SDCP over a WebSocket.

For trying Spooler's buttons without a printer: Spooler's own CC1 driver
connects to it as to a real one. It answers what that driver sends (status,
attributes, Canvas, file list, start, pause, resume, stop, delete, light,
temperatures, fans, move and home) and runs a started print to the end in
`print_seconds`, while the printer's clock shows the file's own time.

Not here: uploads (the real CC1 takes them over HTTP on port 80) and the
camera. Message shapes follow printers/cc1.py and printers/protocol.py; when
the driver learns a new field, the mock should learn it too.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass

from websockets.asyncio.server import Server, ServerConnection, serve

CMD_STATUS, CMD_ATTRS = 0, 1
CMD_START, CMD_PAUSE, CMD_STOP, CMD_RESUME = 128, 129, 130, 131
CMD_LIST_FILES, CMD_DELETE_FILES = 258, 259
CMD_CANVAS, CMD_CAMERA = 324, 386
CMD_MOVE_AXIS, CMD_HOME_AXIS, CMD_SET_STATUS = 401, 402, 403

# PrintInfo.Status as the firmware reports it (see printers/base.py).
IDLE, PRINTING, PAUSING, PAUSED, STOPPING, CANCELLED, COMPLETE, HEATING = 0, 13, 5, 6, 7, 8, 9, 16

_TIME_RE = re.compile(r"_(?:(\d+)h)?(\d+)m(?:(\d+)s)?\.[^.]+$")


@dataclass
class MockFile:
    name: str
    size: int
    layers: int
    filament_mm: float

    @property
    def seconds(self) -> int:
        """The slicer's time, from the name as Elegoo writes it; else an hour."""
        m = _TIME_RE.search(self.name)
        if not m:
            return 3600
        return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3) or 0)


@dataclass
class MockTray:
    material: str
    name: str = ""
    brand: str = ""
    color: str = "#000000"


DEFAULT_TRAYS = [
    MockTray("PLA", "PLA Basic", "Elegoo", "#2F6FE4"),
    MockTray("PETG", "PETG", "Elegoo", "#F26A21"),
    MockTray("PLA", "PLA Matte", "Sunlu", "#FFFFFF"),
    MockTray(""),
]


class MockCC1:
    def __init__(self, files: list[MockFile], trays: list[MockTray] | None = None,
                 mainboard_id: str = "mock-cc1", print_seconds: float = 180, tick: float = 1.0):
        self.files = files
        self.trays = DEFAULT_TRAYS if trays is None else trays
        self.mainboard_id = mainboard_id
        self.print_seconds = print_seconds      # how long a print takes here, in real seconds
        self.tick = tick                        # how often a running print moves and reports
        self.clients: set[ServerConnection] = set()
        self._job: asyncio.Task | None = None
        self._paused = asyncio.Event()
        self._file: MockFile | None = None
        self.status: dict = {
            "CurrentStatus": [0],
            "TempOfNozzle": 24, "TempTargetNozzle": 0,
            "TempOfHotbed": 23, "TempTargetHotbed": 0,
            "TempOfBox": 22, "TempTargetBox": 0,
            "CurrentFanSpeed": {"ModelFan": 0, "AuxiliaryFan": 0, "BoxFan": 0},
            "LightStatus": {"SecondLight": False, "RgbLight": [0, 0, 0]},
            "AmsConnectStatus": 1,
            "PrintInfo": self._print_info(IDLE),
        }

    # ── Server ──────────────────────────────────────────────────────────────

    async def serve(self, host: str = "127.0.0.1", port: int = 3030) -> Server:
        return await serve(self._client, host, port)

    async def _client(self, ws: ServerConnection) -> None:
        self.clients.add(ws)
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                await self._handle(ws, msg)
        except Exception:
            pass
        finally:
            self.clients.discard(ws)

    async def _send(self, ws: ServerConnection, msg: dict) -> None:
        try:
            await ws.send(json.dumps(msg))
        except Exception:
            self.clients.discard(ws)

    async def _push_status(self) -> None:
        msg = {"Status": self.status, "MainboardID": self.mainboard_id,
               "TimeStamp": int(time.time()), "Topic": f"sdcp/status/{self.mainboard_id}"}
        for ws in list(self.clients):
            await self._send(ws, msg)

    async def _reply(self, ws: ServerConnection, request: dict, data: dict) -> None:
        req = request.get("Data") or {}
        await self._send(ws, {
            "Id": request.get("Id", ""),
            "Data": {"Cmd": req.get("Cmd"), "Data": data, "RequestID": req.get("RequestID", ""),
                     "MainboardID": self.mainboard_id, "TimeStamp": int(time.time())},
            "Topic": f"sdcp/response/{self.mainboard_id}",
        })

    # ── Commands ────────────────────────────────────────────────────────────

    async def _handle(self, ws: ServerConnection, msg: dict) -> None:
        req = msg.get("Data") or {}
        cmd, data = req.get("Cmd"), req.get("Data") or {}
        if cmd == CMD_ATTRS:
            await self._reply(ws, msg, {"Ack": 0})
            await self._send(ws, {"Attributes": self.attributes(), "MainboardID": self.mainboard_id,
                                  "Topic": f"sdcp/attributes/{self.mainboard_id}"})
        elif cmd == CMD_STATUS:
            await self._reply(ws, msg, {"Ack": 0})
            await self._push_status()
        elif cmd == CMD_CANVAS:
            await self._reply(ws, msg, {"Ack": 0, "canvas_info": self.canvas_info()})
        elif cmd == CMD_LIST_FILES:
            await self._reply(ws, msg, {"Ack": 0, "FileList": [
                {"name": f"/local/{f.name}", "type": 1, "FileSize": f.size,
                 "TotalLayers": f.layers, "EstFilamentLength": f.filament_mm} for f in self.files]})
        elif cmd == CMD_DELETE_FILES:
            gone = {str(n).rsplit("/", 1)[-1] for n in data.get("FileList") or []}
            self.files = [f for f in self.files if f.name not in gone]
            await self._reply(ws, msg, {"Ack": 0})
        elif cmd == CMD_START:
            await self._reply(ws, msg, {"Ack": self._start(str(data.get("Filename") or ""))})
        elif cmd in (CMD_PAUSE, CMD_RESUME, CMD_STOP):
            await self._reply(ws, msg, {"Ack": self._control(cmd)})
        elif cmd == CMD_SET_STATUS:
            self._set(data)
            await self._reply(ws, msg, {"Ack": 0})
            await self._push_status()
        elif cmd in (CMD_MOVE_AXIS, CMD_HOME_AXIS):
            busy = self.status["PrintInfo"]["Status"] in (PRINTING, HEATING, PAUSING)
            await self._reply(ws, msg, {"Ack": 1 if busy else 0})
        elif cmd == CMD_CAMERA:
            await self._reply(ws, msg, {"Ack": 0})      # no camera: Spooler shows its placeholder
        else:
            await self._reply(ws, msg, {"Ack": 1})

    def _set(self, data: dict) -> None:
        if isinstance(data.get("LightStatus"), dict):
            self.status["LightStatus"] = {**self.status["LightStatus"], **data["LightStatus"]}
        for key in ("TempTargetNozzle", "TempTargetHotbed"):
            if isinstance(data.get(key), (int, float)):
                self.status[key] = data[key]
        fans = data.get("TargetFanSpeed")
        if isinstance(fans, dict):
            self.status["CurrentFanSpeed"] = {**self.status["CurrentFanSpeed"], **fans}

    def _start(self, filename: str) -> int:
        if self.status["PrintInfo"]["Status"] in (PRINTING, HEATING, PAUSING, PAUSED, STOPPING):
            return 1
        f = next((f for f in self.files if f.name == filename.rsplit("/", 1)[-1]), None)
        if f is None:
            return 2
        self._file = f
        self._paused.set()
        self._job = asyncio.create_task(self._run(f))
        return 0

    def _control(self, cmd: int) -> int:
        s = self.status["PrintInfo"]["Status"]
        if self._job is None or self._job.done():
            return 1
        if cmd == CMD_PAUSE and s == PRINTING:
            self._paused.clear()
            self.status["PrintInfo"]["Status"] = PAUSING
        elif cmd == CMD_RESUME and s == PAUSED:
            self.status["PrintInfo"]["Status"] = PRINTING
            self._paused.set()
        elif cmd == CMD_STOP and s in (PRINTING, PAUSED, PAUSING, HEATING):
            self._job.cancel()
            self.status["PrintInfo"]["Status"] = STOPPING
            asyncio.get_running_loop().call_later(self.tick, self._end, CANCELLED)
        else:
            return 1
        return 0

    # ── A print ─────────────────────────────────────────────────────────────

    def _print_info(self, status: int, f: MockFile | None = None, done: float = 0.0) -> dict:
        total = f.seconds if f else 0
        return {
            "Status": status, "Filename": f.name if f else "", "TaskId": uuid.uuid4().hex if f else "",
            "CurrentLayer": round(f.layers * done) if f else 0, "TotalLayer": f.layers if f else 0,
            "CurrentTicks": round(total * done), "TotalTicks": total,
            "TotalExtrusion": round(f.filament_mm * done, 1) if f else 0,
            "PrintSpeedPct": 100, "ErrorNumber": 0,
        }

    async def _run(self, f: MockFile) -> None:
        self.status.update(CurrentStatus=[1], TempTargetNozzle=220, TempTargetHotbed=60)
        self.status["PrintInfo"] = self._print_info(HEATING, f)
        heat = max(self.tick, self.print_seconds * 0.1)
        await self._advance(heat, lambda d: self._heat(d))
        self.status["PrintInfo"]["Status"] = PRINTING
        self.status["CurrentFanSpeed"]["ModelFan"] = 100
        await self._advance(self.print_seconds, lambda d: self._progress(f, d))
        self._end(COMPLETE)

    async def _advance(self, seconds: float, step) -> None:
        """Move from 0 to 1 over `seconds` of unpaused time, reporting each tick."""
        done = 0.0
        while done < 1:
            await self._paused.wait()
            await asyncio.sleep(self.tick)
            if not self._paused.is_set():
                if self.status["PrintInfo"]["Status"] == PAUSING:
                    self.status["PrintInfo"]["Status"] = PAUSED
                    await self._push_status()
                continue
            done = min(1.0, done + self.tick / seconds)
            step(done)
            await self._push_status()

    def _heat(self, done: float) -> None:
        self.status["TempOfNozzle"] = round(24 + (220 - 24) * done)
        self.status["TempOfHotbed"] = round(23 + (60 - 23) * done)

    def _progress(self, f: MockFile, done: float) -> None:
        pi = self.status["PrintInfo"]
        pi.update({k: v for k, v in self._print_info(PRINTING, f, done).items()
                   if k not in ("Status", "TaskId")})

    def _end(self, status: int) -> None:
        self.status["PrintInfo"]["Status"] = status
        if status == COMPLETE:
            pi = self.status["PrintInfo"]
            pi.update(CurrentLayer=pi["TotalLayer"], CurrentTicks=pi["TotalTicks"])
        self.status.update(CurrentStatus=[0], TempTargetNozzle=0, TempTargetHotbed=0)
        self.status["CurrentFanSpeed"]["ModelFan"] = 0
        asyncio.ensure_future(self._push_status())

    # ── What the printer says about itself ──────────────────────────────────

    def attributes(self) -> dict:
        return {"Name": "Mock CC1", "MachineName": "Centauri Carbon", "BrandName": "Elegoo",
                "MainboardID": self.mainboard_id, "FirmwareVersion": "V1.4.49",
                "ProtocolVersion": "V3.0.0"}

    def canvas_info(self) -> dict:
        busy = self.status["PrintInfo"]["Status"] in (PRINTING, HEATING, PAUSING, PAUSED)
        return {"active_tray_id": 0 if busy else -1, "canvas_list": [{
            "canvas_id": 0, "connected": 1,
            "tray_list": [{"tray_id": i, "status": (2 if busy and i == 0 else 1) if t.material else 0,
                           "filament_type": t.material, "filament_name": t.name, "brand": t.brand,
                           "filament_color": t.color if t.material else "",
                           "min_nozzle_temp": 190 if t.material else 0,
                           "max_nozzle_temp": 240 if t.material else 0}
                          for i, t in enumerate(self.trays)],
        }]}
