"""Spooler as a Moonraker host for OrcaSlicer (#145), at the HTTP seam.

The answers follow what Orca parses (MoonrakerPrinterAgent.cpp, Moonraker.cpp
and its scripts/test_moonraker_lane_data.py), not our idea of Moonraker.
"""

import json

import pytest

import api_tokens
import features
import state
from test_slicer_upload import call


class Printer:
    """A printer as the core shows it, not a CC1 or a CC2 (#183 drivers as plugins)."""

    def __init__(self, pid="p1", canvas=None, spools=None, upload=True, state="idle"):
        self.id, self.name, self.printer_type = pid, f"Printer {pid}", "plugin-made"
        self._canvas, self._spools, self._upload, self._state = canvas, spools or {}, upload, state
        self.connected = True
        self.supports_upload = upload
        # the connection fields every printer has (diagnostics redact them in error reports)
        self.ip, self.access_code, self.mainboard_id, self.attrs = "192.0.2.10", None, None, {}
        self.upload_unsupported_reason = "This printer can't receive files from Spooler"
        self.sent, self.started = [], []

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None,
                          leveling=None, via=None):
        self._pending_started_by = started_by
        self._pending_owner, self._pending_job_id, self._pending_via = owner, job_id, via

    def clear_pending_print(self):
        self._pending_started_by = None
        self._pending_owner = self._pending_job_id = self._pending_via = None

    async def upload_file(self, local_path, remote_name, start_after=False):
        self.sent.append((remote_name, start_after, local_path.read_bytes()[:20]))
        return True

    async def start_print_file(self, filename, print_opts=None):
        self.started.append(filename)
        return True

    def to_dict(self):
        caps = ["canvas_records"] if self._canvas is not None else []
        caps += ["upload"] if self._upload else []
        return {"id": self.id, "name": self.name, "printer_type": self.printer_type,
                "connected": True, "state": self._state, "capabilities": caps,
                "supports_upload": self._upload, "canvas": self._canvas, "tray_spools": self._spools}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    api_tokens.reset_failures()
    monkeypatch.setattr(state, "printers", {"p1": Printer("p1"), "p2": Printer("p2")})
    for key in ("file_upload", "job_queue", "slicer_upload"):
        features.set_enabled(key, True)
    yield
    api_tokens.reset_failures()


def _key(scope="upload", printers=("p1",)):
    return api_tokens.create("Orca", scope, printers=list(printers) if printers != "*" else "*")[0]


def test_server_info_answers_orca_with_a_ready_klippy():
    status, body = call("GET", "/server/info", _key())

    assert status == 200
    assert body["result"]["klippy_state"] == "ready"     # Moonraker::upload refuses without it


@pytest.mark.parametrize("printers", ["*", ("p1", "p2")])
def test_a_key_not_bound_to_one_printer_is_refused(printers):
    status, body = call("GET", "/server/info", _key(printers=printers))

    assert status == 400 and "one printer" in body["error"]


def test_a_key_without_a_printer_set_is_refused():
    key = api_tokens.create("Orca", "upload")[0]          # made before keys recorded printers (#273)

    assert call("GET", "/server/info", key)[0] == 400


def test_a_read_key_cannot_use_the_moonraker_host():
    assert call("GET", "/server/info", _key(scope="read"))[0] == 403


def test_a_wrong_key_is_refused_and_counted_toward_the_lockout():
    for _ in range(api_tokens.MAX_FAILURES):
        assert call("GET", "/server/info", "spl_wrong")[0] == 401

    assert call("GET", "/server/info", _key())[0] == 429


# ── filament sync: lane_data ────────────────────────────────────────────────

CANVAS = {"active_tray": 1, "trays": [
    {"id": 0, "status": 1, "material": "PLA", "name": "PLA+", "brand": "ELEGOO",
     "color": "#FFFFFF", "min_temp": 190, "max_temp": 230},
    {"id": 1, "status": 2, "material": "PETG", "name": "PETG", "brand": "ELEGOO",
     "color": "#1A2B3C", "min_temp": 230, "max_temp": 260},
    {"id": 3, "status": 0, "material": None, "name": None, "brand": None,
     "color": None, "min_temp": None, "max_temp": None},
]}
LANES = "/server/database/item?namespace=lane_data"


def test_lane_data_reports_each_slot_as_orca_parses_it(monkeypatch):
    monkeypatch.setitem(state.printers, "p1", Printer("p1", canvas=CANVAS))

    status, body = call("GET", LANES, _key())

    assert status == 200
    assert body == {"result": {"namespace": "lane_data", "value": {
        # "lane" is a 0-based string and temperatures are numbers: a number
        # lane or a string temperature is dropped by Orca's parser
        "lane1": {"lane": "0", "material": "PLA", "color": "#FFFFFF", "nozzle_temp": 230},
        "lane2": {"lane": "1", "material": "PETG", "color": "#1A2B3C", "nozzle_temp": 260},
        "lane4": {"lane": "3", "material": "", "color": ""},        # empty slot: no filament
    }}}


def test_a_linked_spool_fills_in_what_the_slot_does_not_say(monkeypatch):
    canvas = {"active_tray": -1, "trays": [
        {"id": 0, "status": 1, "material": None, "name": None, "brand": None,
         "color": None, "min_temp": None, "max_temp": None}]}
    spools = [{"tray_id": 0, "spool_id": 7, "material": "ASA", "color_hex": "#FF0000", "link_status": "ok"}]
    monkeypatch.setitem(state.printers, "p1", Printer("p1", canvas=canvas, spools=spools))

    lanes = call("GET", LANES, _key())[1]["result"]["value"]

    assert lanes == {"lane1": {"lane": "0", "material": "ASA", "color": "#FF0000", "spool_id": 7}}


def test_a_printer_without_slots_answers_no_lanes():
    status, body = call("GET", LANES, _key())

    assert status == 200 and body["result"]["value"] == {}


# ── upload ──────────────────────────────────────────────────────────────────

import job_queue
from test_slicer_upload import GCODE, _multipart


def _upload(key, print_=False, name="stand.gcode"):
    # the fields Moonraker::upload sends: root, print, file (plateindex only with a plate)
    body, ctype = _multipart({"root": "gcodes", "print": "true" if print_ else "false"}, name, GCODE)
    return call("POST", "/server/files/upload", key, body, ctype)


def test_upload_puts_the_file_in_the_inbox_for_the_keys_printer():
    status, body = _upload(_key())

    assert status == 201
    assert body == {"item": {"path": "stand.gcode", "root": "gcodes"},
                    "print_started": False, "print_queued": False, "action": "create_file"}
    [job] = job_queue.list_jobs()
    assert job["printer_id"] == "p1" and job["inbox"] is True


def test_upload_and_print_queues_the_file_ready_for_the_keys_printer():
    status, body = _upload(_key(), print_=True)

    assert status == 201
    assert body["print_queued"] is True and body["print_started"] is False   # Orca then does not call print/start
    [job] = job_queue.list_jobs()
    assert job["printer_id"] == "p1" and job["inbox"] is False


def _owned_key(scope="upload", name="Home dashboard", owner="sam"):
    return api_tokens.create(name, scope, printers=["p1"], owner=owner)[0]


def test_an_owned_key_queues_as_its_user_and_records_via():
    status, _ = _upload(_owned_key(), print_=True)

    assert status == 201
    [job] = job_queue.list_jobs()
    assert job["owner"] == "sam" and job["via"] == "Home dashboard"


# ── direct: a print.start key sends to the printer ──────────────────────────

import asyncio
import threading

import http_common


@pytest.fixture
def loop():
    """The event loop the printer connections run on, as in the real server."""
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    http_common.set_ws_loop(lp)
    yield lp
    http_common.set_ws_loop(None)
    lp.call_soon_threadsafe(lp.stop)
    t.join(2)


def test_a_direct_upload_sends_the_file_to_the_printer_without_starting(loop):
    status, body = _upload(_key("print.start"))

    assert status == 201
    assert body == {"item": {"path": "stand.gcode", "root": "gcodes"},
                    "print_started": False, "print_queued": False, "action": "create_file"}
    assert state.printers["p1"].sent == [("stand.gcode", False, GCODE[:20])]
    assert job_queue.list_jobs() == []


def test_a_direct_upload_and_print_starts_it_on_the_printer(loop):
    status, body = _upload(_key("print.start"), print_=True)

    assert status == 201 and body["print_started"] is True      # Orca then does not call print/start
    assert state.printers["p1"].sent == [("stand.gcode", True, GCODE[:20])]


def test_a_direct_upload_and_print_keeps_the_keys_owner_and_via(loop):
    status, _ = _upload(_owned_key("print.start"), print_=True)

    assert status == 201
    assert state.printers["p1"]._pending_owner == "sam"
    assert state.printers["p1"]._pending_via == "Home dashboard"


def test_a_direct_upload_and_print_to_a_busy_printer_is_refused(loop, monkeypatch):
    monkeypatch.setitem(state.printers, "p1", Printer("p1", state="printing"))

    status, body = _upload(_key("print.start"), print_=True)

    assert status == 409 and "busy" in body["error"]
    assert state.printers["p1"].sent == []


def test_a_direct_key_for_a_printer_that_cannot_take_files_is_refused(loop, monkeypatch):
    monkeypatch.setitem(state.printers, "p1", Printer("p1", upload=False))

    status, body = _upload(_key("print.start"))

    assert status == 400 and body["error"] == "This printer can't receive files from Spooler"


# ── plugin print-start checks ──────────────────────────────────────────────

def _install_blocking_check(monkeypatch, reason):
    import asyncio
    import textwrap
    import persistence
    from plugins import host as host_mod

    root = persistence.DATA_DIR / "plugins"
    d = root / "checker"
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.toml").write_text(
        'id = "checker"\nname = "Checker"\nversion = "1.0.0"\napi_version = 1\n'
        'entry = "plugin.py"\n[[check]]\nname = "print_start"\n'
        'permission = "print.start"\n')
    (d / "plugin.py").write_text(textwrap.dedent(f"""
        seen = []
        def check(payload):
            seen.append(payload)
            return {{"ok": False, "reason": {reason!r}}}
        def setup(core):
            core.on("check:print_start", check)
    """))
    h = host_mod.PluginHost(root, long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    monkeypatch.setattr(host_mod, "host", h)
    return h


def test_a_direct_upload_and_print_is_blocked_by_a_plugin_check(loop, monkeypatch):
    h = _install_blocking_check(monkeypatch, "No room on the plate")

    status, body = _upload(_key("print.start"), print_=True)

    assert status == 409 and body["error"] == "No room on the plate"
    assert state.printers["p1"].sent == []
    assert h.plugins["checker"].module.seen == [
        {"printer_id": "p1", "source": "upload"}]


def test_a_direct_upload_without_print_is_not_checked(loop, monkeypatch):
    h = _install_blocking_check(monkeypatch, "No room on the plate")

    status, body = _upload(_key("print.start"))

    assert status == 201 and body["print_started"] is False
    assert h.plugins["checker"].module.seen == []


def test_a_direct_start_is_blocked_by_a_plugin_check(loop, monkeypatch):
    h = _install_blocking_check(monkeypatch, "Nozzle is cold")

    status, body = _start(_key("print.start"))

    assert status == 409 and body["error"] == "Nozzle is cold"
    assert state.printers["p1"].started == []
    assert h.plugins["checker"].module.seen == [
        {"printer_id": "p1", "source": "direct"}]


# ── print/start and gcode/script ────────────────────────────────────────────

def _start(key, filename="stand.gcode"):
    raw = json.dumps({"filename": filename}).encode()
    return call("POST", "/printer/print/start", key, raw, "application/json")


def test_a_queue_key_cannot_start_a_print(loop):
    status, _ = _start(_key("upload"))

    assert status == 403
    assert state.printers["p1"].started == []


def test_a_direct_key_starts_a_file_on_its_printer(loop):
    status, body = _start(_key("print.start"))

    assert status == 200 and body == {"result": "ok"}
    assert state.printers["p1"].started == ["stand.gcode"]


def test_a_direct_start_keeps_the_keys_owner_and_via(loop):
    status, body = _start(_owned_key("print.start"))

    assert status == 200 and body == {"result": "ok"}
    assert state.printers["p1"]._pending_owner == "sam"
    assert state.printers["p1"]._pending_via == "Home dashboard"


@pytest.mark.parametrize("scope", ["upload", "print.start"])
def test_gcode_from_the_slicer_is_refused_for_every_key(scope):
    raw = json.dumps({"script": "G28"}).encode()

    status, _ = call("POST", "/printer/gcode/script", _key(scope), raw, "application/json")

    assert status == 403


def test_the_moonraker_host_is_off_with_upload_from_slicer():
    features.set_enabled("slicer_upload", False)

    status, body = call("GET", "/server/info", _key())

    assert status == 403 and body["feature"] == "slicer_upload"


def test_an_empty_slot_is_reported_empty_even_with_a_material(monkeypatch):
    canvas = {"active_tray": -1, "trays": [
        {"id": 2, "status": 0, "material": "PLA", "name": "PLA", "brand": None,
         "color": "#FFFFFF", "min_temp": 190, "max_temp": 230}]}
    monkeypatch.setitem(state.printers, "p1", Printer("p1", canvas=canvas))

    lanes = call("GET", LANES, _key())[1]["result"]["value"]

    assert lanes == {"lane3": {"lane": "2", "material": "", "color": ""}}


def test_a_failed_direct_start_does_not_leave_the_slicer_as_owner(loop, monkeypatch):
    p = state.printers["p1"]

    async def refuse(filename, print_opts=None):
        return False
    monkeypatch.setattr(p, "start_print_file", refuse)

    status, _ = _start(_key("print.start"))

    assert status == 502 and p._pending_owner is None


def test_print_start_names_a_bad_file_name(loop):
    status, body = _start(_key("print.start"), filename="../../etc/passwd")

    assert status == 400 and body["error"] != "Bad request"


# ── review on #287: the owner after a failed send, and the gaps ─────────────

import uploads


def test_a_direct_send_that_raises_does_not_leave_the_slicer_as_owner(loop, monkeypatch):
    p = state.printers["p1"]

    async def broken(local_path, remote_name, start_after=False):
        raise OSError("the printer closed the connection")
    monkeypatch.setattr(p, "upload_file", broken)

    status, _ = _upload(_key("print.start"), print_=True)

    assert status >= 500 and p._pending_owner is None


def test_a_direct_start_that_raises_does_not_leave_the_slicer_as_owner(loop, monkeypatch):
    p = state.printers["p1"]

    async def broken(filename, print_opts=None):
        raise OSError("the printer closed the connection")
    monkeypatch.setattr(p, "start_print_file", broken)

    status, _ = _start(_key("print.start"))

    assert status == 502 and p._pending_owner is None


def test_a_second_upload_while_one_is_in_flight_is_refused(loop):
    with uploads.reserved("p1") as got:
        assert got
        status, body = _upload(_key("print.start"))

    assert status == 409 and "already in progress" in body["error"]
    assert state.printers["p1"].sent == []


def test_a_key_whose_printer_was_removed_is_told_so(monkeypatch):
    key = _key()
    monkeypatch.delitem(state.printers, "p1")

    status, body = call("GET", "/server/info", key)

    assert status == 404 and "no longer exists" in body["error"]



def test_print_start_with_a_body_too_large_is_413(loop):
    raw = json.dumps({"filename": "x" * 70000}).encode()

    status, _ = call("POST", "/printer/print/start", _key("print.start"), raw, "application/json")

    assert status == 413
