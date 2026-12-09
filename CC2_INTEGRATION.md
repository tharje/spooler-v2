# Elegoo Centauri Carbon 2 (CC2) — Integration Notes

Reference notes for adding CC2 support to Spooler. CC2 uses a different
transport than CC1: instead of SDCP over WebSocket, the printer **runs its own
MQTT broker** that clients connect to directly over the LAN.

> **Status legend**
> - ✅ verified against community implementations (LegalMarc/centauri-sentinel, danielcherubini/elegoo-homeassistant)
> - ⚠️ likely correct but should be confirmed against your own printer + firmware before relying on it
>
> Always test against real hardware. Firmware updates can change topics, ports, and payload shapes.

---

## 1. Architecture: CC1 vs CC2

| | CC1 | CC2 |
|---|---|---|
| Transport | SDCP v3.0 over WebSocket | MQTT (printer hosts its own broker) ✅ |
| Camera | MJPEG | MJPEG ✅ |
| Web UI on printer | Yes | No (Orca/CC1-style connection fails) ✅ |
| Discovery | UDP broadcast | UDP broadcast ⚠️ (near-identical) |

The key mental model: on CC2 the **printer is the broker**. Your client connects
*to* the printer, subscribes to its status topic, and publishes commands back.

---

## 2. Connection

```
Host:     <printer LAN IP>
Port:     1883                          ✅
Username: elegoo                        ✅
Password: <access code>                 ✅  (Settings → Network on the printer; the 5-digit code)
```

`aiomqtt` is a good fit for Spooler's async FastAPI stack:

```python
import aiomqtt

async with aiomqtt.Client(
    hostname=printer_ip,
    port=1883,
    username="elegoo",
    password=access_code,
) as client:
    await client.subscribe("elegoo/+/api_status")
    async for message in client.messages:
        handle(message)
```

---

## 3. Topics

| Direction | Topic | Notes |
|---|---|---|
| Subscribe (status) | `elegoo/<serial>/api_status` | ✅ Use wildcard `elegoo/+/api_status` if you don't know the serial yet |
| Publish (command) | `elegoo/<serial>/<client_id>/api_request` | ✅ `client_id` is a UUID you generate |

**Serial discovery trick:** subscribe with the `+` wildcard, then read the serial
out of the topic string on the first status message:

```python
parts = str(message.topic).split("/")   # ["elegoo", "<serial>", "api_status"]
serial = parts[1]
```

**Important ordering rule:** ⚠️ Do not publish commands before you've received at
least one status message. The printer only listens on its own serial-based topic,
so a command sent to a guessed topic is a silent no-op — no error, no effect. This
is a likely cause of "MQTT connects but nothing happens".

---

## 4. Status payload (method 6000)

The printer pushes a status message roughly once per second. Relevant fields:

```
result.print_status.state              → printing / paused / idle      ✅
result.print_status.print_duration     → seconds elapsed                ✅
result.print_status.remaining_time_sec → seconds remaining              ⚠️
result.print_status.current_layer      → current layer                  ⚠️
result.print_status.filename           → file currently printing        ✅
result.machine_status.progress         → percent complete               ⚠️
result.extruder.temperature / .target  → nozzle temp / target           ✅
result.heater_bed.temperature / .target→ bed temp / target              ✅
result.external_device.camera          → camera present flag            ⚠️
result.file_list[].layer               → total layers (look up by filename) ⚠️
```

**No `pausing` state (observed live 2026-11-27, soak pause/resume print):** the
firmware jumps straight `printing` → `paused` — a UI-initiated pause produced
zero `pausing` status frames. Spooler's display table keeps numeric 5 →
"pausing" defensively (SDCP heritage), but CC2 state strings never produce it;
a watcher that expects a pausing transition will see none, and that is correct
behavior, not a dropped update.

**Partial-update quirk:** ✅ status messages are sometimes *partial* — a frame may
contain only `gcode_move` and `print_status`, not the full object. Do **not**
replace your accumulated state with each message; **deep-merge** into it instead,
or live values will flicker to null. Guard the merge against unbounded key growth.

```python
def deep_merge(base: dict, incoming: dict, max_keys: int = 500) -> dict:
    for k, v in incoming.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v, max_keys)
        else:
            base[k] = v
    return base
```

---

## 4b. Full status frame (method 1002) & Canvas (method 2005) — verified from a live mid-print capture (2026-11-24)

The periodic `api_status` (method 6000) pushes are partial (see the quirk above).
The **complete** frame arrives as method 1002 on `api_response`, and Canvas as
method 2005 responses (polled roughly every 30 s). Verified fields from a print
in progress:

```
result.print_status.state            → 'printing' observed mid-print        ✅
result.print_status.print_duration   → seconds elapsed                      ✅
result.print_status.total_duration   → elapsed since job start including warmup
                                       (grows with wall time) — NOT the file's
                                       total (that is method 1046's `print_time`);
                                       unused by Spooler, which computes
                                       duration+remaining ✅
result.print_status.remaining_time_sec / current_layer / total_layer / filename / uuid ✅
result.print_status.bed_mesh_detect / enable / filament_detect → booleans, unused so far ✅
result.machine_status.status / sub_status / progress / exception_status → as in §4 ✅
result.machine_status.sub_status_reason_code → observed 0 mid-print, unused ✅
result.extruder.temperature / .target ✅
result.extruder.filament_detect_enable / .filament_detected → the physical runout sensor state; unused so far — a runout-transition capture is needed before relying on it ⚠️
result.heater_bed.temperature / .target ✅
result.ztemperature_sensor.temperature / .measured_max_temperature / .measured_min_temperature ✅
result.gcode_move.extruder / .speed / .speed_mode / .x / .y / .z → live position (phase-2 control material) ✅
result.fans.{aux_fan, box_fan, controller_fan, fan, heater_fan}.speed → 0–255 raw (Spooler renders %) ✅
result.led.status ✅
result.tool_head.homed_axes → 'xyz' ✅
result.external_device.camera / .type / .u_disk ✅
result.software_version.ota_version (user-facing FW; mcu/soc versions exist) / machine_model / sn / hostname / protocol_version ✅
```

**Canvas (method 2005 `result.canvas_info`)** — every per-tray field the printer
reports (exactly nine; **no remaining-material field exists per tray** — filament
stock comes from Spoolman, not the printer):

```
active_canvas_id / active_tray_id / auto_refill → active_tray_id -1 = no active tray (transient between prints and at start)
canvas_list[].canvas_id / .connected
canvas_list[].tray_list[]:
    tray_id           ✅
    status            → 0 = empty, 1 = loaded/idle, 2 = active — dynamic state, not
                        static config: the previously active tray moves 2→1 when the
                        active tray changes ✅
    brand             ✅
    filament_code     ✅ (e.g. '0x0001')
    filament_color    → '#RRGGBB' ✅
    filament_name     ✅
    filament_type     ✅
    min_nozzle_temp / max_nozzle_temp ✅
```

**When a slot's record changes** (firmware 02.01.01.07 and 02.01.01.13, a CC2 with
one Canvas): the record (type, name, brand, color, temps) changes only when a person
scans an RFID tag (the printer asks which slot it goes in) or sets the slot on the
screen. Unloading and loading change only `status`. Pulling the spool out of the
slot reports `status` 0 at once and keeps the record; putting a spool back reports 1
and doesn't ask for a scan, so the record can still describe the old spool. Every
Canvas change (a scan, a slot set by hand, an unload, a load, a pulled spool, a new
active tray) makes the printer push method 6000 with `result.canvas_info` and the
**whole** `canvas_list` within the same second; idle 6000 pushes carry no Canvas data.
A genuine Elegoo tag reports Elegoo's own color (Grey PLA `#747C7E`, RAPID Brown
`#9B6A4D`, White PLA `#FFFFFF`), not a preset; a slot set by hand uses one of the
screen's preset colors, which is why Canvas auto-link matches a close color,
not only the exact one. An exact match still wins over close ones, on purpose: a
tag reports its filament's own color, and a screen set is taken to mean the spool
stored at that exact preset color, if there is one. A slot set by hand can report a subtype and name like a tag
(a yellow PLA+ preset: `0x0001`, "PLA+"), so the record doesn't tell a scan from a
screen set. The tag's UID is not reported. Canvas auto-link
(`canvas_autolink.py`, capability `canvas_records`) is built on this;
`tests/test_canvas_autolink.py` feeds it the 6000 pushes captured for a scan, a
slot set on the screen, a load, an unload and a spool swap
(`tests/fixtures/cc2_canvas_6000.json`).

**Spool selection is gcode-authoritative:** at print start the printer may first
select a tray, then the file's embedded spool assignment overrides it (observed:
`-1 → 1 → 2`, where method 1046's `color_map: [{color, name, t: 2}]` names `t: 2`).
`active_tray_id` is authoritative for what the printer actually feeds, and
`color_map.t` agrees with it. Spooler's Spoolman auto-assign already follows
`active_tray_id` transitions, so this behaves correctly without extra logic.
Provenance of the observation: the file came from OrcaSlicer and the print was
started through Spooler's UI — whether a Spooler-sent `slot_map` can also be
overridden this way is **not verified** ⚠️; if it can, the start dialog's slot
choice would not always hold.

Settling the `slot_map` question needs four captures, all with
`SPOOLER_DEBUG_RAW=1` so the record contains the **outgoing start command**
(proof of what Spooler actually sent) alongside the incoming canvas / method
1002 / method 1046 frames. Settled = where `active_tray_id` ends once
printing, cross-checked against 1046's `color_map`:

1. **Conflict case (the one that matters):** file with an embedded assignment
   naming tray Y, started from Spooler's dialog with an explicit `slot_map`
   selecting tray X ≠ Y. Ends on X → `slot_map` is authoritative and this
   note softens to "gcode only overrides the printer's own default". Ends on
   Y → gcode wins and the start dialog's slot choice is not guaranteed —
   that is its own issue (warn in the dialog, strip the embedded assignment
   before start if a command exists, or reconcile Spoolman's assignment with
   what actually feeds).
2. **No-assignment control:** the same dialog flow with a file carrying no
   embedded assignment → `slot_map` must hold; establishes that `slot_map`
   works when nothing overrides it. First establish what "no assignment"
   looks like in 1046's `color_map` (absent? `t: 0`?) — from an existing
   capture, not an assumption.
3. **No-slot_map control:** the already-captured case (no explicit slot
   choice, embedded assignment present) → the gcode assignment is followed.
4. **Optional:** a two-tool file with a two-entry `slot_map`, for per-tool
   behavior once case 1 has a verdict.

---

## 5. Commands

Publish to `elegoo/<serial>/<client_id>/api_request`:

```python
{"id": <random_int>, "method": 1001}   # pause   ✅
{"id": <random_int>, "method": 1002}   # resume  ✅
{"id": <random_int>, "method": 1003}   # stop    ✅
```

- ⚠️ **Light toggle:** not verified for CC2 in the community code reviewed. Find it
  by sniffing real traffic (see §8) rather than guessing method codes.
- **Debounce:** advance your debounce timestamp only on a *successful* publish, so a
  double-click doesn't fire two commands.

---

## 6. Camera

```
http://<printer IP>:8080/mjpeg          ✅  (no auth)
```

Simpler than CC1 — there's no separate authenticated port. The same MJPEG
single-frame grabber works for both printers, which means failure-detection /
snapshot features are printer-agnostic at the image layer.

---

## 7. Discovery & system info

```
UDP discovery:  port 3000, payload {"id": 0, "method": 7000}        ⚠️
System info:    GET http://<ip>/system/info?X-Token=<access code>   ⚠️
```

CC2 discovery is close enough to CC1 that the existing UDP discovery code likely
needs only a variant, not a rewrite.

---

## 8. Finding undocumented commands (e.g. light)

For anything not verified above, observe real traffic instead of guessing:

1. Subscribe to **everything** from the printer: `elegoo/#`, log every message.
2. Trigger the action from the official Elegoo app / printer screen.
3. Watch which `method` code appears — that's your answer.
4. Send the same command yourself and confirm the printer reacts.

⚠️ Don't brute-force method codes in a loop, especially mid-print. Find them by
observation.

---

## 9. Suggested Spooler integration shape

CC2 slots into the existing adapter pattern alongside the CC1/SDCP adapter:

```
CC2MqttAdapter
├── connect()        → aiomqtt client, username=elegoo, password=access_code
├── subscribe()      → elegoo/+/api_status
├── on_message()     → deep-merge into accumulated state; capture serial from topic
├── pause/resume/stop→ publish method 1001/1002/1003 to api_request topic
├── camera_url()     → http://<ip>:8080/mjpeg
└── discover()       → UDP :3000, method 7000
```

Keep the normalized status model identical between CC1 and CC2 so the GUI,
filament tracking, and history logging don't care which printer type they're
talking to.

---

## Credits — ⚠️ ACTION REQUIRED BEFORE RELEASE

**Before publishing Spooler, credit the GitHub authors whose work made CC2 support
possible.** None of the CC2 protocol details here were reverse-engineered from
scratch — they come from reading these open-source projects. Crediting them is both
correct open-source etiquette and the right thing to do.

Add a "Credits" / "Acknowledgements" section to the main Spooler README linking to:

- **[LegalMarc/centauri-sentinel](https://github.com/LegalMarc/centauri-sentinel)** —
  primary CC2 reference. MQTT client (`username=elegoo` + access-code password),
  topic structure, partial-status deep-merge, MJPEG single-frame grabber, and the
  `verified-assumptions.md` documentation approach.
- **[danielcherubini/elegoo-homeassistant](https://github.com/danielcherubini/elegoo-homeassistant)** —
  `cc2_mqtt` transport type and the access-code configuration field.
- **[WalkerFrederick/sdcp-centauri-carbon](https://github.com/WalkerFrederick/sdcp-centauri-carbon)**
  and **[OpenCentauri/cc-fw-tools](https://github.com/OpenCentauri)** — SDCP and MQTT
  protocol documentation.

Suggested wording for the Spooler README:

> ### Acknowledgements
> CC2 (Elegoo Centauri Carbon 2) support would not have been possible without the
> reverse-engineering work of the following projects. Huge thanks to their authors:
> - [centauri-sentinel](https://github.com/LegalMarc/centauri-sentinel) by LegalMarc
> - [elegoo-homeassistant](https://github.com/danielcherubini/elegoo-homeassistant) by danielcherubini

Also check each project's LICENSE — if you reuse any code directly (not just the
protocol knowledge), you may need to retain their license notice.

---

Verify all ⚠️ items against your own printer and firmware version, and keep a
`verified-assumptions.md` log noting what you confirmed, when, and on which firmware.
