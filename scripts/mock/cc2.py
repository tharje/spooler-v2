"""A made-up Elegoo Centauri Carbon 2 (CC2): an MQTT broker and the printer behind it.

Spooler's own CC2 driver connects to it as to a real one: it learns the serial
from the status stream, registers, and then sends method requests that this
printer answers on the same topics a CC2 uses (elegoo/<sn>/...). Methods and
field names follow printers/cc2.py; when the driver learns a new one, so
should this.

Answered: attributes (1001), full state (1002), machine status (1003), camera
URL (1042, none), files (1044), thumbnail (1045), file details (1046), delete
(1047), start (1020), pause (1021), stop (1022), resume (1023), home (1026),
move (1027), temperatures (1028), light (1029), fans (1030), speed (1031),
levelling (1032), Canvas (2005) and extruder filament (1056). A started print
heats, prints and completes in `print_seconds`. Not here: uploads (HTTP on the
printer) and the camera.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import zlib

from scripts.mock.cc1 import DEFAULT_TRAYS, MockFile, MockTray
from scripts.mock.mqtt import Broker

STANDBY, PRINTING, PAUSED, COMPLETE, CANCELLED = "standby", "printing", "paused", "complete", "cancelled"
HEATING_SUB = 1045      # sub_status while the nozzle heats before a print


def _png(rgb: tuple[int, int, int], size: int = 48) -> bytes:
    """A plain square PNG, as the file's thumbnail."""
    raw = b"".join(b"\x00" + bytes(rgb) * size for _ in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class MockCC2:
    def __init__(self, files: list[MockFile], trays: list[MockTray] | None = None,
                 serial: str = "MOCKCC2000001", access_code: str | None = None,
                 print_seconds: float = 180, tick: float = 1.0,
                 push_interval: float = 2.0):
        self.files = files
        self.trays = DEFAULT_TRAYS if trays is None else trays
        self.serial = serial
        self.print_seconds = print_seconds
        self.tick = tick
        self.push_interval = push_interval
        self.broker = Broker(password=access_code, on_publish=self._on_publish)
        self.clients: set[str] = set()       # registered client ids
        self._job: asyncio.Task | None = None
        self._run_flag = asyncio.Event()
        self._pushing: asyncio.Task | None = None
        self.state: dict = {
            "machine_status": {"status": 1, "sub_status": 0, "progress": 0},
            "print_status": {"state": STANDBY, "filename": "", "print_duration": 0,
                             "remaining_time_sec": 0, "current_layer": 0, "total_layer": 0, "uuid": ""},
            "extruder": {"temperature": 25, "target": 0},
            "heater_bed": {"temperature": 24, "target": 0},
            "ztemperature_sensor": {"temperature": 23},
            "led": {"status": 0},
            "fans": {"fan": {"speed": 0}, "aux_fan": {"speed": 0}, "box_fan": {"speed": 0}},
            "gcode_move": {"speed_mode": 1},
            "external_device": {"camera": False},
        }

    # ── Server ──────────────────────────────────────────────────────────────

    async def serve(self, host: str = "127.0.0.1", port: int = 1883) -> asyncio.Server:
        server = await self.broker.serve(host, port)
        self._pushing = asyncio.create_task(self._push_forever())
        return server

    def stop(self) -> None:
        for task in (self._pushing, self._job):
            if task:
                task.cancel()

    async def _push_forever(self) -> None:
        """A CC2 talks every few seconds; Spooler learns the serial from this."""
        while True:
            await self._push()
            await asyncio.sleep(max(self.tick, self.push_interval))

    async def _push(self) -> None:
        await self._send(f"elegoo/{self.serial}/api_status", {"method": 6000, "result": self.state})

    async def _send(self, topic: str, payload: dict) -> None:
        await self.broker.publish(topic, json.dumps(payload).encode())

    async def _on_publish(self, topic: str, payload: bytes) -> None:
        parts = topic.split("/")
        if len(parts) < 3 or parts[0] != "elegoo" or parts[1] != self.serial:
            return
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        if parts[2] == "api_register":
            cid = str(msg.get("client_id", ""))
            self.clients.add(cid)
            await self._send(f"elegoo/{self.serial}/{cid}/register_response",
                             {"client_id": cid, "request_id": msg.get("request_id"), "error": "ok"})
            await self._push()      # don't make a fresh client wait for the 2 s status tick
        elif len(parts) == 4 and parts[3] == "api_request" and parts[2] in self.clients:
            method = msg.get("method")
            result = self._answer(method, msg.get("params") or {})
            await self._send(f"elegoo/{self.serial}/{parts[2]}/api_response",
                             {"id": msg.get("id"), "method": method, "result": result})
            if method in (1020, 1021, 1022, 1023, 1028, 1029, 1030, 1031):
                await self._push()

    # ── Methods ─────────────────────────────────────────────────────────────

    def _answer(self, method, params: dict) -> dict:
        if method == 1001:
            return {"machine_model": "Centauri Carbon 2", "sn": self.serial, "hostname": "mock-cc2",
                    "software_version": {"ota_version": "02.01.01.13"}, "error_code": 0}
        if method == 1002:
            return {**self.state, "error_code": 0}
        if method == 1003:
            return {"machine_status": self.state["machine_status"], "error_code": 0}
        if method == 2005:
            return {"canvas_info": self.canvas_info(), "error_code": 0}
        if method == 1044:
            return {"file_list": [self._file_entry(f) for f in self.files], "error_code": 0}
        if method in (1045, 1046):
            f = self._file(params.get("filename") or params.get("file_name"))
            if f is None:
                return {"error_code": 1004}
            if method == 1045:
                return {"thumbnail": base64.b64encode(_png((47, 111, 228))).decode(), "error_code": 0}
            return {**self._file_entry(f), "error_code": 0}
        if method == 1047:
            gone = set(params.get("file_path") or []) | {params.get("filename")}
            self.files = [f for f in self.files if f.name not in gone]
            return {"error_code": 0}
        if method == 1020:
            return {"error_code": self._start(params.get("filename"))}
        if method in (1021, 1022, 1023):
            return {"error_code": self._control(method)}
        if method == 1028:
            for key, part in (("extruder", "extruder"), ("heater_bed", "heater_bed")):
                if isinstance(params.get(key), (int, float)):
                    self.state[part]["target"] = params[key]
        elif method == 1029:
            self.state["led"]["status"] = 1 if params.get("power") else 0
        elif method == 1030:
            for key in ("fan", "aux_fan", "box_fan"):
                if isinstance(params.get(key), (int, float)):
                    self.state["fans"][key]["speed"] = params[key]
        elif method == 1031 and isinstance(params.get("mode"), int):
            self.state["gcode_move"]["speed_mode"] = params["mode"]
        return {"error_code": 0}

    def _file(self, name) -> MockFile | None:
        return next((f for f in self.files if f.name == name), None)

    def _file_entry(self, f: MockFile) -> dict:
        used = [t for t in self.trays if t.material][:2]
        return {"filename": f.name, "size": f.size, "type": "file", "print_time": f.seconds,
                "layer": f.layers, "total_filament_used": round(f.filament_mm * 0.00298, 1),
                "color_map": [{"t": i, "color": t.color, "name": t.material} for i, t in enumerate(used)],
                "total_print_times": 0}

    def _start(self, filename) -> int:
        if self.state["print_status"]["state"] in (PRINTING, PAUSED):
            return 1
        f = self._file(filename)
        if f is None:
            return 1004
        self._run_flag.set()
        self._job = asyncio.create_task(self._run(f))
        return 0

    def _control(self, method: int) -> int:
        ps = self.state["print_status"]
        if self._job is None or self._job.done():
            return 1
        if method == 1021 and ps["state"] == PRINTING:
            self._run_flag.clear()
            ps["state"] = PAUSED
        elif method == 1023 and ps["state"] == PAUSED:
            ps["state"] = PRINTING
            self._run_flag.set()
        elif method == 1022:
            self._job.cancel()
            self._end(CANCELLED)
        else:
            return 1
        return 0

    # ── A print ─────────────────────────────────────────────────────────────

    async def _run(self, f: MockFile) -> None:
        ms, ps = self.state["machine_status"], self.state["print_status"]
        ms.update(status=2, sub_status=HEATING_SUB, progress=0)
        ps.update(state=PRINTING, filename=f.name, print_duration=0, remaining_time_sec=f.seconds,
                  current_layer=0, total_layer=f.layers, uuid=f"mock-{id(f):x}")
        self.state["extruder"]["target"], self.state["heater_bed"]["target"] = 220, 60
        await self._advance(max(self.tick, self.print_seconds * 0.1), self._heat)
        ms["sub_status"] = 0
        self.state["fans"]["fan"]["speed"] = 255
        await self._advance(self.print_seconds, lambda d: self._progress(f, d))
        self._end(COMPLETE)

    async def _advance(self, seconds: float, step) -> None:
        done = 0.0
        while done < 1:
            await self._run_flag.wait()
            await asyncio.sleep(self.tick)
            if not self._run_flag.is_set():
                continue
            done = min(1.0, done + self.tick / seconds)
            step(done)
            await self._push()

    def _heat(self, done: float) -> None:
        self.state["extruder"]["temperature"] = round(25 + (220 - 25) * done)
        self.state["heater_bed"]["temperature"] = round(24 + (60 - 24) * done)

    def _progress(self, f: MockFile, done: float) -> None:
        elapsed = max(1, round(f.seconds * done))
        self.state["print_status"].update(print_duration=elapsed, remaining_time_sec=f.seconds - elapsed,
                                          current_layer=round(f.layers * done))
        self.state["machine_status"]["progress"] = round(done * 100)

    def _end(self, final: str) -> None:
        ms, ps = self.state["machine_status"], self.state["print_status"]
        ps["state"] = final
        if final == COMPLETE:
            ps.update(remaining_time_sec=0, current_layer=ps["total_layer"])
        ms.update(status=1, sub_status=0)
        self.state["extruder"]["target"] = self.state["heater_bed"]["target"] = 0
        self.state["fans"]["fan"]["speed"] = 0
        asyncio.ensure_future(self._push())

    def canvas_info(self) -> dict:
        busy = self.state["print_status"]["state"] in (PRINTING, PAUSED)
        return {"active_tray_id": 0 if busy else -1, "canvas_list": [{
            "canvas_id": 0, "connected": 1,
            "tray_list": [{"tray_id": i, "status": (2 if busy and i == 0 else 1) if t.material else 0,
                           "filament_type": t.material, "filament_name": t.name, "brand": t.brand,
                           "filament_color": t.color if t.material else "",
                           "min_nozzle_temp": 190 if t.material else 0,
                           "max_nozzle_temp": 240 if t.material else 0}
                          for i, t in enumerate(self.trays)],
        }]}
