"""
Base printer connection: shared state, status tracking, history, and broadcast.

Subclasses (CC1Connection, CC2Connection, …) must implement:
  - connect()   — establish the transport and run the receive loop
  - send_cmd()  — send a CMD_* command to the printer
"""

import asyncio
import errno
import logging
import socket
import sqlite3
import threading
import time

import config
import eta
import forensics
import gcode
import state
from capabilities import CONTROL_CAPABILITIES
from features import is_enabled
from persistence import (
    FILAMENT_DENSITY, append_history, attach_deductions, filament_mm_to_grams,
    get_history_entry, save_snapshot, update_history_entry,
)
from printers.protocol import decode_printinfo
import notify as notifylib
from notify.push import load_notif_settings
from snapshot import grab_jpeg
import firmware
import ledger
import service
import dataset
import spaghetti
from printaccount import (
    PrintAccounting, PrintFinishingError, begin_finish, begin_finish_from_store,
    clear_active, load_active, save_active_data,
)
from spoolman import get_spool_density, last_spool_info

log = logging.getLogger(__name__)

# Raw SDCP-style status codes. Shared by the pure transition classifier below
# and (for PRINTING) by _check_notifications's "was it actively printing"
# checks elsewhere in this file.
#
# 9 (complete) must stay out of ACTIVE: it's a terminal state, and keeping it
# active would make a direct 9 -> printing transition (reprinting without an
# intervening idle poll) look like "already active", so the per-print
# extrusion snapshot reset in _check_print_transition would never fire.
# 11 printer check, 17 resonance test and 22 its completion are steps between
# 10 (file check) and 18 (print start) on CC1 and belong to the print start-up.
ACTIVE_STATUSES   = {1, 2, 3, 4, 7, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22}
PRINTING_STATUSES = {2, 3, 4, 13}
PAUSED_STATUSES   = {5, 6}   # pausing, paused
_END_STATUSES     = {9, 8, 14, 0}

# How long to wait after a print is reported done before taking its history
# picture, so the toolhead's own end-of-print park/home move is out of the
# shot. A guess, not measured against real hardware -- raise it if the
# picture still shows the toolhead blocking the model.
PRINT_PICTURE_DELAY_S = 6.0
LIGHT_SETTLE_S = 2.0          # after switching the light on for a picture, before taking it
# Printer-lifecycle log rate limit: a printer that is deliberately powered
# down for hours must not log its attempt lines every 5 s. Identical messages
# re-log at most once per heartbeat (see PrinterConnection._plog).
_PLOG_HEARTBEAT_S = 600.0
# The hot-nozzle warning stays silent this long after a print ends: the
# nozzle is SUPPOSED to be hot right then, and the cooled event tells the
# rest of the story. Still hot after the grace: warn as usual.
HOT_IDLE_AFTER_PRINT_END_S = 15 * 60
# A hot nozzle must have been idle this long before the warning: a CC1 starting
# a print reports "no print" for a moment between auto-leveling and homing.
HOT_IDLE_SETTLE_S = 60


def classify_print_transition(prev_status, cur_status) -> str | None:
    """Pure state-machine step: given the previous and current raw status
    code, return which transition (if any) just happened.

    Returns "start" when printing begins, "end" when a print finishes
    (completed or cancelled/errored), otherwise None. Has no side effects and
    touches no printer/network/disk state, so it's testable on its own —
    the bookkeeping that reacts to each event (resetting per-print extrusion
    tracking, writing a history entry) stays in _check_print_transition.

    ACTIVE and _END_STATUSES are disjoint by construction (0/8/9/14 never
    appear in ACTIVE_STATUSES), so "start" and "end" can never both apply to
    the same transition.

    "start" excludes resuming from a pause (prev in PAUSED_STATUSES) as well
    as already being active — paused(6) -> printing(2) is a resume, not a new
    print, and must not reset per-print extrusion tracking. (This was a real
    bug: PAUSED_STATUSES was never in ACTIVE_STATUSES, so every resume used to
    satisfy "prev not in ACTIVE" and incorrectly fire "start".)
    """
    if cur_status in ACTIVE_STATUSES and prev_status not in ACTIVE_STATUSES | PAUSED_STATUSES:
        return "start"
    if cur_status in _END_STATUSES and prev_status in PRINTING_STATUSES | PAUSED_STATUSES:
        return "end"
    return None


# Why a printer is unreachable, as a small code the state can carry. Deliberately
# never the exception's message: that can contain the IP, access code or a serial,
# and printer state is what browsers, Home Assistant and the external API see.
OFFLINE_REASONS = frozenset({"refused", "timeout", "unreachable", "auth", "silent", "error"})


def classify_offline_reason(exc: BaseException) -> str:
    """The reason code for a failed connect or poll."""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, socket.gaierror):
        return "unreachable"
    # aiomqtt's MqttCodeError carries the MQTT reason code: 4/5 on paho 1.x,
    # but paho 2.x maps CONNACK 4/5 to ReasonCode values 134/135.
    rc = getattr(exc, "rc", None)
    if getattr(rc, "value", rc) in (4, 5, 134, 135):
        return "auth"
    if isinstance(exc, OSError) and exc.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH,
                                                  errno.EHOSTDOWN, errno.ENETDOWN):
        return "unreachable"
    return "error"


# ── Normalized display state ─────────────────────────────────────────────────
#
# Raw status codes (0-21) are the same numeric space across CC1/CC2/Moonraker/
# Prusa — each protocol's own code maps its named states onto these numbers
# (see each printer module's _STATE_MAP/_STATE_STR). This table is the single
# place that turns a raw code into the small, stable vocabulary every consumer
# (history, UI, future notifications) should use instead of re-interpreting
# numbers themselves. Codes not listed here deliberately fall through to
# "unknown" rather than being guessed at. CC1's own names for 11-26 come from
# Elegoo's elegoo-link SDK (see spooler-cc1-research.md).
_DISPLAY_STATE_BY_CODE = {
    0:  "idle",
    1:  "preparing",   # homing
    2:  "printing",
    3:  "printing",
    4:  "printing",
    5:  "pausing",
    6:  "paused",
    7:  "stopping",
    8:  "cancelled",
    9:  "complete",
    10: "preparing",   # file checking
    11: "preparing",   # printer checking (CC1)
    12: "printing",    # recovering (resuming after e.g. power loss)
    13: "printing",    # printing (recovery)
    14: "error",
    15: "preparing",   # warming up
    16: "preparing",   # preheating
    18: "preparing",   # warming up
    19: "preparing",   # warming up
    20: "preparing",   # leveling
    21: "preparing",   # warming up
    17: "preparing",   # resonance test (CC1)
    22: "preparing",   # resonance test completed (CC1)
    23: "preparing",   # filament auto-feeding (CC1, from the printer's screen)
    24: "preparing",   # filament unloading (CC1)
    25: "preparing",   # filament unloading abnormal (CC1) -- see phase label
    26: "preparing",   # filament unloading paused (CC1) -- see phase label
}

_KIND_BY_DISPLAY_STATE = {
    "pausing":   "pause",
    "paused":    "pause",
    "stopping":  "stop",
    "cancelled": "stop",
    "error":     "error",
}

_logged_unknown_display_codes: set = set()


def _first_num(d: dict, *keys, default=None):
    """First key in `keys` that holds a number — the frontend's fallback
    chains (CC1 SDCP names vs CC2/Prusa/Moonraker names), server-side."""
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)):
            return v
    return default


def _progress_percent(pi: dict):
    """Port of the frontend's getProgress(): TotalTicks == 100 means
    CurrentTicks IS the percentage (CC2/Moonraker/PrusaLink); a CC1's own
    Progress next; then layers, raw tick fractions last (layers understate, issue #56). Layers
    apply as soon as TotalLayer > 0 — layer 0 of 200 is 0 %, like the card."""
    if pi.get("TotalTicks") == 100:
        return max(0, min(100, round(pi.get("CurrentTicks") or 0)))
    # CC1 sends its own percentage, the one on its screen, as Progress (its ticks
    # are seconds). 0 is skipped: a finished CC1 print reads 0 again, layers then decide.
    own = pi.get("Progress")
    if isinstance(own, (int, float)) and not isinstance(own, bool) and own > 0:
        return max(0, min(100, round(own)))
    if (pi.get("TotalLayer") or 0) > 0:
        return min(100, round((pi.get("CurrentLayer") or 0) / pi["TotalLayer"] * 100))
    if (pi.get("TotalTicks") or 0) > 0 and pi.get("CurrentTicks") is not None:
        return min(100, round((pi["CurrentTicks"] / pi["TotalTicks"]) * 100))
    return None


def _speed_factor(status: dict, pi: dict):
    """SpeedFactor belongs to CC2/Moonraker/PrusaLink; CC1 (SDCP) only has
    PrintSpeedPct inside PrintInfo — the same pair the card reads."""
    sf = _first_num(status, "SpeedFactor")
    if sf is None:
        sf = _first_num(pi, "PrintSpeedPct")
    return 100 if sf is None else sf


def _canonical_canvas(ci) -> dict | None:
    """The raw canvas blob both adapters pass through as status["canvas_info"]
    (CC1 CMD_CANVAS, CC2 method 2005) mapped once to canonical keys.
    Verified live 2026-11-24 (CC2_INTEGRATION.md §4b): the printer reports
    exactly nine per-tray fields — filament_code is protocol noise and is
    dropped; tray status 0/1/2 is dynamic state (0 empty, 1 loaded/idle,
    2 active); active_tray_id -1 is transient (between prints / at start).
    Canonical keeps the numbers; presentation decides how to render them.
    The browser keeps reading status["canvas_info"] unchanged."""
    if not isinstance(ci, dict):
        return None
    trays = []
    for c in ci.get("canvas_list") or []:
        if not isinstance(c, dict):
            continue
        for t in c.get("tray_list") or []:
            if not isinstance(t, dict) or "tray_id" not in t:
                continue
            trays.append({
                "id":       t.get("tray_id"),
                "status":   t.get("status"),
                "material": t.get("filament_type"),
                "name":     t.get("filament_name"),
                "brand":    t.get("brand"),
                "color":    t.get("filament_color"),
                "min_temp": t.get("min_nozzle_temp"),
                "max_temp": t.get("max_nozzle_temp"),
            })
    if not trays:
        return None
    return {
        "active_tray": ci.get("active_tray_id", -1),
        "trays":       trays,
    }


def classify_display_state(connected: bool, status_code, busy_between_prints: bool = False) -> str:
    """Map (connected, raw status code) to one of: offline, idle, preparing,
    printing, pausing, paused, stopping, complete, cancelled, error, unknown.

    The numeric lookup is deterministic; the only side effect is a one-time
    log line the first time an unrecognised raw code is seen, so it's never
    silently hidden as "idle" (the previous frontend behavior for any code
    outside its hand-maintained table).
    """
    if not connected:
        return "offline"
    if status_code is None:
        return "idle"
    if busy_between_prints and status_code == 0:
        return "preparing"
    state_str = _DISPLAY_STATE_BY_CODE.get(status_code)
    if state_str is not None:
        return state_str
    if status_code not in _logged_unknown_display_codes:
        _logged_unknown_display_codes.add(status_code)
        log.info(f"[State] Unrecognised raw status code {status_code!r} — showing as 'unknown'. "
              f"Please report this on GitHub (include the printer type) so it can be mapped.")
    return "unknown"


class PrinterConnection:
    # The print statuses that mean "levelling the bed", in this driver's own
    # numbering (see each driver). None known: never reported as levelling.
    LEVELLING_STATUSES: frozenset[int] = frozenset()
    # True where the printer's filament figure is an estimate for the whole file
    # rather than a counter: a stopped print then keeps only what was seen while
    # it ran, not the closing figure.
    estimated_filament: bool = False
    # Read-only aliases for the "upload" and "light" capabilities, kept for
    # 2.x consumers until 3.0. The capability set is the only declaration.
    @property
    def supports_upload(self) -> bool:
        return "upload" in self.capabilities

    @property
    def supports_light(self) -> bool:
        return "light" in self.capabilities
    # Filament slots in the printer's tray unit (Canvas/AMS); 0 when it has
    # none. The adapters that do override it — consumers read the canonical
    # key instead of checking the printer brand.
    tray_slots: int = 0
    # Advanced control (T12). Empty until the protocol commands are verified on
    # a real printer; see control.py for how they are checked.
    capabilities: frozenset = frozenset()   # names in capabilities.py; see that registry for the meaning of each
    limits: dict = {}                       # {"nozzle": {"max": 300, "assumed": True}, ...}
    controls_verified: bool = False

    async def set_temperature(self, heater: str, target: float) -> bool:
        return False

    async def set_fan(self, fan: str, percent: int) -> bool:
        return False

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        return False

    async def home(self, axes: str = "XYZ") -> bool:
        return False

    async def auto_level(self) -> bool:
        return False

    async def pid_calibrate(self, target: int) -> bool:
        return False

    async def shaper_calibrate(self) -> bool:
        return False

    async def heaters_off(self, heaters: list) -> bool:
        # Printers that can switch everything off in one command override this
        results = [await self.set_temperature(h, 0.0) for h in heaters]
        return bool(results) and all(results)
    upload_unsupported_reason: str = "File upload is not supported for this printer type."

    def __init__(
        self,
        printer_id: str,
        ip: str,
        name: str,
        mainboard_id: str = "",
        printer_type: str = "cc1",
        access_code: str = "",
    ):
        self.id           = printer_id
        self.ip           = ip
        self.name         = name
        self.mainboard_id = mainboard_id
        self.printer_type = printer_type
        self.access_code  = access_code
        # The class set is the default; a connection may narrow or extend it
        # after it knows the firmware, so capabilities are per connection.
        self.capabilities = frozenset(self.capabilities)
        self.connected    = False
        # Why the last connection attempt failed, as a code (see
        # classify_offline_reason); cleared by a successful connect. Exposed
        # only while disconnected, and never the exception's message.
        self.offline_reason: str | None = None
        self.offline_since: float | None = None   # epoch seconds, start of this outage
        self.status: dict = {}
        self.attrs: dict  = {}
        self.camera_url: str | None = None
        # True/False when the protocol actually reports whether a camera
        # module is physically connected (currently CC2 only, via
        # external_device.camera); None when the protocol doesn't report
        # this at all, so the frontend can tell "known disconnected" apart
        # from "unknown" instead of assuming disconnected by default.
        self.camera_connected: bool | None = None
        self.filament_density: float = FILAMENT_DENSITY
        self._task: asyncio.Task | None = None
        # Light on when a print starts, off when it ends (per-printer option).
        self.auto_light: bool = False
        self._offline_task: asyncio.Task | None = None   # delayed "printer offline" notice
        self._offline_notified = False
        # Set by the power channel when it switches the plug off on purpose: the
        # delayed offline notice is suppressed until this moment.
        self._expected_offline_until: float = 0.0
        self._last_print_status = None
        self._print_start_time: float | None = None
        # Filament bookkeeping for the print in progress (None between prints);
        # saved to disk so a Spooler restart mid-print neither loses nor repeats it.
        self._acct: PrintAccounting | None = None
        # A finished print whose history write failed; retried on the next poll
        # without repeating the end-of-print side effects.
        self._pending_finish: dict | None = None
        # (filename, monotonic_at, metadata) — one small cache read per new
        # filename / minute, never one per browser broadcast; the planned
        # grams and the slicer pauses both come out of it.
        self._meta_memo: tuple | None = None
        # Previous time-left figure, for the large-revision log below.
        self._last_remaining: int | None = None
        self._eta_shadow: eta.Shadow | None = None    # #158 step 1: the file's time left, logged only
        self._eta_file: str | None = None
        self._acct_saved_at = 0.0
        self._acct_saved_mm = 0.0
        self._acct_seq_lock = threading.Lock()
        self._acct_write_lock = threading.Lock()
        self._acct_save_seq = 0
        self._acct_written_seq = 0
        self._acct_pending_snapshot: tuple[int, dict] | None = None
        self._acct_save_task: asyncio.Task | None = None
        self._book_tasks: set[asyncio.Task] = set()     # parts waiting for their write (#142)
        # Per-message outage-log rate limiting (see _plog).
        self._plog_seen: dict[str, float] = {}
        # Highest layer count seen during the print in progress -- some
        # protocols reset TotalLayer/CurrentLayer to 0 on the very status
        # update that reports the print as finished, so the "end" event's own
        # pi would otherwise lose the layer count right when it's needed for
        # history.
        self._max_total_layer = 0
        self._max_current_layer = 0
        self._notif_state: dict = {
            "last_status":      None,
            "nozzle_idle_fired": False,
            "nozzle_hot_seen":  False,
            "nozzle_cool_latched": False,
            "bed_hot_seen":     False,
            "bed_cool_latched": False,
            "layer_fired":      False,
            "layer_seen":       None,
            "nozzle_hot_fired": False,
        }
        self.state_reason: dict | None = None
        # A fault reported while the printer is neither printing nor in any
        # print-related pause/stop/error state -- e.g. a standalone bed
        # levelling/calibration run that fails. state_reason only exists for
        # print-flow states (see _update_state_reason), so without this a
        # fault like that would never be noticed. Same shape as state_reason
        # minus "kind"/"initiated_by" (always the printer, there's no print
        # command to attribute it to).
        self.standalone_fault: dict | None = None
        # Short label for what a "preparing" printer is doing right now
        # ("Leveling", "Homing", ...); "" when the protocol can't say.
        self.phase: str = ""
        self._last_spooler_cmd_at: float | None = None
        self._current_print_pauses: list = []
        # Who started the current print (Spooler username), for the history entry.
        # Set by the start action just before the printer reports the print, then
        # captured when the "print started" event fires.
        self._pending_owner: str | None = None
        self._pending_job_id: str | None = None   # the queue job starting this print, if any
        self._pending_labels: dict | None = None  # that job's reference/project/note, carried at start
        self._pending_started_by: str | None = None  # who pressed start on that queue job
        self._pending_leveling: bool | None = None   # the levelling a Spooler start asked for (#315)
        self._pending_via: str | None = None          # the API key name it came through, when one sent it
        self._current_print_owner: str | None = None
        self._current_print_via: str | None = None
        # Epoch seconds (not an ISO string) deliberately — the frontend does
        # "how long ago was this" math against it, which an ISO string without
        # a timezone suffix (as time.strftime("%Y-%m-%dT%H:%M:%S") produces
        # elsewhere in this file) would make ambiguous across server/browser
        # timezones. Updated in _broadcast_state(), not here, so it reflects
        # the last time we actually heard from the printer, not construction.
        self.last_seen: float | None = None

    # ── Public interface ───────────────────────────────────────────────────────

    def mark_spooler_command(self) -> None:
        """Call whenever Spooler itself sends a pause/stop command, so a
        pause/stop state observed shortly after can be attributed to
        "spooler" rather than "printer" or "unknown"."""
        self._last_spooler_cmd_at = time.time()

    def _protocol_reason_hint(self) -> dict | None:
        """Override in a subclass to surface protocol-specific reason info
        when available (e.g. Moonraker's print_stats.message, CC2's
        error_code). Return a dict with any of "code", "category", "message",
        "raw" — or None if this protocol doesn't currently surface anything
        for the printer's present state. Must never guess: only return
        fields actually present in the payload, exactly as reported.
        """
        return None

    def diagnostic_capture_fields(self, probe_id: str) -> dict:
        """Allowlisted sanitized fields for a diagnostic capture probe (#371).
        Drivers override this for protocol-specific fields; never raw frames."""
        return {}

    def _is_busy_between_prints(self) -> bool:
        """CC1 reports a machine-level mode in CurrentStatus alongside the
        print status. When PrintInfo.Status says idle but the machine is doing
        something else (self-check 4, auto-leveling 5, resonance test 6, busy
        7, file check 8, homing 9, filament unload 10, PID 11), the printer is
        busy, not plain idle. Per Elegoo's SDK the first entry is used, or the
        second when the first is 2 (file transfer). Other protocols never
        populate CurrentStatus, so this is a harmless no-op for them."""
        arr = self.status.get("CurrentStatus")
        if not isinstance(arr, list) or not arr:
            return False
        mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
        return mode in (4, 5, 6, 7, 8, 9, 10, 11)

    def _machine_idle(self) -> bool:
        """The machine-level mode (CC1's CurrentStatus) says idle, or the
        protocol doesn't report one. 1 (printing) counts as not idle here, so
        a print that is starting isn't taken for an idle printer."""
        arr = self.status.get("CurrentStatus")
        if not isinstance(arr, list) or not arr:
            return True
        mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
        return mode == 0

    def _decoded_printinfo(self) -> dict:
        """Decode PrintInfo hex keys and normalise CC1 time fields.

        CC1 SDCP firmware exposes elapsed/total time as CurrentTicks/TotalTicks
        (both in seconds) instead of PrintTime/RemainTime.  Normalise here so the
        browser and history recording can use the same field names regardless of
        printer type.
        """
        pi = decode_printinfo(self.status.get("PrintInfo", {}))
        if self.printer_type == "cc1" and not pi.get("PrintTime"):
            ct = pi.get("CurrentTicks") or 0
            tt = pi.get("TotalTicks") or 0
            if ct:
                pi["PrintTime"]  = ct
                pi["RemainTime"] = max(0, tt - ct)
        return pi

    def to_dict(self) -> dict:
        pi = self._decoded_printinfo()
        filament_mm = pi.get("TotalExtrusion", 0) or 0
        filename = self._filename_for(pi)
        display_state = classify_display_state(self.connected, pi.get("Status"), self._is_busy_between_prints())
        estimated_mm = self._live_estimate_mm(pi, filename, display_state)
        if estimated_mm > 0:
            filament_mm = estimated_mm
        pauses, pause_layers = self._pauses(filename)
        # Replace raw PrintInfo (may have hex-encoded SDCP keys) with decoded version
        # so the browser can read plain field names like Filename directly.
        status = {**self.status, "PrintInfo": pi} if "PrintInfo" in self.status else self.status
        # An offline printer's status dict is its last reading — history, not
        # a measurement. The canonical temps zero out like the card does.
        temps = status if self.connected else {}
        # Fan percents (CC1/CC2 put them into status['FanSpeed'] under the
        # spooler names). Same offline rule as the temps; consumers gate fan
        # entities on capabilities, not values — a printer without fans reads 0.
        fans = (status.get("FanSpeed") or {}) if self.connected else {}
        return {
            "id":              self.id,
            "ip":              self.ip,
            "name":            self.name,
            "printer_type":    self.printer_type,
            "has_access_code": bool(self.access_code),
            "mainboard_id":    self.mainboard_id,
            "connected":       self.connected,
            "offline_reason":  None if self.connected else self.offline_reason,
            "offline_since":   None if self.connected else self.offline_since,
            "status":          status,
            "state":           display_state,
            "state_reason":    self.state_reason,
            "standalone_fault": self.standalone_fault,
            "phase":           self.phase if self.connected else "",   # stale once the printer is gone
            "last_seen":       self.last_seen,
            "firmware_version": self.firmware_version,
            "firmware_tested":  firmware.is_tested(self.printer_type, self.firmware_version),
            "firmware_note":    firmware.note_for(self.printer_type, self.firmware_version),
            # The server's clock when this was sent, so a browser whose clock
            # differs can compare last_seen against the server's "now".
            "server_time":     time.time(),
            "attrs":           self.attrs,
            "camera_url":      self.camera_url,
            "camera_connected": self.camera_connected,
            "supports_upload": self.supports_upload,
            "supports_light":  self.supports_light,
            "auto_light":      self.auto_light and self.supports_light,
            "capabilities":    sorted(self.capabilities),
            "control_available": bool(self.capabilities & CONTROL_CAPABILITIES),
            "limits":          self.limits,
            "controls_verified": self.controls_verified,
            "upload_unsupported_reason": None if self.supports_upload else self.upload_unsupported_reason,
            "spaghetti":       spaghetti.status_for(self.id),
            "dataset":         dataset.status_for(self.id),
            "filament_mm":     round(filament_mm, 1),
            "filament_g":      filament_mm_to_grams(filament_mm, self.filament_density),
            # True when filament_mm/filament_g are the slicer's estimate scaled to the
            # layers printed, because the printer reports no extrusion counter.
            "filament_estimated": estimated_mm > 0,
            # The file on the bed and what the slicer says it needs in total
            # (None when Spooler never saw it, e.g. a slicer-direct print).
            "filename":           filename,
            "filament_planned_g": self._planned_grams(filename),
            # "Too little filament: …" when the print started on spools with
            # less left than it needs (#141), else None.
            "filament_notice":    state.filament_notices.get(self.id),
            # What the loaded spools have left now, during a print (#148), as
            # spool_watch.py estimates it: {str(spool id): grams}; None when no
            # print runs or nothing is known.
            "spool_estimates":    state.spool_estimates.get(self.id),
            # The slicer's pauses for the file on the bed: {layer, z} each
            # (0-based, like the printer's layer count), plus the file's own
            # layer total as a fallback before the printer reports one.
            "gcode_pauses":       pauses,
            "gcode_layers":       pause_layers,
            # The time left from the file's own time map at the print's
            # measured pace (#158), steadier than the printer's time_remaining:
            # {remaining_s, pace (printer s per slicer s), pause_in_s
            # {"<0-based layer>": s}}. None without a dense map, before a pace
            # is measured, or when no print runs; then time_remaining stands.
            "eta":                self._eta_view(pauses),
            # #315: how long this printer takes to get ready before its own clock
            # starts, as warmup.py learned it ({levelled, plain, any, left_s,
            # finish_in_s}), or None before it has looked. Read here, not computed.
            "warmup":             state.warmups.get(self.id),
            # #313: a print planned to start later on this printer, as planned.py
            # keeps it (state.planned), or None. Read here, not computed.
            "planned":            state.planned.get(self.id),
            # Canonical numeric state: protocol key differences end here.
            # Consumers (bridge now, future channels) read these keys and
            # own no per-protocol logic; the browser still reads the raw
            # keys and can migrate when convenient. An offline printer's
            # last readings are history, not a measurement — the card shows
            # "--", so the canonical temps read 0 too.
            "nozzle_temp":     _first_num(temps, "TempOfNozzle", "NozzleTemp", default=0),
            "nozzle_target":   _first_num(temps, "TempTargetNozzle", "NozzleTempTarget", default=0),
            "bed_temp":        _first_num(temps, "TempOfHotbed", "BedTemp", default=0),
            "bed_target":      _first_num(temps, "TempTargetHotbed", "BedTempTarget", default=0),
            "chamber_temp":    _first_num(temps, "TempOfBox", "ChamberTemp", default=0),
            "chamber_target":  _first_num(temps, "TempTargetBox", default=0),
            "fan_part":        _first_num(fans, "part", default=0),
            "fan_aux":         _first_num(fans, "aux", default=0),
            "fan_chamber":     _first_num(fans, "chamber", default=0),
            "progress":        _progress_percent(pi),
            "layer":           pi.get("CurrentLayer") or 0,
            "total_layer":     pi.get("TotalLayer") or 0,
            "time_remaining":  pi.get("RemainTime") or 0,
            # The printer's own total for the print: a CC1 reports it before its
            # clock starts, when time_remaining is still 0. 0 when not reported.
            "time_total":      pi.get("TotalTicks") or 0,
            # The slicer's time for the file on the bed, None when Spooler never saw it.
            "planned_time_s":  gcode.planned_time_s(self._file_meta(pi.get("Filename") or "")),
            # The printer is levelling its bed now; which status says so is the
            # driver's word (LEVELLING_STATUSES), not this class's.
            "levelling":       bool(self.connected and pi.get("Status") in self.LEVELLING_STATUSES),
            "time_elapsed":    pi.get("PrintTime") or 0,
            "speed_factor":    _speed_factor(status, pi),
            # Canonical Canvas: protocol key differences end here, same rule
            # as the numeric keys above. None when the printer reports no
            # tray data at all. tray_slots is the hardware slot count, so a
            # consumer needs no per-brand check.
            "tray_slots":      self.tray_slots,
            "canvas":          _canonical_canvas(self.status.get("canvas_info")),
            # The joined tray→Spoolman inventory (state.tray_spools, computed
            # by spoolman.rebuild_tray_spools). A memory read: the printer
            # layer never talks to Spoolman. [] when no tray is linked.
            "tray_spools":     list(state.tray_spools.get(self.id) or []),
            # Slots whose spool a person is asked to pick, with the spools
            # to pick from ({str(tray_id): [spool ids]}); {} when none.
            "tray_choices":    {k: list(v) for k, v in (state.tray_choices.get(self.id) or {}).items()},
        }

    def print_context(self) -> dict:
        """The running print's session facts, for the print registry.

        Public on purpose: the registry reads this instead of the printer's
        private fields. The layer counts are None when the printer has not
        reported them and 0 when it reported 0 (#190)."""
        acct = self._acct
        pi = self._decoded_printinfo()
        current = pi.get("CurrentLayer")
        total = pi.get("TotalLayer")
        started = acct.started_at if acct is not None else None
        if started is None:
            started = self._print_start_time
        return {
            "print_id": acct.print_id if acct is not None else None,
            "job_id": acct.job_id if acct is not None else None,
            "owner": self._current_print_owner,
            "via": self._current_print_via,
            "started_at": started,
            "current_layer": current if isinstance(current, (int, float)) and not isinstance(current, bool) else None,
            "total_layers": total if isinstance(total, (int, float)) and not isinstance(total, bool) else None,
            "pauses": [dict(p) for p in self._current_print_pauses],
            "labels": dict(acct.labels) if acct is not None else {},
        }

    def forensic_print_id(self) -> str | None:
        """The running print's id for a forensics record, if a print is active."""
        acct = getattr(self, "_acct", None)
        return getattr(acct, "print_id", None) if acct is not None else None

    async def save_accounting_now(self) -> None:
        """Called when Spooler shuts down: write the running print's filament
        figures to disk now, so a restart carries on from here."""
        if self._acct is not None:
            self._observe_extrusion()
            await self._flush_accounting(force=True)

    def stop(self) -> None:
        if self._offline_task is not None:
            self._offline_task.cancel()
            self._offline_task = None
        if self._task:
            self._task.cancel()

    async def start(self) -> None:
        try:
            while True:
                await self.connect()
                # The status-frame path arms the offline timer too, but a
                # printer that is already down sends no frames: without this,
                # printer_offline/printer_online stay silent around a
                # Spooler restart (observed live 2026-11-28).
                self._track_connection_for_notifications()
                if not self.connected:
                    self._plog("Retrying in 5 s …")
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            pass

    def _plog(self, msg: str) -> None:
        """Log a printer-lifecycle line, but at most once per heartbeat while
        the same message repeats: a deliberately powered-down printer used to
        write three lines every 5 s for as long as it stayed off. A changed
        message (reconnect, a new error) logs immediately."""
        seen = self._plog_seen.get(msg)
        now = time.monotonic()
        if seen is None or now - seen >= _PLOG_HEARTBEAT_S:
            log.info(f"[Printer {self.name}] {msg}")
            self._plog_seen[msg] = now

    def _mark_offline(self, reason: str) -> None:
        """Record why the connection is down. Only the code goes into the state;
        the exception's message stays out of it (it can name the address). The
        outage start is kept for the whole outage, so retries do not move it."""
        reason = reason if reason in OFFLINE_REASONS else "error"
        if self.offline_since is None:
            self.offline_since = time.time()
        self.offline_reason = reason

    def _mark_online(self) -> None:
        """A connection succeeded: the previous outage's reason no longer applies."""
        self.offline_reason = None
        self.offline_since = None

    # ── Subclass contract ──────────────────────────────────────────────────────

    async def connect(self) -> None:
        raise NotImplementedError

    async def send_cmd(self, cmd: int, data: dict) -> bool:
        raise NotImplementedError

    def _update_filament_density(self) -> None:
        self.filament_density = get_spool_density(self.id)

    def _on_tray_change(self, new_spool_id: int | None, from_idle: bool = False) -> None:
        """The spool feeding the extruder changed. Everything extruded so far
        belongs to the outgoing spool; the rest goes to the new one. Between
        prints this does nothing (the next print reads the active tray when it
        starts)."""
        if self._acct is None:
            return
        if new_spool_id is None and self._acct.current_spool is not None:
            # The printer stopped reporting an active slot (a CC2 reports -1
            # when the print finishes). The filament feeding the extruder has
            # not changed, so the rest stays with the same spool; switching to
            # None filed the tail as "no spool is linked" and discarded it.
            self._observe_extrusion()
            return
        self._observe_extrusion()
        self._acct.switch_spool(new_spool_id, from_idle=from_idle)
        self._save_accounting(force=True)
        self._book_parts()

    def _tray_link_changed(self, tray_id, spool_id, previous=None,
                           mode: str | None = None) -> None:
        """A tray's linked spool changed (by hand or auto-link).

        If that tray feeds a running print, the accounting changes now.
        `mode="correct"` means the old link was wrong: everything this print
        charged to it moves to the new spool. `mode="swap"` means the physical
        spool changed: what was extruded before stays on the old one and the
        rest goes to the new one. A link with nothing known adopts the spool
        for the whole print either way. Without a mode (an API or MQTT caller
        that was not asked) the link is saved and the accounting is left alone."""
        if self._acct is None or spool_id is None or mode not in ("correct", "swap"):
            return
        active = (self.status.get("canvas_info") or {}).get("active_tray_id", -1)
        try:
            active = int(active)
        except (TypeError, ValueError):
            return
        if active < 0 or str(active) != str(tray_id):
            return
        self._observe_extrusion()
        if mode == "swap":
            self._acct.switch_spool(spool_id, from_idle=True)
        else:
            # Parts keep the spool they were booked to; a part counts as
            # previous's if the corrections so far lead it there (1 → 2 → 3).
            had_parts = any(self._acct.right_spool(p.spool) == previous for p in self._acct.parts)
            self._acct.reassign_spool(previous, spool_id)
            if had_parts:
                # Parts already booked to the wrong spool are the ledger's:
                # it moves what Spoolman doesn't have and flags what it has,
                # once the running record holds the correction.
                self._save_then_publish_correction(self._acct, previous, spool_id)
                self._book_parts()
                return
        self._save_accounting(force=True)
        self._book_parts()

    def _save_then_publish_correction(self, a: PrintAccounting, wrong, right) -> None:
        def publish(saved: bool) -> None:
            if saved:
                state.publish("spool_link_corrected", printer_id=self.id,
                              data={"print_id": a.print_id, "wrong": wrong, "right": right})
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            publish(self._save_accounting_sync(force=True, acct=a))
            return

        async def saved_then_publish() -> None:
            publish(await self._save_accounting_confirmed(a))
        task = loop.create_task(saved_then_publish(), name=f"book-parts:{self.id}")
        self._book_tasks.add(task)
        task.add_done_callback(self._book_tasks.discard)

    # ── Per-print filament accounting (T22) ────────────────────────────────────

    def _tray_spool(self):
        """The Spoolman spool linked to the active Canvas/AMS slot, or None."""
        active = (self.status.get("canvas_info") or {}).get("active_tray_id", -1)
        return (state.tray_map.get(self.id) or {}).get(str(active)) if active is not None and active >= 0 else None

    def _has_trays(self) -> bool:
        return bool((self.status.get("canvas_info") or {}).get("canvas_list"))

    def _observe_extrusion(self) -> None:
        if self._acct is None:
            return
        total = self._decoded_printinfo().get("TotalExtrusion", 0) or 0
        if self._acct.observe(total):
            log.info(f"[Printer {self.name}] Extrusion counter went back (to {float(total):.0f} mm); "
                  f"adding the earlier {self._acct.carry_mm:.0f} mm to this print's total")
        self._save_accounting()
        self._book_parts()

    def _book_parts(self) -> None:
        """Deduct during the print (#142): a spool that stopped feeding gives
        up what it used so far, and the feeding spool every
        spoolman.deduct_every_g grams. A part is saved with the accounting
        before the ledger hears of it, so a restart re-sends a part the
        ledger missed instead of booking it twice (the ledger refuses a
        repeated id); one that can't be saved is booked again later."""
        a = self._acct
        if a is None or not is_enabled("spoolman"):
            return
        density = self.filament_density or FILAMENT_DENSITY
        step_g = config.get("spoolman.deduct_every_g") or 0
        booked = []
        for key in {*a.per_spool, a.current_spool}:
            spool = key if key is not None else self._single_spool(a)
            if spool is None:
                continue          # the end decides where it goes, or discards it
            mm = a.unbooked_mm(key)
            grams = filament_mm_to_grams(mm, density) if mm > 0 else 0
            if grams <= 0 or (key == a.current_spool and (not step_g or grams < step_g)):
                continue
            booked.append(a.book_part(key, spool, mm, grams))
        if not booked:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:                       # off the loop: write here
            self._settle_parts(a, booked, self._save_accounting_sync(force=True, acct=a))
            return
        # On the loop the write goes to a worker thread (#266); the ledger
        # hears of the parts only once the running record holds them.
        task = loop.create_task(self._book_parts_saved(a, booked), name=f"book-parts:{self.id}")
        self._book_tasks.add(task)             # a strong reference until it is done
        task.add_done_callback(self._book_tasks.discard)

    async def _book_parts_saved(self, a: PrintAccounting, booked: list) -> None:
        self._settle_parts(a, booked, await self._save_accounting_confirmed(a))

    def _settle_parts(self, a: PrintAccounting, booked: list, saved: bool) -> None:
        """Send saved parts to the ledger; a part that could not be saved is
        dropped and booked again later."""
        if not saved:
            for part in booked:
                a.drop_part(part)
            return
        self._publish_parts(a)

    async def _save_accounting_confirmed(self, a: PrintAccounting) -> bool:
        """Write the running record off the loop, now, and report whether this
        snapshot (or a newer one) reached the store."""
        self._accounting_due(True, a)
        seq = self._next_accounting_seq()
        self._acct_pending_snapshot = (seq, a.to_dict())
        await self._wait_accounting_saves()
        if self._acct_written_seq >= seq:
            return True
        self._acct_saved_at = 0.0              # the next frame tries again
        return False

    def _single_spool(self, a: PrintAccounting):
        """Where a printer without slots deducts: the spool Spoolman has at
        it, else the one seen when the print started. None on a slot printer,
        where filament with no linked spool is discarded at the end."""
        if self._has_trays():
            return None
        info = last_spool_info(self.id)
        return info.get("spool_id") if info.get("status") == "found" else a.start_spool

    def _publish_parts(self, a: PrintAccounting) -> None:
        """Every part the accounting holds, for the ledger: the ones it has
        are refused by their id, so this is safe to repeat after a restart."""
        if a.parts:
            state.publish("filament_parts_booked", printer_id=self.id,
                          data={"print_id": a.print_id, "job_id": a.job_id, "location": self.name,
                                "parts": [list(p) for p in a.parts]})

    def _reset_per_print_extrusion(self) -> None:
        """Called when a genuinely new print starts (the moment the accounting
        is created). Protocols that keep per-print filament bookkeeping on the
        adapter reset it here; the default is nothing, because protocols whose
        filament figure comes straight from the printer's status have no
        per-print state to leak."""

    PLANNED_MEMO_TTL_S = 60.0

    def _file_meta(self, filename: str) -> dict:
        """The cached slicer metadata for `filename`, read once a minute."""
        if not filename:
            return {}
        now = time.monotonic()
        memo = self._meta_memo
        if memo and memo[0] == filename and now - memo[1] < self.PLANNED_MEMO_TTL_S:
            return memo[2]
        meta = gcode.cached_meta(filename)
        self._meta_memo = (filename, now, meta)
        return meta

    def _pauses(self, filename: str) -> tuple[list, int | None]:
        """The slicer's pauses for `filename` and the file's layer count, or
        ([], None) when Spooler never saw the file."""
        meta = self._file_meta(filename)
        pauses = [
            {"layer": p["layer"], "z": p.get("z"), "pct": p.get("pct")}
            for p in (meta.get("pauses") or [])
            if isinstance(p, dict) and isinstance(p.get("layer"), int)
        ]
        layers = meta.get("layers")
        layers = int(layers) if isinstance(layers, (int, float)) else None
        return pauses, layers

    def _filename_for(self, pi: dict) -> str:
        """The file on the bed: what the printer reports, else the accounting's
        filename (a slicer-direct print the printer doesn't name)."""
        return pi.get("Filename") or (self._acct.filename if self._acct is not None else "") or ""

    def _pause_matches_the_file(self) -> bool:
        """True when the file planned a pause at the printer's current layer.

        A slicer's M600 (after ``;PAUSE_PRINT``) has no Spooler command and no
        printer hint behind it, so without this it reads as "unknown". The
        file's pauses are the same `gcode_pauses` the card draws."""
        pi = self._decoded_printinfo()
        layer = pi.get("CurrentLayer")
        filename = self._filename_for(pi)
        if not isinstance(layer, int) or not filename:
            return False
        pauses, _ = self._pauses(filename)
        # The file counts layers from 0, the printer from 1 (#303).
        return any(p.get("layer") == layer - 1 for p in pauses)

    # A printer revising its time-left estimate by five minutes or more in one
    # update looks like a UI bug ("1 min left" then "22 min left"), so it is
    # logged where the jump happened instead of being guessed about later.
    REMAINING_JUMP_S = 300

    def _note_remaining_estimate(self, remaining, layer=None) -> None:
        """Log a large jump in the printer's own time-left figure (INFO: rare,
        and the card shows that figure verbatim)."""
        try:
            remaining = int(remaining)
        except (TypeError, ValueError):
            return
        prev = self._last_remaining
        self._last_remaining = remaining
        if prev is None or remaining <= 0 or prev <= 0:
            return
        if abs(remaining - prev) < self.REMAINING_JUMP_S:
            return
        where = f" at layer {layer}" if layer is not None else ""
        shadow_state = self._eta_shadow.estimate if self._eta_shadow else None
        shadow = shadow_state.last if shadow_state is not None else None
        theirs = f"; the file's figure {shadow:.0f} s" if shadow is not None else ""
        log.info(f"[Printer {self.name}] time-left estimate jumped "
                 f"{prev} s -> {remaining} s ({remaining - prev:+d} s){where}{theirs}")
        if forensics.captures_enabled():
            try:
                pi = self._decoded_printinfo()
                forensics.capture("eta_jump", {
                    "layer": layer,
                    "elapsed_s": pi.get("PrintTime"),
                    "remaining_s": remaining,
                    "previous_remaining_s": prev,
                    "delta_s": remaining - prev,
                    "eta_remaining_s": round(shadow_state.last) if shadow_state is not None and shadow_state.last is not None else None,
                    "eta_pace": round(shadow_state.pace(), 2) if shadow_state is not None and shadow_state.last is not None else None,
                    "time_map": "none" if shadow_state is None else ("ready" if shadow_state.ready else "warming"),
                }, printer_id=self.id, printer_type=self.printer_type,
                    firmware_version=self.firmware_version,
                    print_id=self.forensic_print_id())
            except Exception:
                pass

    def _note_eta_shadow(self, pi: dict, active: bool, paused: bool) -> None:
        """#158: work out the time left from the file's own time map (shown on
        the card through to_dict's "eta") and log it next to the printer's
        figure at each quarter of the print, so the logs show which one is
        closer. Only for files Spooler parsed with a dense map; looked up once
        per file."""
        filename = pi.get("Filename") or ""
        if not active or not filename:
            return
        if filename != self._eta_file:
            self._eta_file = filename
            tmap = gcode.cached_meta(filename).get("time_map")
            self._eta_shadow = eta.Shadow(tmap) if tmap else None
        if self._eta_shadow is None:
            return
        # The printer counts layers from 1, the file's ;LAYER: numbering from 0.
        layer = max((pi.get("CurrentLayer") or 0) - 1, 0)
        line = self._eta_shadow.observe(layer, pi.get("PrintTime") or 0,
                                        pi.get("RemainTime") or 0, paused=paused)
        if line:
            log.info(f"[Printer {self.name}] time left for {filename}: {line}")

    def _eta_view(self, pauses: list) -> dict | None:
        shadow = self._eta_shadow
        e = shadow.estimate if shadow else None
        if e is None or not e.ready or e.last is None:
            return None
        pause_in = {}
        for pause in pauses or []:
            layer = pause.get("layer")
            if isinstance(layer, int) and 0 <= layer < len(e.starts):
                t = e.time_until(e.starts[layer])
                if t is not None:
                    pause_in[str(layer)] = round(t)
        return {"remaining_s": round(e.last), "pace": round(e.pace(), 2), "pause_in_s": pause_in}

    def _end_eta_shadow(self, filename: str, completed: bool, print_time: float) -> None:
        """Score both figures against the real finish of a completed print."""
        shadow, self._eta_shadow, self._eta_file = self._eta_shadow, None, None
        summary = shadow.summary(print_time) if shadow and completed and print_time else None
        if summary:
            log.info(f"[Printer {self.name}] time left for {filename}: {summary}")

    def _planned_grams(self, filename: str) -> float | None:
        """The slicer's total filament for `filename` in grams, or None when
        Spooler never saw the file (a slicer-direct print) or the metadata
        carries no filament figure. g first; millimetres/metres are converted
        with this printer's density (kept fresh from Spoolman), so Cura-style
        files work too. Memoized per filename for a minute: to_dict() runs on
        every browser broadcast, the metadata read is a small JSON file."""
        if not filename:
            return None
        meta = self._file_meta(filename)
        grams = meta.get("filament_used_g")
        if not grams:
            mm = meta.get("filament_used_mm")
            if not mm and meta.get("filament_used_m"):
                mm = float(meta["filament_used_m"]) * 1000
            if mm:
                grams = filament_mm_to_grams(float(mm), self.filament_density)
        return round(float(grams), 1) if grams and float(grams) > 0 else None

    @staticmethod
    def _file_mm(filename: str) -> float:
        """The slicer's filament estimate for the whole of `filename` in mm, or 0
        when Spooler never saw the file."""
        meta = gcode.cached_meta(filename)
        mm = meta.get("filament_used_mm") or 0
        if not mm and meta.get("filament_used_g"):
            density = meta.get("filament_density") or FILAMENT_DENSITY
            mm = meta["filament_used_g"] / filament_mm_to_grams(1000, density) * 1000
        return float(mm or 0)

    def _estimated_file_mm(self, filename: str, completed: bool) -> float:
        """The slicer's filament estimate for `filename` in mm (0 if Spooler never
        saw the file), scaled to the layers printed when the print didn't finish."""
        mm = self._file_mm(filename)
        if not mm:
            return 0.0
        if completed:
            return mm
        if self._max_total_layer > 0:
            return mm * min(1.0, self._max_current_layer / self._max_total_layer)
        return 0.0

    def _live_estimate_mm(self, pi: dict, filename: str, state: str) -> float:
        """Filament used so far, for a printer that reports no extrusion counter
        (the CC1 on its 1.4.x firmware): the same estimate the history books
        when the print ends, the file's total scaled to the layers printed.
        0 when the printer has a counter, nothing is printing, or the file is unknown."""
        if "TotalExtrusion" in pi or not filename or state not in ("printing", "pausing", "paused"):
            return 0.0
        total = max(pi.get("TotalLayer", 0) or 0, self._max_total_layer)
        if total <= 0:
            return 0.0
        layer = max(pi.get("CurrentLayer", 0) or 0, self._max_current_layer)
        return self._file_mm(filename) * min(1.0, layer / total)

    def _write_accounting(self, seq: int, snapshot: dict) -> bool:
        """One running-row write, serialized and ignoring stale snapshots."""
        with self._acct_write_lock:
            if seq < self._acct_written_seq:
                return True
            try:
                save_active_data(self.id, snapshot)
            except OSError as e:
                log.warning(f"[Printer {self.name}] Could not save print accounting: {e}")
                return False
            self._acct_written_seq = seq
            return True

    async def _drain_accounting_saves(self) -> None:
        """Write the newest pending running-row snapshot, one at a time."""
        while self._acct_pending_snapshot is not None:
            seq, snapshot = self._acct_pending_snapshot
            self._acct_pending_snapshot = None
            ok = await asyncio.to_thread(self._write_accounting, seq, snapshot)
            if not ok and self._acct_pending_snapshot is None:
                # A failed write must not wait out the 20 s throttle before the
                # next status frame tries again.
                self._acct_saved_at = 0.0

    def _next_accounting_seq(self) -> int:
        with self._acct_seq_lock:
            self._acct_save_seq += 1
            return self._acct_save_seq

    def _schedule_accounting_save(self, snapshot: dict) -> bool:
        seq = self._next_accounting_seq()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            ok = self._write_accounting(seq, snapshot)
            if not ok:
                self._acct_saved_at = 0.0
            return ok
        self._acct_pending_snapshot = (seq, snapshot)
        if self._acct_save_task is None or self._acct_save_task.done():
            self._acct_save_task = loop.create_task(self._drain_accounting_saves())
        return True

    async def _wait_accounting_saves(self) -> None:
        while True:
            if self._acct_pending_snapshot is not None and (
                    self._acct_save_task is None or self._acct_save_task.done()):
                self._acct_save_task = asyncio.get_running_loop().create_task(
                    self._drain_accounting_saves())
            task = self._acct_save_task
            if task is None or task.done():
                return
            await task

    async def _flush_accounting(self, force: bool = False,
                                acct: PrintAccounting | None = None) -> bool:
        ok = self._save_accounting(force=force, acct=acct)
        await self._wait_accounting_saves()
        return ok

    def _accounting_due(self, force: bool, acct: PrintAccounting) -> bool:
        now = time.monotonic()
        if not force and now - self._acct_saved_at < 20 and abs(acct.total_mm() - self._acct_saved_mm) < 50:
            return False
        self._acct_saved_at, self._acct_saved_mm = now, acct.total_mm()
        return True

    def _save_accounting(self, force: bool = False,
                         acct: PrintAccounting | None = None) -> bool:
        """Queue the running print's accounting snapshot for the store, when
        due or forced. On the event loop the write runs in a worker thread and
        rapid frames coalesce to the newest snapshot; off the loop it is written
        synchronously (label edits need the result)."""
        a = self._acct if acct is None else acct
        if a is None or not self._accounting_due(force, a):
            return True
        return self._schedule_accounting_save(a.to_dict())

    def _save_accounting_sync(self, force: bool = False,
                              acct: PrintAccounting | None = None) -> bool:
        """Write the running print's accounting on the calling thread and report
        whether the store accepted it (label edits need the result)."""
        a = self._acct if acct is None else acct
        if a is None or not self._accounting_due(force, a):
            return True
        ok = self._write_accounting(self._next_accounting_seq(), a.to_dict())
        if not ok:
            self._acct_saved_at = 0.0
        return ok

    def set_pending_print(self, owner: str | None = None, job_id: str | None = None,
                          labels: dict | None = None, started_by: str | None = None,
                          leveling: bool | None = None, via: str | None = None) -> None:
        """The start handoff: who starts the next print here and, for a queue
        job, its id, planned labels and who pressed start on its card (#311),
        and whether the start asked for levelling (#315; None: not chosen).
        The printer captures them when it reports the start; setting them as
        one unit keeps them in step."""
        self._pending_owner = owner
        self._pending_job_id = job_id
        self._pending_labels = dict(labels) if labels else None
        self._pending_started_by = started_by
        self._pending_leveling = leveling
        self._pending_via = via

    def clear_pending_print(self) -> None:
        """The handoff did not become a print: nothing of it may reach the next one."""
        self._pending_owner = None
        self._pending_job_id = None
        self._pending_labels = None
        self._pending_started_by = None
        self._pending_leveling = None
        self._pending_via = None

    # How long an edit waits for the printer's loop to take the labels before
    # giving up: bounded so a stalled loop cannot hold the print-fields actor.
    LABEL_EDIT_TIMEOUT_S = 5.0

    def set_print_labels(self, job_id: str, labels: dict) -> bool:
        """The queue edited the planned labels (reference/project/note) of the job
        that started a print here. Before the printer reports the start they wait
        on the pending handoff; while the print runs they replace the record's own,
        so the entry written at the end carries the edit. A print from another
        job is not touched (#240). Returns whether this printer's record owns
        that job; raises when the print is finishing or the edit could not be
        applied, so an edit is never silently dropped."""
        loop = state.main_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is loop:
            # Waiting for this loop while holding its actor would deadlock.
            raise RuntimeError("set_print_labels must not run on the printer's event loop")
        with state.print_fields_lock:
            if (self._acct is not None and self._acct.job_id == job_id
                    and state.is_print_finishing(self._acct.print_id)):
                raise PrintFinishingError("This print is finishing; try again in a moment.")
            pending = self._pending_finish
            if (pending is not None and pending["entry"].get("queue_job_id") == job_id
                    and state.is_print_finishing(pending["entry"]["id"])):
                raise PrintFinishingError("This print is finishing; try again in a moment.")
            if loop is not None and loop.is_running():
                # The printer's loop is the only writer of its running record;
                # the lock is held across the wait so the end-of-print snapshot
                # cannot slip in before the labels land. Bounded: a stalled loop
                # cannot hold the actor (and every later edit) forever. The gate
                # makes the timeout atomic with the in-memory change: either it
                # happened (and is saved here, off the loop) or it never will.
                gate = threading.Lock()
                applied: list[tuple[bool, PrintAccounting | None, dict | None]] = []
                abandoned = False

                async def apply_on_loop() -> None:
                    nonlocal abandoned
                    with gate:
                        if abandoned:
                            return
                        applied.append(self._set_labels_in_memory(job_id, labels))

                future = asyncio.run_coroutine_threadsafe(apply_on_loop(), loop)
                try:
                    future.result(timeout=self.LABEL_EDIT_TIMEOUT_S)
                except TimeoutError:
                    with gate:
                        abandoned = True
                    future.cancel()
                if not applied:
                    raise PrintFinishingError(
                        "The printer did not take the edit in time; try again in a moment.")
                updated, changed, previous = applied[0]
                self._save_label_record(changed, previous)
                return updated
            return self._apply_print_labels_now(job_id, labels)

    def _set_labels_in_memory(
            self, job_id: str, labels: dict
    ) -> tuple[bool, PrintAccounting | None, dict | None]:
        """Set the labels on the pending handoff and/or the running record.
        Returns (updated, changed_record, previous_labels)."""
        updated = False
        changed = None
        previous = None
        if self._pending_job_id == job_id:
            self._pending_labels = dict(labels)
            updated = True
        if self._acct is not None and self._acct.job_id == job_id:
            changed = self._acct
            previous = dict(changed.labels)
            changed.labels = dict(labels)
            updated = True
        return updated, changed, previous

    def _save_label_record(self, changed: PrintAccounting | None,
                           previous: dict | None) -> None:
        if changed is None:
            return
        if not self._save_accounting_sync(force=True, acct=changed):
            changed.labels = previous or {}
            raise PrintFinishingError("Could not save the print's labels; try again in a moment.")

    def _apply_print_labels_now(self, job_id: str, labels: dict) -> bool:
        updated, changed, previous = self._set_labels_in_memory(job_id, labels)
        self._save_label_record(changed, previous)
        return updated

    def _resume_saved_accounting(
            self, filename: str) -> tuple[bool, PrintAccounting | None]:
        """Load and install the stored running print. Returns (resumed, saved):
        `saved` is the stored print (None when there is none); `resumed` is
        False when it is a different file and ended while Spooler was stopped.

        Reading and installing happen under the print-fields actor, so an edit
        that lands after a restart but before the first status poll is never
        replaced by the stale copy the poll read (#292)."""
        with state.print_fields_lock:
            saved = load_active(self.id)
            if saved is None:
                return False, None
            if get_history_entry(saved.print_id) is not None:
                # The print already finished (the append landed, the clear did
                # not): never resume a new print onto its id.
                clear_active(self.id, saved.print_id)
                return False, None
            if not saved.filename or not filename or saved.filename == filename:
                self._acct = saved
                self._current_print_owner = saved.owner
                self._current_print_via = saved.via
                self._print_start_time = saved.started_at
                return True, saved
            return False, saved

    async def _capture_start_spool(self, acct: PrintAccounting) -> None:
        """Remember which spool Spoolman has at this printer when the print starts,
        so the deduction still has a target if Spoolman is down at the end."""
        loop = asyncio.get_running_loop()
        density = await loop.run_in_executor(None, get_spool_density, self.id)
        if self._acct is acct:
            # Parts booked during the print are weighed with this (#142),
            # not with what the previous print's spool left behind.
            self.filament_density = density
        info = last_spool_info(self.id)
        if info.get("status") == "found" and self._acct is acct:
            acct.start_spool = info.get("spool_id")
            await self._flush_accounting(force=True)

    async def _queue_print_ended(self, cur_status: int | None,
                                 acct: PrintAccounting | None = None) -> None:
        """Tell the print queue the print here is over, via the bus. Awaited
        (publish_now): the queue must be updated before the history entry
        goes out — the browsers reload the queue when it arrives, and must
        see the already-closed job (the awaited dispatch mode).

        `acct` lets the orphan path (the print ended while Spooler was down)
        carry the saved accounting's ids; it has no live one."""
        end_state = "complete" if cur_status == 9 else ("error" if cur_status == 14 else "cancelled")
        reason = self.state_reason
        message = reason["message"] if reason and reason["kind"] == "error" and reason.get("message") else None
        await state.publish_now("print_ended", printer_id=self.id,
                                data={"end_state": end_state, "error": message,
                                      **self._print_ids(acct)})

    async def _write_finished_entry(self, entry: dict, deductions: list) -> bool:
        """Persist a finished print and its ledger rows as one write, then
        announce it. The ``print_record_changed`` event names the job that
        started it, so the queue can link its job to the row that now exists.
        False when the write failed (the caller retries on the next poll)."""
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, append_history, entry, deductions)
            stored = await loop.run_in_executor(None, get_history_entry, entry["id"])
        except (OSError, sqlite3.Error) as e:
            log.error(f"[Printer {self.name}] Could not record the finished print: "
                      f"{type(e).__name__}: {e}")
            return False
        if any(e.get("status") == "pending" for e in deductions):
            ledger.kick()
        if stored is None:
            log.warning(f"[Printer {self.name}] History entry for this print was not kept "
                        "(the history is full with newer prints); its deductions were still recorded")
            return True
        try:
            await state.publish_now("print_record_changed", printer_id=self.id,
                                    data={"print_id": entry["id"],
                                          "job_id": entry.get("queue_job_id")})
            await state.broadcast_to_browsers({"type": "history_entry", "entry": stored})
        except Exception as e:
            log.error(f"[Printer {self.name}] Could not announce the finished print: "
                      f"{type(e).__name__}: {e}")
        return True

    async def _complete_finished_write(self, pending: dict) -> None:
        entry = pending["entry"]
        service.add_print_time(self.id, pending["print_time"])
        self._announce_service_due()
        label = {"complete": "Completed", "error": "Error"}.get(pending["end_state"], "Cancelled")
        log.info(f"[History] {label}: {entry['filename']} – {pending['filament_mm']:.0f}mm / "
                 f"{pending['filament_g']}g (density {pending['density']} g/cm³)")
        asyncio.create_task(self._finish_print_extras(entry["id"]))
        await self._wait_accounting_saves()
        await asyncio.to_thread(clear_active, self.id, entry["id"])
        self._pending_finish = None
        self._acct = None
        self._current_print_owner = None
        self._current_print_via = None
        self._max_total_layer = 0
        self._max_current_layer = 0
        await asyncio.to_thread(state.clear_print_finishing, entry["id"])

    async def _retry_pending_finish(self) -> bool:
        pending = self._pending_finish
        if pending is None:
            return True
        if not await self._write_finished_entry(pending["entry"], pending["deductions"]):
            return False
        await self._complete_finished_write(pending)
        return True

    async def _flush_orphaned_accounting(self, saved: PrintAccounting, end_state: str,
                                         print_time: float = 0) -> None:
        """Spooler was down when a print ended. Write the history entry it never
        got (from what was saved, marked as last-seen) and deduct what it used.

        `end_state` is what the printer shows now for that print ("complete",
        "error" or "cancelled"); `print_time` is only passed when the printer
        still reports that print's own figure."""
        final_labels = await asyncio.to_thread(begin_finish_from_store, saved)
        try:
            per = saved.finish()
            filament_mm = saved.total_mm()
            loop = asyncio.get_running_loop()
            density = await loop.run_in_executor(None, get_spool_density, self.id)
            used, deductions = await self._deductions(
                saved, per, density,
                note="The print ended while Spooler was not running; this is the amount seen before it stopped.")
            entry: dict | None = None
            if saved.filename or filament_mm > 0:
                filament_g = filament_mm_to_grams(filament_mm, density)
                reason = self.state_reason
                # The printer's own duration plus the saved start is the closest we
                # get to when it ended; without it, the moment Spooler noticed.
                ended_at = (saved.started_at + print_time
                            if saved.started_at and print_time > 0 else time.time())
                entry = {
                    "id":           saved.print_id,
                    "timestamp":    time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ended_at)),
                    "printer_id":   self.id,
                    "printer_name": self.name,
                    "filename":     saved.filename,
                    "filament_mm":  round(filament_mm, 1),
                    "filament_g":   filament_g,
                    "print_time_s": int(print_time),
                    "completed":    end_state == "complete",
                    "end_state":    end_state,
                    "stop_reason":  reason["category"] if reason else None,
                    "error_code":   reason["code"] if reason and reason["kind"] == "error" and reason.get("code") else None,
                    "error_message": reason["message"] if reason and reason["kind"] == "error" and reason.get("message") else None,
                    "initiated_by": reason["initiated_by"] if reason else None,
                    "owner":        saved.owner,
                    "via":          saved.via,
                    "started_by":   saved.started_by,
                    "queue_job_id": saved.job_id,
                    "pauses":       [],
                    # These figures are the last ones Spooler saw, not a final
                    # measurement; the pages mark the entry so it reads as such.
                    "recovered":    True,
                    "estimated_time_s": gcode.planned_time_s(self._file_meta(saved.filename)),
                    "started_at":   (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(saved.started_at))
                                     if saved.started_at else None),
                }
                info = last_spool_info(self.id)
                if info.get("material"):
                    entry["material"] = info["material"]
                if info.get("vendor"):
                    entry["vendor"] = info["vendor"]
                # A crash between the append and clear_active() leaves this entry in
                # place; the retry must not append the same print twice. Its
                # deductions may still be missing, so they are attached to it.
                existing = await asyncio.to_thread(get_history_entry, saved.print_id)
                if existing is None:
                    # The queue's planned labels were on the saved record at its start.
                    entry.update(final_labels)
                    if used:
                        entry["spools"] = used
                    if not await self._write_finished_entry(entry, deductions):
                        return
                elif used or deductions:
                    attached = await loop.run_in_executor(
                        None, attach_deductions, entry["id"], used, deductions)
                    if not attached:
                        log.warning(f"[Printer {self.name}] History entry for this print is gone; "
                                    "its filament deduction was still recorded")
                    await state.publish_now("print_record_changed", printer_id=self.id,
                                            data={"print_id": entry["id"],
                                                  "job_id": entry.get("queue_job_id")})
                if print_time > 0:
                    # It was still a print: count it toward the maintenance intervals.
                    service.add_print_time(self.id, print_time)
                    self._announce_service_due()
            await asyncio.to_thread(clear_active, self.id, saved.print_id)
            log.info(f"[Printer {self.name}] A print ended while Spooler was stopped; recorded its last known filament use")
        finally:
            await asyncio.to_thread(state.clear_print_finishing, saved.print_id)

    async def _deductions(self, acct: PrintAccounting, per: dict, density: float,
                          note: str | None = None) -> tuple[list, list]:
        """Work out what a print used, without writing anything: returns the
        spools list for its history entry and the ledger rows that belong to it.
        The caller writes both in one transaction (persistence.attach_deductions
        or append_history), so a print cannot land without its deduction."""
        if not is_enabled("spoolman"):
            return [], []
        info = last_spool_info(self.id)
        status = info.get("status")
        tray_printer = self._has_trays()
        used = []
        rows = []
        self._publish_parts(acct)
        part_g = acct.part_grams_by_spool()
        for key, total_mm in per.items():
            # What partial deductions booked during the print is already in
            # the ledger; the final entry books only the rest.
            mm = total_mm - acct.booked_mm(key)
            grams = filament_mm_to_grams(mm, density) if mm > 0 else 0
            if grams <= 0:
                continue
            spool_id, st, reason = key, "pending", None
            if key is None:
                if tray_printer:
                    st, reason = "discarded", "No spool is linked to the slot that was feeding"
                else:
                    spool_id = info.get("spool_id") if status == "found" else acct.start_spool
                    if spool_id is None and status == "none":
                        st, reason = "discarded", "No spool is assigned to this printer in Spoolman"
            rows.append((spool_id, grams, mm, st, reason))
            if spool_id is not None and st == "pending":
                used.append({"id": spool_id, "g": round(grams + part_g.pop(spool_id, 0), 1)})
        used += [{"id": spool, "g": round(g, 1)} for spool, g in part_g.items()]
        entries = [
            ledger.new_entry(acct.print_id, self.id, spool_id, grams, mm, job_id=acct.job_id,
                             status=st, reason=reason, location=self.name, note=note)
            for spool_id, grams, mm, st, reason in rows
        ]
        for spool_id, grams, mm, st, _reason in rows:
            log.info(f"[Ledger] {self.name}: {mm:.0f} mm / {grams} g -> "
                  f"{('spool ' + str(spool_id)) if spool_id is not None else 'unknown spool'} ({st})")
        return used, entries

    async def request_file_list(self) -> bool:
        from printers.protocol import CMD_LIST_FILES
        return await self.send_cmd(CMD_LIST_FILES, {"Url": "/", "IsDir": True})

    async def start_print_file(self, filename: str, print_opts: dict | None = None) -> bool:
        from printers.protocol import CMD_START
        return await self.send_cmd(CMD_START, {"Filename": filename})

    async def set_light(self, on: bool) -> bool:
        """Switch the printer's light. Only meaningful where supports_light."""
        return False

    def _light_state(self) -> bool | None:
        ls = self.status.get("LightStatus")
        if isinstance(ls, dict) and "SecondLight" in ls:
            return bool(ls["SecondLight"])
        return None

    async def _auto_light(self, on: bool) -> None:
        """Apply the auto-light option. Never raises: the light is a
        convenience and must not disturb print tracking."""
        if not (self.auto_light and self.supports_light and self.connected):
            return
        if self._light_state() is on:
            return
        try:
            await self.set_light(on)
        except Exception as e:
            log.warning(f"[Printer {self.name}] Auto light {'on' if on else 'off'} failed: {type(e).__name__}")

    async def _finish_print_extras(self, entry_id: str | None) -> None:
        """After a print ends: the end picture first (the light must still be
        on for it), then the light."""
        try:
            if entry_id:
                await self._save_print_picture(entry_id)
        finally:
            await self._auto_light(False)   # inline on purpose: sequenced after the end picture, not a channel call

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        """Send a file already on disk to the printer's storage, optionally
        starting the print. Returns True on success; raises
        uploads.UploadError with a readable message on failure."""
        from uploads import UploadError
        raise UploadError(self.upload_unsupported_reason)

    # ── Internal helpers ───────────────────────────────────────────────────────

    async def _camera_picture(self, max_age_s: float = 20.0, force: bool = False) -> bytes | None:
        """One JPEG from the camera, or None (no camera, offline, timeout).
        A picture taken in the last few seconds is reused, so the end-of-print
        picture and a notification about the same moment cost one grab --
        unless force skips that reuse, for a caller that specifically wants a
        fresh frame instead of whatever (possibly stale) one is cached."""
        if not self.camera_url or not self.connected:
            return None
        if not force:
            cached = getattr(self, "_picture_cache", None)
            if cached and time.monotonic() - cached[0] < max_age_s:
                return cached[1]
        jpeg = await asyncio.get_running_loop().run_in_executor(None, grab_jpeg, self.camera_url)
        if jpeg:
            self._picture_cache = (time.monotonic(), jpeg)
        return jpeg

    async def picture_with_light(self, settle_s: float = LIGHT_SETTLE_S) -> bytes | None:
        """A fresh camera picture for someone who asked for one: if the light
        is off, it is switched on for the picture and off again afterwards.
        A light that was already on is left alone."""
        if not self.camera_url or not self.connected:
            return None
        we_turned_it_on = False
        try:
            if self.supports_light and self._light_state() is False:
                we_turned_it_on = True
                try:
                    await self.set_light(True)
                    await asyncio.sleep(settle_s)     # let the camera adjust to the light
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light on for the picture: {type(e).__name__}")
            return await self._camera_picture(force=we_turned_it_on, max_age_s=5)
        finally:
            if we_turned_it_on:
                try:
                    await self.set_light(False)
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light back off after the picture: {type(e).__name__}")

    async def _save_print_picture(self, entry_id: str) -> None:
        """Keep a picture of the finished print with its history entry. Runs
        beside, never inside, history writing and filament deduction.

        Waits a few seconds first: the instant a print is reported done, the
        printer is usually still mid-way through its own end-of-print routine
        (parking/homing the toolhead, lowering the bed), so a picture taken
        right away often shows the toolhead blocking the model rather than the
        finished print. force=True on the grab skips reusing whatever picture
        a "print complete" notification may have already cached a moment ago
        for that exact same too-early instant.

        Turns the light on first if it's off -- regardless of the auto-light
        option, since a dark picture is useless either way -- and turns it
        back off itself afterward if auto-light wouldn't otherwise do that
        (auto-light is off, or this printer doesn't normally manage the light
        at print end at all)."""
        we_tried_the_light = False
        try:
            if not is_enabled("print_snapshot") or not is_enabled("camera"):
                return
            await asyncio.sleep(PRINT_PICTURE_DELAY_S)
            if self.supports_light and self.connected and self._light_state() is False:
                we_tried_the_light = True
                try:
                    await self.set_light(True)
                except Exception as e:
                    # the command may still have reached the printer (a timeout
                    # raises after the wire) — the finally's light-off must run
                    log.warning(f"[Printer {self.name}] Could not turn the light on for the picture: {type(e).__name__}")
            jpeg = await self._camera_picture(force=True)
            if not jpeg:
                return
            loop = asyncio.get_running_loop()
            if await loop.run_in_executor(None, save_snapshot, entry_id, jpeg) and \
               await loop.run_in_executor(None, update_history_entry, entry_id, {"snapshot": True}):
                await state.broadcast_to_browsers(
                    {"type": "history_snapshot", "id": entry_id, "printer_id": self.id})
            else:
                from persistence import delete_snapshots
                delete_snapshots([entry_id])   # entry vanished meanwhile
        except Exception as e:
            log.warning(f"[Printer {self.name}] Print picture skipped: {type(e).__name__}")
        finally:
            if we_tried_the_light:
                try:
                    await self.set_light(False)
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light back off after the picture: {type(e).__name__}")

    def _announce_service_due(self) -> None:
        """After a print has been added to the history: tell about service reminders that came due."""
        try:
            if not is_enabled("service_log"):
                return
            for t in service.take_due(self.id):
                state.publish("service_due", printer_id=self.id, printer=self.to_dict(),
                              data={"task": t["name"], "since": t["since"],
                                    "unit": t["unit"], "interval": t["interval"]})
        except Exception as e:
            log.warning(f"[Printer {self.name}] Service reminder skipped: {type(e).__name__}")

    def _print_ids(self, acct: PrintAccounting | None = None) -> dict:
        """The running print's identity, for the lifecycle payloads."""
        if acct is None:
            acct = self._acct
        return {"print_id": acct.print_id if acct is not None else None,
                "job_id": acct.job_id if acct is not None else None}

    def _notify_reason(self, reason: dict) -> None:
        """A new pause/error reason was just recorded: publish it, with the
        cause as facts. Pauses started from Spooler itself aren't news."""
        kind, cat = reason["kind"], reason.get("category")
        if kind == "pause" and reason.get("initiated_by") == "spooler":
            return
        if cat == "filament_runout" and kind in ("pause", "error"):
            state.publish("filament_runout", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "high", **self._print_ids()})
        elif kind == "error":
            state.publish("print_error", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "urgent", **self._print_ids()})
        elif kind == "pause":
            state.publish("print_paused", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "high", **self._print_ids()})

    def _track_connection_for_notifications(self) -> None:
        """Delayed 'printer offline' and 'printer back online' notices."""
        if self.connected:
            task = getattr(self, "_offline_task", None)
            if task is not None:
                task.cancel()
                self._offline_task = None
            if getattr(self, "_offline_notified", False):
                self._offline_notified = False
                state.publish("printer_online", printer_id=self.id, printer=self.to_dict())
        elif getattr(self, "_offline_task", None) is None and not getattr(self, "_offline_notified", False):
            try:
                self._offline_task = asyncio.get_running_loop().create_task(self._offline_after_delay())
            except RuntimeError:
                pass

    async def _offline_after_delay(self) -> None:
        minutes = notifylib.event_settings("printer_offline").get("minutes", 5)
        try:
            minutes = max(1.0, float(minutes))
        except (TypeError, ValueError):
            minutes = 5.0
        try:
            await asyncio.sleep(minutes * 60)
        except asyncio.CancelledError:
            return
        self._offline_task = None
        if self.connected:
            return
        if time.monotonic() < getattr(self, "_expected_offline_until", 0.0):
            # Spooler switched the plug off on purpose (auto power-off): the
            # delayed "printer offline" notice would be noise, not news.
            return
        self._offline_notified = True
        state.publish("printer_offline", printer_id=self.id, printer=self.to_dict(), data={"minutes": minutes, "priority": "high"})

    def _check_notifications(self) -> None:
        if not is_enabled("notifications"):
            return
        s = load_notif_settings()
        wanted = notifylib.key_wanted
        ns = self._notif_state
        pi = self._decoded_printinfo()
        status      = pi.get("Status", 0)
        nozzle      = self.status.get("TempOfNozzle") or self.status.get("NozzleTemp") or 0
        layer       = pi.get("CurrentLayer", 0)
        is_idle     = status == 0
        is_printing = status in PRINTING_STATUSES or status == 6
        is_done     = status in (9, 8)

        # CC2 typically goes 3→0 on completion (no 9/8 reported).
        # Fire "finished" on any transition away from an active print state.
        # A print that was running stays "in a print" through busy statuses at its
        # end (a CC2 shows 'busy' for a moment while it retracts/cools), so the
        # status just before the end isn't what decides.
        if status in PRINTING_STATUSES or status in PAUSED_STATUSES or status == 7:
            ns["in_print"] = True
        _print_ended = (is_done or is_idle) and ns.get("in_print", False)
        if is_done or is_idle:
            ns["in_print"] = False
        if _print_ended and wanted("finished"):
            fname = pi.get("Filename", "")
            if status == 8:
                # Who stopped it decides whether auto power-off arms: a cancel
                # Spooler sent is a deliberate action, not a finished print.
                recent_cmd = (self._last_spooler_cmd_at is not None
                              and time.time() - self._last_spooler_cmd_at <= 15)
                state.publish("print_cancelled", printer_id=self.id, printer=self.to_dict(),
                              data={"filename": fname,
                                    "initiated_by": "spooler" if recent_cmd else "printer",
                                    **self._print_ids()})
            else:
                state.publish("print_complete", printer_id=self.id, printer=self.to_dict(),
                              data={"filename": fname, **self._print_ids()})

        # Idle for the hot-nozzle warning: no print, the machine itself idle too,
        # and that for a while (a print starting passes through "no print").
        idle_now = is_idle and self._machine_idle()
        if not idle_now:
            ns["idle_since"] = None
        elif ns.get("idle_since") is None:
            ns["idle_since"] = time.time()
        settled = idle_now and time.time() - ns["idle_since"] >= HOT_IDLE_SETTLE_S
        if is_idle and wanted("nozzle_idle"):
            thr = s.get("nozzle_idle", {}).get("threshold", 50)
            ended_at = ns.get("print_ended_at") or 0
            just_ended = time.time() - ended_at < HOT_IDLE_AFTER_PRINT_END_S
            if nozzle > thr and not ns["nozzle_idle_fired"] and not just_ended and settled:
                state.publish("nozzle_hot_idle", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle})
                ns["nozzle_idle_fired"] = True
            elif nozzle <= thr - 5:          # a few degrees of margin so a reading hovering at the limit can't repeat it
                ns["nozzle_idle_fired"] = False
        elif is_printing or nozzle <= s.get("nozzle_idle", {}).get("threshold", 50) - 5:
            # Re-arm only when a print starts or the nozzle has cooled: a status that
            # flickers away from idle for a moment (preparing, busy) must not repeat the warning.
            ns["nozzle_idle_fired"] = False

        # Nozzle cooled: its own block and threshold. Armed hot while idle,
        # fires exactly once on the crossing below. The flag survives a print
        # that starts while hot — the whole hot stretch ends with one cooled
        # event. The physical dependency is deliberate: without it, every cold
        # printer would announce "cooled down" at boot.
        if wanted("nozzle_cooled"):
            cthr = s.get("nozzle_cooled", {}).get("threshold", 50)
            if nozzle > cthr + 5:
                # Meaningfully hot: a fresh crossing may fire. Inside the band
                # (threshold < temp <= threshold + 5) a crossing stays spent —
                # the bed hovered at 30.0/30.5 and double-fired live.
                ns["nozzle_hot_seen"] = True
                ns["nozzle_cool_latched"] = False
            elif nozzle > cthr:
                ns["nozzle_hot_seen"] = True
            elif is_idle and nozzle <= cthr and ns.get("nozzle_hot_seen") and not ns.get("nozzle_cool_latched"):
                # Fires AT the threshold the user set — a crossing event, not
                # a sustained-state warning. The latch + band handle the
                # hover; the hot-idle warning above keeps its own margins
                # (repeating a warning while hovering is its failure mode,
                # missing a crossing is not).
                state.publish("nozzle_cooled", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle})
                ns["nozzle_hot_seen"] = False
                ns["nozzle_cool_latched"] = True
            elif not is_printing and nozzle <= cthr:
                # A cold crossing off-idle (preparing, busy) isn't news either.
                ns["nozzle_hot_seen"] = False

        # Bed cooled: the bed cools far slower than the nozzle and holds the
        # part — its own threshold block, armed hot in any state, fired once
        # below threshold - 5 once the printer is no longer printing.
        bed = self.status.get("TempOfHotbed") or self.status.get("BedTemp") or 0
        if wanted("bed_cooled"):
            bthr = s.get("bed_cooled", {}).get("threshold", 40)
            if bed > bthr + 5:
                ns["bed_hot_seen"] = True
                ns["bed_cool_latched"] = False
            elif bed > bthr:
                ns["bed_hot_seen"] = True
            elif bed <= bthr and ns.get("bed_hot_seen") and not ns.get("bed_cool_latched") \
                    and not is_printing and status not in PAUSED_STATUSES:
                state.publish("bed_cooled", printer_id=self.id, printer=self.to_dict(), data={"temp": bed})
                ns["bed_hot_seen"] = False
                ns["bed_cool_latched"] = True

        # Once per print: a busy or paused status in between, or a layer reading that
        # dips, must not announce the same layer again. The flag resets when the print ends.
        if not ns.get("in_print"):
            ns["layer_fired"] = False
            ns["layer_seen"] = None
        elif is_printing and wanted("layer"):
            target = s.get("layer", {}).get("layer", 1)
            if layer >= target and not ns["layer_fired"]:
                # Spooler started in the middle of a print that is already past the layer: too late to announce it.
                if ns["layer_seen"] is not None or layer <= target:
                    state.publish("layer_reached", printer_id=self.id, printer=self.to_dict(), data={"layer": layer, "target": target})
                ns["layer_fired"] = True
            ns["layer_seen"] = layer

        if is_printing and wanted("nozzle_printing"):
            thr = s.get("nozzle_printing", {}).get("threshold", 260)
            if nozzle > thr and not ns["nozzle_hot_fired"]:
                state.publish("nozzle_overheat", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle, "priority": "high"})
                ns["nozzle_hot_fired"] = True
            elif nozzle <= thr:
                ns["nozzle_hot_fired"] = False
        elif not is_printing:
            ns["nozzle_hot_fired"] = False

        ns["last_status"] = status

    @property
    def firmware_version(self) -> str | None:
        """The printer's firmware/software version as it reports it, if it does."""
        v = (self.attrs or {}).get("FirmwareVersion")
        return str(v) if v else None

    def _note_firmware(self) -> None:
        """Log (and optionally notify about) the first time a firmware version
        is seen on this printer, and whenever it changes -- the moment things
        typically break. Safe to call on every update."""
        version = self.firmware_version
        if not version or version == getattr(self, "_fw_noted", None):
            return
        self._fw_noted = version
        previous = firmware.last_seen(self.id)
        if previous == version:
            return
        try:
            firmware.remember(self.id, version)
        except OSError:
            pass
        tested = firmware.is_tested(self.printer_type, version)
        verdict = "" if tested else " It has not been tested with this version of Spooler." if tested is False else ""
        if previous is None:
            log.info(f"[Printer {self.name}] Firmware {version}.{verdict}")
            return
        log.info(f"[Printer {self.name}] Firmware changed: {previous} -> {version}.{verdict}")
        state.publish("firmware_changed", printer_id=self.id, printer=self.to_dict(),
                      data={"from": previous, "to": version, "tested": tested})

    def _mark_seen(self) -> None:
        """Record that the printer itself just said something (a message
        received, a poll that succeeded)."""
        self.last_seen = time.time()

    async def _broadcast_state(self) -> None:
        # last_seen is NOT touched here: this runs for browser-side reasons too
        # (a renamed printer, a disconnect notice) that say nothing about the
        # printer. Protocols call _mark_seen() where they actually hear from it.
        self._check_notifications()
        self._track_connection_for_notifications()
        d = self.to_dict()
        forensics.note_status(self.id, d)
        state.publish("status_update", printer_id=self.id, printer=d)
        await state.broadcast_to_browsers({
            "type":    "printer_update",
            "printer": d,
        })

    def _finish_current_pause(self) -> None:
        """Close out the most recent still-open pause segment (resume, or the
        print ending while still paused)."""
        for p in reversed(self._current_print_pauses):
            if p["until"] is None:
                now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
                p["until"] = now_iso
                try:
                    started = time.mktime(time.strptime(p["since"], "%Y-%m-%dT%H:%M:%S"))
                    ended   = time.mktime(time.strptime(now_iso, "%Y-%m-%dT%H:%M:%S"))
                    p["duration_s"] = int(ended - started)
                except Exception:
                    p["duration_s"] = None
                break

    def _update_state_reason(self, display_state: str) -> None:
        """Set/clear self.state_reason as the printer enters or leaves a
        pause/stop/error state. Set once on first entry into a given kind
        (pausing->paused keeps the same reason, doesn't reset "since"),
        cleared only on resuming to "printing" — NOT on returning to "idle",
        since the whole point is that the last reason stays visible until the
        next print actually starts (see _check_print_transition's "start"
        branch for that reset)."""
        kind = _KIND_BY_DISPLAY_STATE.get(display_state)
        was_pause = self.state_reason is not None and self.state_reason["kind"] == "pause"

        if kind is None:
            # "preparing" after a pause is the printer reheating or levelling to carry on.
            if display_state in ("printing", "preparing") and was_pause:
                self._finish_current_pause()
                self.state_reason = None
            return

        if self.state_reason is None or self.state_reason["kind"] != kind:
            hint = self._protocol_reason_hint() or {}
            if self._last_spooler_cmd_at is not None and time.time() - self._last_spooler_cmd_at <= 15:
                initiated_by = "spooler"
            elif hint.get("message") or hint.get("code"):
                initiated_by = "printer"
            elif kind == "pause" and self._pause_matches_the_file():
                initiated_by = "gcode"
            else:
                initiated_by = "unknown"
            message = hint.get("message") or ""
            action = hint.get("action") or ""
            if (kind == "pause" and not message and not action
                    and initiated_by not in ("spooler", "gcode")):
                action = "Check the printer's display for the reason."
            self.state_reason = {
                "kind":         kind,
                "initiated_by": initiated_by,
                "code":         str(hint["code"]) if hint.get("code") not in (None, "") else "",
                "category":     hint.get("category") or "unknown",
                "message":      message,
                "action":       action,
                "raw":          hint.get("raw") or {},
                "since":        time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._notify_reason(self.state_reason)
            if kind == "pause":
                if initiated_by == "unknown" and forensics.captures_enabled():
                    try:
                        cfields = dict(self.diagnostic_capture_fields("pause_unknown"))
                        cfields["recent_status"] = forensics.recent_status(self.id)
                        forensics.capture("pause_unknown", cfields, printer_id=self.id,
                                          printer_type=self.printer_type,
                                          firmware_version=self.firmware_version,
                                          print_id=self.forensic_print_id())
                    except Exception:
                        pass
                self._current_print_pauses.append({
                    "since":        self.state_reason["since"],
                    "until":        None,
                    "duration_s":   None,
                    "initiated_by": initiated_by,
                    "category":     self.state_reason["category"],
                })
        elif (kind == "pause" and self.state_reason.get("initiated_by") == "unknown"
              and self._pause_matches_the_file()):
            # The frame that first says "pausing" still reports the layer it is
            # leaving; once the planned layer arrives, the exact match lands.
            # Upgrade only — a Spooler/printer attribution is never replaced.
            self.state_reason["initiated_by"] = "gcode"
            for p in reversed(self._current_print_pauses):
                if p["until"] is None:
                    p["initiated_by"] = "gcode"
                    break

    def _check_standalone_fault(self, display_state: str) -> None:
        """A fault code can appear while the printer is doing something that
        isn't part of any print at all -- a manual bed levelling or
        calibration run, say -- so classify_display_state's kind mapping
        (which only covers print-related states) never notices it and
        _update_state_reason never fires. This fills that gap: it only looks
        when display_state isn't already a print-flow state, notifies once
        per new code (not on every poll while it's still the same one), and
        clears itself once the printer is idle again with nothing reported."""
        if display_state in ("printing", "pausing", "paused", "stopping", "cancelled", "error"):
            return
        hint = self._protocol_reason_hint() or {}
        code = str(hint["code"]) if hint.get("code") not in (None, "") else ""
        if not code:
            self.standalone_fault = None
            return
        if self.standalone_fault is not None and self.standalone_fault.get("code") == code:
            return
        self.standalone_fault = {
            "code":     code,
            "category": hint.get("category") or "unknown",
            "message":  hint.get("message") or "",
            "action":   hint.get("action") or "",
            "since":    time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        state.publish("printer_fault", printer_id=self.id, printer=self.to_dict(),
                      data={"reason": self.standalone_fault, "priority": "high"})

    async def _check_print_transition(self) -> None:
        if self._pending_finish is not None and not await self._retry_pending_finish():
            return
        pi = self._decoded_printinfo()
        cur_status = pi.get("Status")
        # A CC1 starting a print with auto-leveling reports "no print" (0) for a
        # moment between leveling and homing, while its machine mode (CurrentStatus)
        # is still busy. That is not the end of the print (it once logged a
        # cancelled print, stopped the queue job and switched the light off): skip
        # the sample and keep the status from before, so the next one isn't taken
        # for a new start either. A real stop sets the machine idle as well.
        if (cur_status == 0 and self._last_print_status in ACTIVE_STATUSES - PRINTING_STATUSES
                and not self._machine_idle()):
            return
        event = classify_print_transition(self._last_print_status, cur_status)

        # Safety net: a print that had been extruding but whose last status was some other
        # "busy" one (preparing, stopping, ...) still ended when the printer goes idle/complete.
        # Also covers a start whose pre-heat was cancelled before anything printed: the start
        # fired (accounting, queue, notifications), so the end must fire too — with a zero
        # total, the "total_mm() > 0" guard alone would leak the open print.
        if (event is None and cur_status in _END_STATUSES and self._acct is not None
                and self._last_print_status in ACTIVE_STATUSES
                and (self._acct.total_mm() > 0 or self._print_start_time is not None)):
            event = "end"

        display_state = classify_display_state(self.connected, cur_status, self._is_busy_between_prints())
        self._update_state_reason(display_state)
        self._check_standalone_fault(display_state)

        extras_started = False
        first_status = self._last_print_status is None
        now_active = cur_status in ACTIVE_STATUSES or cur_status in PAUSED_STATUSES
        saved = (await asyncio.to_thread(load_active, self.id)
                 if first_status and not now_active else None)

        if now_active:
            self._max_total_layer   = max(self._max_total_layer, pi.get("TotalLayer", 0) or 0)
            self._max_current_layer = max(self._max_current_layer, pi.get("CurrentLayer", 0) or 0)

        if first_status and not now_active and saved is not None:
            # Spooler was off while a print ended: don't lose what it used. If the
            # printer still shows that print's final figure, use it rather than
            # the last one we had time to save.
            if cur_status == 9 and pi.get("Filename") == saved.filename:
                saved.observe(pi.get("TotalExtrusion", 0) or 0)
            end_state = "complete" if cur_status == 9 else ("error" if cur_status == 14 else "cancelled")
            print_time = (pi.get("PrintTime", 0) or 0) if pi.get("Filename") == saved.filename else 0
            await self._flush_orphaned_accounting(saved, end_state, print_time)
            await self._queue_print_ended(cur_status, saved)
            asyncio.create_task(self._auto_light(False))      # light-off is machine sequencing (end choreography), not a channel call
        elif first_status and now_active and self._pending_job_id is None and self._pending_owner is None:
            # First thing seen after (re)start is a print in progress: carry on
            # where we left off instead of treating it as a new print. A pending
            # job/owner cannot come from before a restart (it is in memory only),
            # so it is a print the queue just started and that poll saw first.
            resumed, saved = await asyncio.to_thread(
                self._resume_saved_accounting, pi.get("Filename") or "")
            if resumed and saved is not None:
                log.info(f"[Printer {self.name}] Resumed filament accounting for the running print "
                      f"({saved.total_mm():.0f} mm so far)")
            else:
                if saved is not None:
                    # The saved print is a different one: it ended while Spooler was stopped.
                    # Its end was not observed (a new print is already running), so it is
                    # recorded as cancelled — the bucket history uses for "did not complete".
                    await self._flush_orphaned_accounting(saved, "cancelled")
                self._acct = PrintAccounting(current_spool=self._tray_spool(), filename=pi.get("Filename", ""),
                                             started_at=None)
                self._print_start_time = None
                await self._flush_accounting(force=True)
            event = None      # not a new print: no "started" notice, light or history reset

        if event == "start":
            self.state_reason = None
            self._current_print_pauses = []
            self._current_print_owner = self._pending_owner
            self._pending_owner = None
            self._current_print_via = self._pending_via
            self._pending_via = None
            job_id = self._pending_job_id
            self._pending_job_id = None
            # Labels belong to the job: a direct print (no job) must never pick
            # up a queued handoff left behind by a start that did not happen.
            labels = dict(self._pending_labels) if job_id is not None and self._pending_labels else {}
            self._pending_labels = None
            started_by, self._pending_started_by = self._pending_started_by, None
            leveling, self._pending_leveling = self._pending_leveling, None
            self._print_start_time = time.time()
            self._max_total_layer   = pi.get("TotalLayer", 0) or 0
            self._max_current_layer = pi.get("CurrentLayer", 0) or 0
            # A genuinely new print: per-print bookkeeping that survived on the
            # adapter must not leak into the fresh accounting. A print whose
            # pre-heat phase is cancelled never reaches a state:"printing"
            # transition, so adapters whose counters reset there would otherwise
            # debit the previous print's figure to this one.
            self._reset_per_print_extrusion()
            self._eta_shadow, self._eta_file = None, None     # a new print measures its own pace
            # The accounting (and its print id) exists before the event, so both
            # carry the same identity the history entry will use.
            acct = PrintAccounting(current_spool=self._tray_spool(), filename=pi.get("Filename", ""),
                                   started_at=self._print_start_time, job_id=job_id,
                                   owner=self._current_print_owner, labels=labels,
                                   started_by=started_by, via=self._current_print_via)
            self._acct = acct
            state.publish("print_started", printer_id=self.id, printer=self.to_dict(),
                          data={"filename": pi.get("Filename") or "",
                                "print_id": acct.print_id, "job_id": job_id,
                                # What the start asked for: True/False, or None for a
                                # print started on the printer or from a slicer.
                                "leveling": leveling})
            await self._flush_accounting(force=True)
            asyncio.create_task(self._capture_start_spool(acct))
        elif self._acct is not None and now_active:
            self._observe_extrusion()
        if event != "end":
            self._note_eta_shadow(pi, now_active, cur_status in PAUSED_STATUSES)

        if event == "end":
            # The hot-idle warning stays silent right after a print: the
            # nozzle is SUPPOSED to be hot then, and the cooled event tells
            # the rest of the story (observed live 2026-11-28: "Nozzle is
            # 224°C while idle" 5 s after print_complete).
            self._notif_state["print_ended_at"] = time.time()
            filament_mm = pi.get("TotalExtrusion", 0) or 0
            filename    = pi.get("Filename", "")
            print_time  = pi.get("PrintTime", 0) or 0
            completed   = cur_status == 9
            # The accounting (and its id) exists before the first await of the
            # end path, so edits know the print is finishing from here on, and
            # its labels are snapshotted under the same lock `prints.edit` uses.
            self._end_eta_shadow(filename, completed, print_time)
            acct = self._acct or PrintAccounting(current_spool=self._tray_spool())
            final_labels = await asyncio.to_thread(begin_finish, acct)
            # The snapshot is taken and edits are refused from here on; detach
            # before any other finish await so no save can recreate this print's
            # running row after it has finished.
            self._acct = None
            try:
                await self._queue_print_ended(cur_status)
                # The print may have ended while still paused (rare — most
                # protocols resume before stopping — but cheap to guard against
                # leaving a pause segment with no "until"). The reason by now may
                # be the stop reason (cancel-while-paused replaces it), so the
                # condition is an OPEN SEGMENT, not the reason's kind.
                if any(p["until"] is None for p in self._current_print_pauses):
                    self._finish_current_pause()
                reason = self.state_reason  # kept as-is on the live printer; only copied into history
                # The accounting knows the true total even if the printer's counter
                # was reset during the print; the history should agree with it.
                # CC2's closing figure for a stopped print can be the estimate for the
                # whole file (129.8 g was booked for a print stopped after two minutes).
                if completed or not self.estimated_filament:
                    acct.observe(filament_mm)
                filament_mm = acct.total_mm()
                # A printer that reports no extrusion counter at all (the CC1 since
                # its autumn-2026 firmware: PrintInfo has no TotalExtrusion) would
                # book every print as 0 g and never debit a spool. Use the slicer's
                # estimate for the file instead, when Spooler has seen the file.
                estimated = False
                if filament_mm <= 0 and filename and "TotalExtrusion" not in pi:
                    est_mm = self._estimated_file_mm(filename, completed)
                    if est_mm > 0:
                        acct.observe(est_mm)
                        filament_mm = acct.total_mm()
                        estimated = True
                # Heating and feeding by hand (loading filament, clearing a clog) looks like a
                # short "print" with some filament, but no file and no print time: not a print.
                if filament_mm > 0 and not filename and not print_time:
                    log.info(f"[Printer {self.name}] Ignored {filament_mm:.0f} mm of filament fed with no print running")
                elif filament_mm > 0 or filename:
                    loop = asyncio.get_running_loop()
                    density    = await loop.run_in_executor(None, get_spool_density, self.id)
                    self.filament_density = density
                    filament_g = filament_mm_to_grams(filament_mm, density)
                    end_state = "complete" if completed else ("error" if cur_status == 14 else "cancelled")
                    # The accounting's id doubles as the history id, so a ledger entry
                    # ("<history id>:<spool>") points straight at its print.
                    entry = {
                        "id":            acct.print_id,
                        "timestamp":    time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "printer_id":   self.id,
                        "printer_name": self.name,
                        "filename":     filename,
                        "filament_mm":  round(filament_mm, 1),
                        "filament_g":   filament_g,
                        "print_time_s": int(print_time),
                        "completed":    completed,
                        "end_state":     end_state,
                        "stop_reason":   reason["category"] if reason else None,
                        "error_code":    reason["code"] if reason and reason["kind"] == "error" and reason["code"] else None,
                        "error_message": reason["message"] if reason and reason["kind"] == "error" and reason["message"] else None,
                        "initiated_by":  reason["initiated_by"] if reason else None,
                        "owner":         self._current_print_owner,
                        "via":           self._current_print_via,
                        "started_by":    acct.started_by,
                        "queue_job_id":  acct.job_id,
                        "pauses":        list(self._current_print_pauses),
                        # The slicer's estimate, against which Stats measures the print (#157).
                        "estimated_time_s": gcode.planned_time_s(self._file_meta(filename)),
                        "started_at":    (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self._print_start_time))
                                          if self._print_start_time else None),
                    }
                    # The queue's planned labels have been on the record since the
                    # start; a job edit during the print replaced them. Nothing is
                    # copied from the job after this write (#240).
                    entry.update(final_labels)
                    if estimated:
                        entry["filament_estimated"] = True
                    if self._max_total_layer > 0:
                        entry["total_layers"]  = self._max_total_layer
                        entry["current_layer"] = max(self._max_current_layer, self._max_total_layer if completed else 0)
                    info = last_spool_info(self.id)
                    if info.get("material"):
                        entry["material"] = info["material"]
                    if info.get("vendor"):
                        entry["vendor"] = info["vendor"]
                    # The filament figures are settled now, so the history row and its
                    # ledger entries are written in one transaction below.
                    per = acct.finish()
                    used, deductions = await self._deductions(acct, per, density)
                    if used:
                        entry["spools"] = used
                    pending_finish = {
                        "entry": entry, "deductions": deductions, "print_time": print_time,
                        "filament_mm": filament_mm, "filament_g": filament_g,
                        "density": density, "end_state": end_state,
                    }
                    if not await self._write_finished_entry(entry, deductions):
                        self._pending_finish = pending_finish
                        self._last_print_status = cur_status
                        return
                    extras_started = True
                    await self._complete_finished_write(pending_finish)
                self._acct = None
                self._current_print_owner = None
                self._current_print_via = None
                self._max_total_layer = 0
                self._max_current_layer = 0
                if not extras_started:
                    await self._wait_accounting_saves()
                    await asyncio.to_thread(clear_active, self.id, acct.print_id)
            finally:
                if self._pending_finish is None:
                    await asyncio.to_thread(state.clear_print_finishing, acct.print_id)

        if event == "end" and not extras_started:
            asyncio.create_task(self._finish_print_extras(None))   # no history entry, still switch the light off

        self._last_print_status = cur_status
