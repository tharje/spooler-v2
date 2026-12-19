"""printers/cc2.py — error_code capture and reason surfacing."""

import json

import pytest

import features
import push
from printers.cc2 import CC2Connection


class _FakePayload:
    def __init__(self, data: dict):
        self._raw = json.dumps(data).encode()

    def decode(self):
        return self._raw.decode()


class _FakeMessage:
    def __init__(self, topic: str, data: dict):
        self.topic = topic
        self.payload = _FakePayload(data)


@pytest.fixture
def printer():
    p = CC2Connection("pid1", "10.0.0.5", "Test CC2")
    p.connected = True
    p._mqtt_serial = "SN123"
    p._mqtt_client_id = "cli1"
    p._mqtt_registered = True
    return p


def test_protocol_reason_hint_none_without_error_code(printer):
    assert printer._protocol_reason_hint() is None


def test_protocol_reason_hint_none_when_error_code_is_zero(printer):
    printer._cc2_state["error_code"] = 0
    assert printer._protocol_reason_hint() is None


def test_protocol_reason_hint_surfaces_raw_code_only(printer):
    printer._cc2_state["error_code"] = 42
    printer._cc2_state["machine_status"] = {"sub_status": 2501}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 42
    assert hint["category"] == "unknown"  # never guessed -- not in error_codes.py
    assert hint["message"] == ""
    assert hint["raw"] == {"error_code": 42, "sub_status": 2501}


def test_protocol_reason_hint_resolves_known_error_code(printer):
    printer._cc2_state["error_code"] = 704
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 704
    assert hint["category"] == "leveling"
    assert hint["message"] == "Leveling failed. Please try again."


def test_apply_cc2_status_maps_bed_preheating_sub_status_1906(printer):
    # Verified against Elegoo's own elegoo-link SDK -- 1906 was missing from
    # our sub_status table even though 1405/1096 (also preheating) were there.
    printer._cc2_state["machine_status"] = {"sub_status": 1906}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 15


@pytest.mark.parametrize("sub_status,expected_code", [
    (2801, 1),   # homing
    (2802, 1),   # homing
    (2901, 20),  # auto-leveling
    (2902, 20),  # auto-leveling
])
def test_apply_cc2_status_maps_homing_and_leveling_sub_statuses(printer, sub_status, expected_code):
    printer._cc2_state["machine_status"] = {"sub_status": sub_status}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == expected_code


@pytest.mark.parametrize("mode,pct", [(0, 50), (1, 100), (2, 130), (3, 160)])
def test_apply_cc2_status_reads_speed_from_speed_mode(printer, mode, pct):
    printer._cc2_state["gcode_move"] = {"speed_mode": mode}
    printer._apply_cc2_status()
    assert printer.status["SpeedFactor"] == pct


def test_apply_cc2_status_reads_the_move_speed_in_mm_s(printer):
    # The firmware reports mm/min: 4800 is 80 mm/s, what the printer's display shows.
    printer._cc2_state["gcode_move"] = {"speed_mode": 1, "speed": 4800}
    printer._apply_cc2_status()
    assert printer.status["PrintSpeed"] == 80


def test_apply_cc2_status_has_no_move_speed_when_the_frame_omits_it(printer):
    printer._cc2_state["gcode_move"] = {"speed_mode": 1}
    printer._apply_cc2_status()
    assert printer.status["PrintSpeed"] is None


@pytest.mark.parametrize("sub_status", [2801, 2802, 2901, 2902])
def test_leftover_homing_or_leveling_sub_status_is_idle_when_printer_says_idle(printer, sub_status):
    # Seen live 2026-11-12 after a failed leveling (704): status 1 (idle) with
    # sub_status 2902 left behind kept the card stuck on "Leveling".
    printer._cc2_state["machine_status"] = {"status": 1, "sub_status": sub_status}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 0


def test_leveling_on_its_own_still_shows_while_running(printer):
    printer._cc2_state["machine_status"] = {"status": 5, "sub_status": 2901}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 20


@pytest.mark.parametrize("sub_status", [2901, 2902])
def test_the_canonical_state_says_the_cc2_levels_during_auto_levelling(printer, sub_status):
    # #315/#325: warm-up timing reads "levelling" from the canonical state; the CC2's
    # own auto-levelling sub_status is what makes it true.
    printer.connected = True
    printer._cc2_state["machine_status"] = {"status": 5, "sub_status": sub_status}
    printer._apply_cc2_status()
    assert printer.to_dict()["levelling"] is True
    printer._cc2_state["machine_status"] = {"sub_status": 1045}      # preheating
    printer._apply_cc2_status()
    assert printer.to_dict()["levelling"] is False


@pytest.mark.asyncio
async def test_error_code_captured_from_api_response_poll_path(printer):
    # Simulates the 5s status poller's method 1003 response, which goes
    # through _CC2_STATE_KEYS filtering that would otherwise drop a scalar
    # like error_code entirely.
    msg = _FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1003, "result": {"machine_status": {"sub_status": 0}, "error_code": 7}},
    )
    await printer._handle_mqtt_message(msg)
    assert printer._cc2_state.get("error_code") == 7


@pytest.mark.asyncio
async def test_error_code_captured_from_api_status_push_path(printer):
    msg = _FakeMessage(
        "elegoo/SN123/api_status",
        {"result": {"print_status": {"state": "printing"}, "error_code": 13}},
    )
    await printer._handle_mqtt_message(msg)
    assert printer._cc2_state.get("error_code") == 13


# ── external_device.camera ───────────────────────────────────────────────────

def test_camera_connected_defaults_to_unknown(printer):
    assert printer.camera_connected is None


def test_camera_connected_true_when_reported(printer):
    printer._cc2_state["external_device"] = {"camera": True}
    printer._apply_cc2_status()
    assert printer.camera_connected is True


def test_camera_connected_false_when_reported(printer):
    printer._cc2_state["external_device"] = {"camera": False}
    printer._apply_cc2_status()
    assert printer.camera_connected is False


def test_camera_connected_stays_unknown_without_external_device(printer):
    printer._apply_cc2_status()
    assert printer.camera_connected is None


# ── Device attributes (method 1001) ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_device_attributes_captured_from_api_response(printer):
    msg = _FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1001, "result": {
            "machine_model": "Centauri Carbon 2",
            "software_version": {"mcu_version": "00.00.00.00", "ota_version": "02.01.00.00", "soc_version": ""},
            "sn": "F013B3B8WZZ9K11",
            "hostname": "CC_2",
        }},
    )
    await printer._handle_mqtt_message(msg)
    assert printer.attrs == {
        "Model":           "Centauri Carbon 2",
        "FirmwareVersion": "02.01.00.00",
        "MainboardID":     "F013B3B8WZZ9K11",
        "Hostname":        "CC_2",
    }


def test_attrs_untouched_without_device_attribute_fields(printer):
    printer._cc2_state["machine_status"] = {"sub_status": 0}
    printer._apply_cc2_status()
    assert printer.attrs == {}


# ── T2: exception_status, command-result codes, machine_status.status ────────
# Fixtures follow the shapes Elegoo's elegoo-link SDK reads (see
# spooler-cc2-research.md); they are NOT captured from the user's printer.

def test_reason_hint_reads_exception_status_list(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2502, "exception_status": [1260]}
    printer._cc2_state["exception"] = {"exception_code": {"1260": {"time": 1760000000}}}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 1260
    assert hint["category"] == "filament_runout"
    assert hint["raw"]["exception_status"] == [1260]
    assert hint["raw"]["exception_times"] == {"1260": 1760000000}


def test_reason_hint_prefers_known_code_and_keeps_action(printer):
    printer._cc2_state["machine_status"] = {"exception_status": [9999999, 1241]}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 1241
    assert "PTFE" in hint["action"]


def test_reason_hint_unknown_exception_code_stays_raw(printer):
    printer._cc2_state["machine_status"] = {"exception_status": [4242]}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 4242 and hint["category"] == "unknown" and hint["message"] == ""


def test_stale_exception_dict_without_active_code_gives_no_hint(printer):
    # exception_code dict deep-merges and keeps old keys; only exception_status is current
    printer._cc2_state["machine_status"] = {"exception_status": []}
    printer._cc2_state["exception"] = {"exception_code": {"1260": {"time": 1}}}
    assert printer._protocol_reason_hint() is None


def test_command_result_error_code_is_not_a_printer_fault(printer):
    printer._cc2_state["error_code"] = 1009  # "printer busy", a reply to a command
    assert printer._protocol_reason_hint() is None


@pytest.mark.asyncio
async def test_exception_block_is_stored_from_status_push(printer):
    msg = _FakeMessage(
        "elegoo/SN123/api_status",
        {"result": {"exception": {"exception_code": {"803": {"time": 5}}}}},
    )
    await printer._handle_mqtt_message(msg)
    assert printer._cc2_state["exception"]["exception_code"]["803"]["time"] == 5


@pytest.mark.parametrize("ms_status,expected", [
    (14, 14),  # emergency stop -> error
    (15, 12),  # power-loss recovery -> recovering
    (3, 10), (4, 10),  # filament load/unload -> preparing
    (5, 20),   # auto-leveling outside a print
    (10, 10),  # homing
    (1, 0),    # idle stays idle
])
def test_machine_status_maps_to_display_codes(printer, ms_status, expected):
    printer._cc2_state["machine_status"] = {"status": ms_status, "sub_status": 0}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == expected


def test_machine_status_does_not_override_active_print(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 10, "remaining_time_sec": 100}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 3


def test_total_layer_falls_back_to_the_sliced_layer_count(printer):
    # The periodic 6000 partial pushes carry current_layer but not total_layer
    # (only the full 1002 frame does — CC2_INTEGRATION.md §4b), so HA showed a
    # flat 0. The sliced layer count from the file metadata (method 1046)
    # fills the gap; verified live: 357 layers at 56 % ≈ the 666-layer file.
    printer._expected_total_layer = 666
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 10,
                                          "remaining_time_sec": 100, "current_layer": 357}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["CurrentLayer"] == 357
    assert printer.status["PrintInfo"]["TotalLayer"] == 666
    assert printer.to_dict()["total_layer"] == 666


@pytest.mark.parametrize("ms,sub,expected_phase", [
    (2, 1405, "Heating bed"),
    (2, 1045, "Heating nozzle"),
    (2, 2801, "Homing"),
    (2, 2901, "Leveling"),
    (5, 2901, "Leveling"),
    (3, 1133, "Loading filament"),
    (4, 1144, "Unloading filament"),
    (10, 2801, "Homing"),
    (8, 0, "Self-check"),
    (14, 0, "Emergency stop"),
    (15, 0, "Recovering after power loss"),
    (1, 0, ""),
])
def test_phase_label_for_busy_states(printer, ms, sub, expected_phase):
    printer._cc2_state["machine_status"] = {"status": ms, "sub_status": sub}
    printer._apply_cc2_status()
    assert printer.phase == expected_phase


def test_phase_empty_while_printing_and_in_to_dict(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 10, "remaining_time_sec": 100}
    printer._apply_cc2_status()
    assert printer.phase == ""
    assert printer.to_dict()["phase"] == ""


# ── heating before a print: state says "printing" but nothing is extruding yet ─

@pytest.mark.parametrize("sub,expected_code,expected_phase", [
    (1045, 15, "Heating nozzle"),   # the real capture: state=printing, duration 0, sub 1045
    (1405, 15, "Heating bed"),
    (2801, 1, "Homing"),
    (2901, 20, "Leveling"),
])
def test_pre_print_phases_win_over_printing_state_while_duration_is_zero(printer, sub, expected_code, expected_phase):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": sub}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 2989}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == expected_code
    assert printer.phase == expected_phase
    assert printer.to_dict()["state"] == "preparing"


def test_actual_printing_stays_printing_once_extruding(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 120, "remaining_time_sec": 2800}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 3 and printer.to_dict()["state"] == "printing"


def test_midprint_reheat_keeps_printing_state_but_shows_phase(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 1045}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 900, "remaining_time_sec": 2000}
    printer._apply_cc2_status()
    assert printer.to_dict()["state"] == "printing" and printer.phase == "Heating nozzle"


def test_unknown_sub_status_before_extrusion_is_preparing_not_printing(printer, capsys):
    # sub_status 1066 was observed with print_duration 0 during bed leveling.
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 1066}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 2989}
    printer._apply_cc2_status()
    assert printer.to_dict()["state"] == "preparing"
    printer._apply_cc2_status()   # logged only once
    assert capsys.readouterr().out.count("1066") == 1


def test_known_extruding_sub_status_with_zero_duration_still_printing(printer):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 100}
    printer._apply_cc2_status()
    assert printer.to_dict()["state"] == "printing"


# ── registration: only our own counts, and a silent printer gets re-registered ──

def _reg(client_id, error="ok"):
    return _FakeMessage("elegoo/SN123/req1/register_response", {"client_id": client_id, "error": error})


def _run(coro):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coro)


def test_another_clients_registration_does_not_count_as_ours(printer):
    printer._mqtt_registered = False
    _run(printer._handle_mqtt_message(_reg("1_PC_4242")))
    assert printer._mqtt_registered is False


def test_our_own_registration_counts(printer, monkeypatch):
    printer._mqtt_registered = False
    sent = []

    async def fake_send(cmd, data=None):
        sent.append(cmd)
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    _run(printer._handle_mqtt_message(_reg("cli1")))
    assert printer._mqtt_registered is True and 1002 in sent


def test_answer_resets_the_unanswered_counter(printer):
    printer._unanswered = 5
    _run(printer._handle_mqtt_message(_FakeMessage("elegoo/SN123/cli1/api_response", {"method": 1029, "result": {"error_code": 0}})))
    assert printer._unanswered == 0


# ── liveness: a powered-off printer leaves the TCP socket open (#20) ──────────

async def test_a_silent_printer_is_marked_disconnected_without_the_socket(printer, monkeypatch):
    """A power cut sends no FIN: paho's keepalive takes ~2 min to notice. The
    status stream is the real signal — the CC2 pushes/poll-answers every few
    seconds, so silence means it is gone."""
    import asyncio
    import time
    import printers.cc2 as cc2_mod
    monkeypatch.setattr(cc2_mod, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(cc2_mod, "STATUS_SILENCE_S", 0.05)
    printer.last_seen = time.time() - 1
    broadcasts = []

    async def fake_send(cmd, data=None):
        return True

    async def fake_broadcast():
        broadcasts.append(printer.connected)

    monkeypatch.setattr(printer, "send_cmd", fake_send)
    monkeypatch.setattr(printer, "_broadcast_state", fake_broadcast)
    task = asyncio.create_task(printer._mqtt_status_poller())
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert printer.connected is False and broadcasts == [False]
    assert printer.to_dict()["offline_reason"] == "silent"


async def test_a_printer_that_talks_again_is_marked_connected(printer, monkeypatch):
    import asyncio
    import time
    import printers.cc2 as cc2_mod
    monkeypatch.setattr(cc2_mod, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(cc2_mod, "STATUS_SILENCE_S", 0.05)
    printer.connected = False
    printer.last_seen = time.time()
    broadcasts = []

    async def fake_send(cmd, data=None):
        return True

    async def fake_broadcast():
        broadcasts.append(printer.connected)

    monkeypatch.setattr(printer, "send_cmd", fake_send)
    monkeypatch.setattr(printer, "_broadcast_state", fake_broadcast)
    task = asyncio.create_task(printer._mqtt_status_poller())
    for _ in range(10):                 # the status stream keeps arriving
        printer.last_seen = time.time()
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert printer.connected is True and broadcasts == [True]


async def test_the_mqtt_client_uses_a_keepalive_short_enough_for_a_power_cut(monkeypatch):
    """paho closes a dead socket only after two full keepalives, so the default
    60 s means ~2 min of a stale "connected" (#20)."""
    import printers.cc2 as cc2_mod
    captured = {}

    class _Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def subscribe(self, *a, **kw):
            pass

        async def publish(self, *a, **kw):
            pass

        @property
        def messages(self):
            async def empty():
                if False:
                    yield None
            return empty()

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Client)
    p = CC2Connection("p1", "127.0.0.1", "Bench")

    async def no_broadcast():
        pass

    monkeypatch.setattr(p, "_broadcast_state", no_broadcast)
    await p.connect()

    assert captured["keepalive"] == cc2_mod.MQTT_KEEPALIVE
    assert cc2_mod.MQTT_KEEPALIVE <= 15


def test_reregister_publishes_a_new_request(printer):
    published = []

    class _Client:
        async def publish(self, topic, payload):
            published.append((topic, json.loads(payload)))
    printer._mqtt_client = _Client()
    old = printer._mqtt_request_id
    _run(printer._reregister())
    topic, body = published[0]
    assert topic == "elegoo/SN123/api_register"
    assert body["client_id"] == "cli1" and body["request_id"] != old
    assert printer._mqtt_registered is False and printer._unanswered == 0


def test_cc1_status_20_is_leveling_not_heating():
    """Seen on a real CC1: PrintInfo.Status 20 while leveling, temperatures already at target."""
    from printers.cc1 import CC1Connection
    p = CC1Connection("pid1", "10.0.0.6", "Test CC1", mainboard_id="MB")
    p.status = {"CurrentStatus": [1], "PrintInfo": {"Status": 20}}
    p._update_phase()
    assert p.phase == "Leveling"


def test_zero_duration_at_the_end_of_a_print_does_not_hide_the_end(printer):
    """Regression: the TPU print on a real CC2 never reached history because, as it wrapped up,
    state stayed 'printing' with duration 0, which showed as 'preparing' and so the end wasn't seen."""
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 800, "remaining_time_sec": 10}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 3
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 2999}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 0}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 3          # still the same print, not "preparing"
    printer._cc2_state["print_status"] = {"state": "", "print_duration": 0, "remaining_time_sec": 0}
    printer._cc2_state["machine_status"] = {"status": 1, "sub_status": 0}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 0
    # and the next print's heating is "preparing" again
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 1045}
    printer._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 900}
    printer._apply_cc2_status()
    assert printer.status["PrintInfo"]["Status"] == 15

def test_phase_is_blank_when_the_printer_is_offline(printer):
    printer._cc2_state["machine_status"] = {"status": 5, "sub_status": 2901}
    printer._apply_cc2_status()
    assert printer.to_dict()["phase"] == "Leveling"
    printer.connected = False
    assert printer.to_dict()["phase"] == "" and printer.to_dict()["state"] == "offline"


def _progress_state(printer, ms_progress, state="printing", sub_status=0):
    printer._cc2_state["print_status"] = {
        "state": state, "print_duration": 126, "remaining_time_sec": 300,
    }
    ms = {"sub_status": sub_status}
    if ms_progress is not None:
        ms["progress"] = ms_progress
    printer._cc2_state["machine_status"] = ms
    printer._apply_cc2_status()
    return printer.status["PrintInfo"]["CurrentTicks"]


def test_progress_uses_printer_reported_percentage(printer):
    # Live capture 2026-10-19: printer said 42 %, time-based estimate gave 30 %.
    assert _progress_state(printer, 42) == 42


def test_progress_falls_back_to_time_estimate_without_reported_value(printer):
    assert _progress_state(printer, None) == 30


@pytest.mark.parametrize("bad", [-1, 101, "42", True])
def test_progress_ignores_invalid_reported_value(printer, bad):
    assert _progress_state(printer, bad) == 30


def test_progress_ignores_reported_value_when_not_printing(printer):
    # Outside printing/paused the reported value is not used (stale after a finished print).
    assert _progress_state(printer, 42, state="") != 42


# ── Standalone fault (a failed bed levelling/calibration run, not a print) ──

@pytest.fixture
def quiet_emit(monkeypatch):
    """Record the Notifications the notify channel builds from the bus
    events (the migration's new path — formerly a patched _emit)."""
    import notify
    push.save_notif_settings({"error": {"enabled": True}})
    features.set_enabled("notifications", True)
    emitted = []
    monkeypatch.setattr(notify, "notify", lambda n: emitted.append(n) or True)
    return emitted


def test_standalone_fault_noticed_while_idle(printer, quiet_emit):
    printer._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    assert printer.standalone_fault["code"] == "704"
    assert printer.standalone_fault["message"] == "Leveling failed. Please try again."
    from printers.error_codes import lookup
    [(n)] = quiet_emit
    assert n.event == "printer_fault" and n.title == "Test CC2 — Printer fault"
    assert n.body == ("Leveling failed. Please try again. (code 704) " + lookup(704)["action"])
    assert n.extra["reason"]["category"] == "leveling" and n.extra["reason"]["code"] == "704"


def test_standalone_fault_does_not_renotify_the_same_code(printer, quiet_emit):
    printer._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    printer._check_standalone_fault("idle")
    assert len(quiet_emit) == 1


def test_standalone_fault_clears_once_resolved(printer, quiet_emit):
    printer._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    printer._cc2_state["machine_status"] = {"exception_status": []}
    printer._check_standalone_fault("idle")
    assert printer.standalone_fault is None


def test_standalone_fault_ignored_during_print_flow_states(printer, quiet_emit):
    # Already covered by the normal print-flow reason (_update_state_reason);
    # this channel must stay out of the way.
    printer._cc2_state["machine_status"] = {"exception_status": [704]}
    for display_state in ("printing", "pausing", "paused", "stopping", "cancelled", "error"):
        printer._check_standalone_fault(display_state)
    assert printer.standalone_fault is None
    assert quiet_emit == []


def test_delete_sends_the_names_as_a_file_path_list(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["a.gcode", "b c.gcode"])) is True
    assert sent == [(1047, {"storage_media": "local", "file_path": ["a.gcode", "b c.gcode"]})]


def test_delete_of_one_file_also_sends_the_old_filename_field(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["a.gcode"])) is True
    assert sent == [(1047, {"storage_media": "local", "file_path": ["a.gcode"], "filename": "a.gcode"})]


def test_delete_with_no_usable_name_sends_nothing(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append(cmd)
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["", None, 5])) is False
    assert sent == []


def _start_with(printer, monkeypatch, slot_map):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    printer._cc2_state["canvas_info"] = {"canvas_list": [
        {"canvas_id": 0, "connected": 1, "tray_list": [{"tray_id": 0}, {"tray_id": 1}, {"tray_id": 2}, {"tray_id": 3}]}]}
    _run(printer.start_print_file("a.gcode", print_opts={"slot_map": slot_map}))
    return sent[0][1]["config"]


def test_start_print_sends_a_valid_slot_map(printer, monkeypatch):
    cfg = _start_with(printer, monkeypatch, [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}])
    assert cfg["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}]


@pytest.mark.parametrize("bad", [
    [{"t": 0, "canvas_id": 0, "tray_id": 9}],                      # tray does not exist
    [{"t": 0, "canvas_id": 0, "tray_id": "1"}],                    # wrong type
    [{"t": 0, "canvas_id": 0, "tray_id": 1}, {"t": 0, "canvas_id": 0, "tray_id": 2}],  # duplicate tool
    [{"t": -1, "canvas_id": 0, "tray_id": 1}],
    "nonsense", [], [1, 2], [{"t": True, "canvas_id": 0, "tray_id": 1}],
])
def test_start_print_drops_a_doubtful_slot_map(printer, monkeypatch, bad):
    assert "slot_map" not in _start_with(printer, monkeypatch, bad)


def _canvas(*trays):
    return {"canvas_list": [{"canvas_id": 0, "connected": 1, "tray_list": [
        {"tray_id": tid, "status": status, "filament_type": material, "filament_color": color}
        for tid, status, material, color in trays]}]}


def _auto_start(printer, monkeypatch, meta, trays, filename="plate.gcode", opts=None):
    import gcode
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    monkeypatch.setattr(gcode, "cached_meta", lambda name: meta if name == filename else {})
    printer._cc2_state["canvas_info"] = _canvas(*trays)
    ok = _run(printer.start_print_file(filename, print_opts=opts))
    return ok, sent


def test_start_print_maps_a_single_loaded_canvas_slot_when_no_map_is_sent(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG", "filament_used_g_tools": [52.88]}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 0, "PLA", "#F6F6F6"), (1, 0, "PLA", "#000000"),
        (2, 1, "PETG", "#D3EFFF"), (3, 0, "PLA", "#FFFFFF")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}]
    assert printer.start_error == ""


def test_start_print_maps_each_tool_to_its_unique_loaded_slot(printer, monkeypatch):
    meta = {"filament_colour": "#f6f6f6;#000000", "filament_type": "PLA;PLA"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (1, 1, "PLA", "#000000"), (2, 1, "PETG", "#D3EFFF"), (0, 1, "PLA", "#F6F6F6")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [
        {"t": 0, "canvas_id": 0, "tray_id": 0},
        {"t": 1, "canvas_id": 0, "tray_id": 1}]


def test_start_print_refuses_an_ambiguous_canvas_mapping_instead_of_using_no_map(printer, monkeypatch):
    meta = {"filament_colour": "#000000", "filament_type": "PLA"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#000000"), (1, 1, "PLA", "#101010")])
    assert ok is False and sent == []
    assert "Canvas slot" in printer.start_error and "Print dialog" in printer.start_error


def test_start_print_refuses_when_no_loaded_slot_matches_the_file(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#F6F6F6"), (1, 1, "PLA", "#000000")])
    assert ok is False and sent == []
    assert "Canvas slot" in printer.start_error


def test_start_print_maps_a_file_without_metadata_to_the_only_loaded_slot(printer, monkeypatch):
    ok, sent = _auto_start(printer, monkeypatch, {}, [(2, 1, "PETG", "#D3EFFF")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}]


def test_start_print_without_a_loaded_canvas_keeps_no_slot_map(printer, monkeypatch):
    ok, sent = _auto_start(printer, monkeypatch, {"filament_colour": "#ffffff", "filament_type": "PLA"}, [
        (0, 0, "PLA", "#F6F6F6"), (1, 0, "PLA", "#000000")])
    assert ok is True
    assert "slot_map" not in sent[0][1]["config"]


def test_an_explicit_slot_map_still_wins_over_the_default(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG"}
    explicit = [{"t": 0, "canvas_id": 0, "tray_id": 0}]
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#F6F6F6"), (2, 1, "PETG", "#D3EFFF")],
        opts={"slot_map": explicit})
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == explicit


@pytest.mark.parametrize("leveling", [True, False])
def test_start_print_leveling_sets_both_firmware_flags(printer, monkeypatch, leveling):
    # Sliced files carry their own BED_MESH_CALIBRATE, which the firmware only
    # runs when printer_check is set; bedlevel_force alone is ignored for them.
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    _run(printer.start_print_file("a.gcode", print_opts={"leveling": leveling}))
    cfg = sent[0][1]["config"]
    assert cfg["bedlevel_force"] is leveling
    assert cfg["printer_check"] is leveling


def test_fan_speeds_are_reported_as_percent():
    from printers.cc2 import _fan_percents
    assert _fan_percents({"fan": {"speed": 255}, "aux_fan": {"speed": 0.5}, "box_fan": {"speed": 0}}) == \
        {"part": 100, "aux": 50, "chamber": 0}
    assert _fan_percents({"fan": {"speed": 128}, "box_fan": {}}) == {"part": 50}


def test_filament_estimate_never_goes_back_when_time_left_is_raised(printer):
    # #62: CC2 sends no filament figure; Spooler estimates it from the share of
    # time done. When the printer raised its time-left estimate the figure fell
    # (71503 -> 59153 mm) and was read as a counter reset, nearly doubling the
    # deduction.
    printer._expected_filament_g = 100.0
    printer._prev_state_str = "printing"
    printer._cc2_state["machine_status"] = {"sub_status": 0}

    def at(duration, remaining):
        printer._cc2_state["print_status"] = {"state": "printing", "print_duration": duration,
                                              "remaining_time_sec": remaining}
        printer._apply_cc2_status()
        return printer.status["PrintInfo"]["TotalExtrusion"]

    before = at(6000, 4000)                         # 60 % of the time
    assert at(6060, 6000) == before                 # time left raised: 50 %, the figure holds
    assert at(9000, 3000) > before                  # 75 %: it climbs again


def _merge_frame(printer, ps=None, ms=None):
    """Emulate one MQTT frame the way _handle_message does: deep-merge the
    frame's dicts into the accumulated state, then apply. Tests must not
    replace the dicts — a partial frame leaves the other keys in place."""
    if ps is not None:
        printer._cc2_state.setdefault("print_status", {}).update(ps)
    if ms is not None:
        printer._cc2_state.setdefault("machine_status", {}).update(ms)
    printer._apply_cc2_status()
    return printer.status["PrintInfo"]["Status"]


def test_terminal_state_wins_over_a_transient_sub_status(printer):
    # If a transient sub_status (2501 pausing / 2503 stopping) lingers in the
    # accumulated state when the completion frame arrives, it must not mask
    # the terminal state: a completed print would otherwise show as pausing.
    assert _merge_frame(printer, ps={"state": "printing", "print_duration": 1700,
                                     "remaining_time_sec": 180},
                        ms={"status": 2, "sub_status": 2075}) == 3
    printer._cc2_state["machine_status"]["sub_status"] = 2501   # a pausing transient lingers
    assert _merge_frame(printer, ps={"state": "complete", "print_duration": 1784,
                                     "remaining_time_sec": 0,
                                     "total_duration": 1859},
                        ms={"status": 1}) == 9
    assert printer.status["PrintInfo"]["PrintTime"] == 1784     # duration kept


def test_end_burst_completes_then_the_idle_reset_is_plain_idle(printer):
    # The captured burst (one second, four partial frames): sub_status 2077
    # (task saved as completed, per the firmware's update_base_status) →
    # a reset frame (durations zeroed, state key absent) → top-level idle →
    # state "complete" → then "" idle frames (the printer's own idle value;
    # a stopped print reaches it the same way).
    assert _merge_frame(printer, ps={"state": "printing", "print_duration": 1700,
                                     "remaining_time_sec": 180},
                        ms={"status": 2, "sub_status": 2075}) == 3
    assert _merge_frame(printer, ms={"sub_status": 2077}) == 3          # state still "printing"
    assert _merge_frame(printer, ps={"print_duration": 0, "remaining_time_sec": 0,
                                     "current_layer": 0}) == 3         # the printer's own reset
    assert _merge_frame(printer, ms={"status": 1, "sub_status": 0}) == 3
    assert _merge_frame(printer, ps={"state": "complete", "print_duration": 1784,
                                     "remaining_time_sec": 0,
                                     "current_layer": 10}) == 9        # the completion frame
    assert _merge_frame(printer, ps={"state": "", "print_duration": 1784,
                                     "remaining_time_sec": 0},
                        ms={"status": 1, "sub_status": 0}) == 0        # idle; 9→0 is a no-op


def test_empty_state_before_any_extrusion_is_plain_idle(printer):
    # A fresh connect (Spooler restarted, printer idle) also reports state "":
    # without a print having run, that must stay idle — not complete.
    assert _merge_frame(printer, ps={"state": "", "print_duration": 0,
                                     "remaining_time_sec": 0},
                        ms={"status": 1, "sub_status": 0}) == 0
# ── Pre-heat-aborted start must not debit the previous print's filament ──────

@pytest.mark.asyncio
async def test_preheat_aborted_start_does_not_debit_the_previous_print(printer, monkeypatch):
    """Regression: a start whose pre-heat phase is cancelled before extrusion
    classifies as a print start (machine_status 2 with a preheating sub_status
    while print_status.state stays "" gives status code 15, which is active).
    The fresh accounting then picks up the CC2 adapter's _last_active_filament_mm
    — the PREVIOUS print's leftover figure, whose reset only fires on a
    state:"printing" transition the pre-heat window never reaches — and the
    cancelled end debits that stale figure to the print's spool."""
    import persistence
    import printers.base as base_mod
    monkeypatch.setattr(base_mod, "get_spool_density", lambda printer_id: 1.24)

    def frame(ps, ms):
        printer._cc2_state["print_status"] = ps
        printer._cc2_state["machine_status"] = ms
        printer._apply_cc2_status()

    # Print A: a real print, method-1046 metadata arrives so the time-share
    # estimate is live, and it accumulates a figure.
    printer._current_filename = "a.gcode"
    frame({"state": "printing", "print_duration": 600, "remaining_time_sec": 400},
          {"status": 2, "sub_status": 0})
    await printer._check_print_transition()          # start: fresh accounting
    printer._expected_filament_g = 100.0             # metadata arrives mid-print
    frame({"state": "printing", "print_duration": 900, "remaining_time_sec": 100},
          {"status": 2, "sub_status": 0})
    await printer._check_print_transition()          # 90 %: the snapshot fills
    assert printer._last_active_filament_mm > 0

    # Print A is cancelled before finishing.
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 0},
          {"status": 1, "sub_status": 0})
    await printer._check_print_transition()
    history = persistence.load_history()
    assert len(history) == 1                         # only print A so far

    # Print B: pre-heat only. print_status.state stays "" the whole time —
    # no state:"printing" transition, so no counter reset happens — and the
    # pre-heat is cancelled before anything is extruded.
    printer._current_filename = "b.gcode"
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 900},
          {"status": 2, "sub_status": 1045})         # heating nozzle
    await printer._check_print_transition()          # classified as a print start
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 890},
          {"status": 2, "sub_status": 1045})
    await printer._check_print_transition()          # accounting sees the stale figure
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 0},
          {"status": 1, "sub_status": 0})            # pre-heat cancelled
    await printer._check_print_transition()

    phantom = [e for e in persistence.load_history() if e["filename"] == "b.gcode"]
    assert len(phantom) == 1, "the cancelled pre-heat must not write a second history entry twice or not at all"
    assert phantom[0]["filament_mm"] == 0.0, \
        f"nothing was extruded, but the entry debits {phantom[0]['filament_mm']} mm — the previous print's figure"
    assert phantom[0]["end_state"] == "cancelled"


async def test_cc2_outage_lines_log_once_while_the_printer_is_off(monkeypatch, capsys):
    """Two failed connect() calls must log the outage lines once, not per
    attempt — the socket layer is stubbed (a refused loopback is not
    guaranteed on this host), the connect path's logging is real."""
    import printers.cc2 as cc2_mod

    class _Refusing:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            raise ConnectionRefusedError("Connection refused (stub broker)")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Refusing)
    p = CC2Connection("p1", "127.0.0.1", "Bench")
    p.connected = False
    await p.connect()
    await p.connect()
    out = capsys.readouterr().out
    assert out.count("Connecting via MQTT") == 1, out
    assert out.count("MQTT failed") == 1, out
    assert p.to_dict()["offline_reason"] == "refused" and p.to_dict()["offline_since"] is not None


def test_a_large_time_left_revision_is_logged_with_its_layer(printer, caplog):
    """A printer revising its estimate by minutes looks like a UI bug; log it
    where it happens instead of guessing later."""
    import logging

    caplog.set_level(logging.INFO)
    printer._cc2_state["print_status"] = {"state": "printing", "remaining_time_sec": 60,
                                          "current_layer": 301, "print_duration": 9000}
    printer._apply_cc2_status()
    assert "jumped" not in caplog.text

    printer._cc2_state["print_status"] = {"state": "printing", "remaining_time_sec": 1320,
                                          "current_layer": 306, "print_duration": 9500}
    printer._apply_cc2_status()
    assert "time-left estimate jumped 60 s -> 1320 s" in caplog.text
    assert "at layer 306" in caplog.text


def test_small_time_left_changes_stay_quiet(printer, caplog):
    import logging

    caplog.set_level(logging.INFO)
    for remaining in (900, 870, 800, 760):
        printer._note_remaining_estimate(remaining)
    assert "jumped" not in caplog.text


# ── reading a file back to learn its pauses and layer times (#156) ───────────

GCODE = (b"; HEADER_BLOCK_START\n; estimated printing time (normal mode) = 10m 0s\n; HEADER_BLOCK_END\n"
         b";LAYER_CHANGE\n;LAYER:0\nG1 X1\n;LAYER:1\nM600\nG1 X2\n;LAYER:2\nG1 X3\n")


@pytest.fixture
def fetches(monkeypatch):
    import uploads
    calls = []

    def fake(host, port, filename, token, dest, **kw):
        calls.append((host, port, filename, token))
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(uploads, "get_file_from_cc2", fake)
    return calls


def idle(p):
    p._cc2_state["machine_status"] = {"status": 1, "sub_status": 0}


@pytest.mark.asyncio
async def test_a_file_spooler_never_saw_is_read_back_and_its_pauses_learned(printer, fetches):
    import gcode
    idle(printer)
    printer.access_code = "9999"
    assert gcode.cached_meta("plate.gcode") == {}
    assert await printer.learn_file("plate.gcode")
    assert fetches == [("10.0.0.5", 80, "plate.gcode", "9999")]
    assert len(gcode.cached_meta("plate.gcode")["pauses"]) == 1


@pytest.mark.asyncio
async def test_a_busy_printer_or_a_known_file_is_left_alone(printer, fetches):
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    assert not await printer.learn_file("plate.gcode")
    idle(printer)
    assert await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")             # known now
    assert len(fetches) == 1


@pytest.mark.asyncio
async def test_a_failed_read_is_not_retried_at_once(printer, monkeypatch):
    import uploads
    calls = []

    def silent(*a, **kw):
        calls.append(1)
        raise uploads.UploadError("The printer did not answer")
    monkeypatch.setattr(uploads, "get_file_from_cc2", silent)
    idle(printer)
    assert not await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_start_waits_for_a_read_in_progress(printer, monkeypatch):
    import asyncio
    import threading
    import uploads
    release, order = threading.Event(), []

    def slow(host, port, filename, token, dest, **kw):
        release.wait(5)
        order.append("read done")
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(uploads, "get_file_from_cc2", slow)

    async def send(cmd, data=None):
        order.append(f"cmd {cmd}")
        return True
    printer.send_cmd = send
    idle(printer)
    learning = asyncio.create_task(printer.learn_file("plate.gcode"))
    await asyncio.sleep(0.05)
    starting = asyncio.create_task(printer.start_print_file("plate.gcode"))
    await asyncio.sleep(0.05)
    assert order == []                                   # the start is held back
    release.set()
    await learning
    await starting
    assert order == ["read done", "cmd 1020"]


@pytest.mark.asyncio
async def test_a_file_printed_straight_from_the_slicer_is_read_back_once_the_printer_is_idle(printer, fetches):
    import asyncio
    import gcode
    printer._cc2_state["print_status"] = {"state": "printing", "filename": "plate.gcode"}
    printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    printer._apply_cc2_status()
    await asyncio.sleep(0.05)
    assert fetches == []                                   # busy: not now

    printer._cc2_state["print_status"] = {"state": "complete", "filename": "plate.gcode"}
    printer._apply_cc2_status()
    await asyncio.sleep(0.05)
    assert fetches == []                                   # still not idle

    idle(printer)
    printer._apply_cc2_status()
    await asyncio.sleep(0.05)
    assert [f[2] for f in fetches] == ["plate.gcode"]
    assert gcode.cached_meta("plate.gcode")["pauses"]
    printer._apply_cc2_status()
    await asyncio.sleep(0.05)
    assert len(fetches) == 1                               # once


def test_asking_for_a_file_s_details_also_reads_it_back(printer, monkeypatch):
    import asyncio
    import printer_actions
    called = []

    async def info(name):
        called.append(("info", name))

    async def learn(name):
        called.append(("learn", name))
        return True
    printer.fetch_file_info, printer.learn_file = info, learn

    async def go():
        printer_actions.get_file_info(printer, "plate.gcode")
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert sorted(called) == [("info", "plate.gcode"), ("learn", "plate.gcode")]


@pytest.mark.asyncio
async def test_a_read_that_waited_behind_a_start_does_not_ask_a_busy_printer(printer, fetches):
    import asyncio
    idle(printer)

    async def send(cmd, data=None):
        printer._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}   # printing now
        return True
    printer.send_cmd = send
    async with printer._read_lock:                       # a start holds the printer
        learning = asyncio.create_task(printer.learn_file("other.gcode"))
        await asyncio.sleep(0.05)
        await printer._start_print_file("plate.gcode")
    assert not await learning
    assert fetches == []
    assert "other.gcode" not in printer._read_failed      # not a failure: tried again later


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_parsed_is_logged_and_not_retried_at_once(printer, fetches, monkeypatch, caplog):
    import gcode

    def broken(*a, **kw):
        raise ValueError("odd file")
    monkeypatch.setattr(gcode, "meta_for_file", broken)
    idle(printer)
    assert not await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")
    assert len(fetches) == 1
    assert "odd file" in caplog.text


@pytest.mark.asyncio
async def test_what_was_read_back_is_used_at_once_not_after_a_minute(printer, fetches):
    import gcode
    idle(printer)
    assert printer._file_meta("plate.gcode") == {}          # remembered as unknown
    assert await printer.learn_file("plate.gcode")
    assert printer._file_meta("plate.gcode") == gcode.cached_meta("plate.gcode") != {}


@pytest.mark.asyncio
async def test_the_print_that_just_ended_gets_the_slicer_estimate_once_read_back(printer, fetches):
    import persistence
    persistence.append_history({"id": "h-old", "printer_id": printer.id, "filename": "plate.gcode",
                                "estimated_time_s": None})
    persistence.append_history({"id": "h-other", "printer_id": "elsewhere", "filename": "plate.gcode",
                                "estimated_time_s": None})
    persistence.append_history({"id": "h1", "printer_id": printer.id, "filename": "plate.gcode",
                                "estimated_time_s": None})
    idle(printer)
    assert await printer.learn_file("plate.gcode")
    assert persistence.get_history_entry("h1")["estimated_time_s"] == 600
    assert persistence.get_history_entry("h-other")["estimated_time_s"] is None
    assert persistence.get_history_entry("h-old")["estimated_time_s"] is None   # only the latest


@pytest.mark.asyncio
async def test_a_start_of_a_file_spooler_never_saw_reads_it_first(printer, fetches):
    import gcode
    sent = []

    async def send(cmd, data=None):
        sent.append(cmd)
        return True
    printer.send_cmd = send
    idle(printer)
    assert await printer.start_print_file("queued.gcode")
    assert [f[2] for f in fetches] == ["queued.gcode"]
    assert gcode.cached_meta("queued.gcode")["pauses"]
    assert sent == [1020]


@pytest.mark.asyncio
async def test_an_upload_waits_for_a_read_in_progress(printer, monkeypatch, tmp_path):
    import asyncio
    import uploads
    order = []
    monkeypatch.setattr(uploads, "put_file_chunked", lambda *a, **kw: order.append("upload") or {})
    src = tmp_path / "a.gcode"
    src.write_bytes(GCODE)
    async with printer._read_lock:
        up = asyncio.create_task(printer.upload_file(src, "a.gcode"))
        await asyncio.sleep(0.05)
        order.append("read done")
    await up
    assert order == ["read done", "upload"]


TIMED = (b"; HEADER_BLOCK_START\n; estimated printing time (normal mode) = 3m 0s\n; HEADER_BLOCK_END\n"
         b";LAYER_CHANGE\n;Z:0.2\nM73 P0 R3\nG1 X1\n;LAYER_CHANGE\n;Z:0.4\nM73 P33 R2\nM600\nG1 X2\n"
         b";LAYER_CHANGE\n;Z:0.6\nM73 P66 R1\nG1 X3\nM73 P100 R0\n")


@pytest.mark.asyncio
async def test_a_file_read_back_is_known_exactly_as_its_uploaded_copy(printer, monkeypatch, tmp_path):
    import gcode
    import uploads

    def fake(host, port, filename, token, dest, **kw):
        dest.write_bytes(TIMED)
        return len(TIMED)
    monkeypatch.setattr(uploads, "get_file_from_cc2", fake)
    idle(printer)
    assert await printer.learn_file("fetched.gcode")
    copy = tmp_path / "uploaded.gcode"
    copy.write_bytes(TIMED)
    uploads.on_file_uploaded(printer.id, copy, "uploaded.gcode")
    fetched, uploaded = gcode.cached_meta("fetched.gcode"), gcode.cached_meta("uploaded.gcode")
    assert fetched["pauses"] and fetched["time_map"]
    assert {k: fetched.get(k) for k in ("pauses", "time_map", "estimated_time")} == \
           {k: uploaded.get(k) for k in ("pauses", "time_map", "estimated_time")}


# ── Startup frames must not finish a print that is still running ─────────────

@pytest.mark.asyncio
async def test_partial_startup_response_does_not_orphan_the_saved_running_print(printer):
    import ledger
    import persistence
    import printaccount
    from printaccount import PrintAccounting

    printer._last_print_status = None
    saved = PrintAccounting(current_spool=4, filename="g.gcode", started_at=100.0)
    saved.observe(3000.0)
    printaccount.save_active("pid1", saved)

    # Method 1001 (device attributes) arrives first and carries no print_status.
    await printer._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1001, "result": {
            "machine_model": "Centauri Carbon 2",
            "software_version": {"ota_version": "02.01.00.00"},
        }}))
    assert persistence.load_history() == []
    assert ledger.all_entries() == []
    assert printaccount.load_active("pid1") is not None
    assert printer._acct is None

    # The full state arrives: the same print is still printing and must resume.
    await printer._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1002, "result": {
            "print_status": {"state": "printing", "print_duration": 100,
                             "remaining_time_sec": 200, "filename": "g.gcode"},
            "machine_status": {"status": 2, "sub_status": 2075},
        }}))
    assert printer._acct is not None and printer._acct.print_id == saved.print_id
    assert persistence.load_history() == []
    assert ledger.all_entries() == []


@pytest.mark.asyncio
async def test_file_estimate_uses_the_slicer_density_when_spoolman_is_down(tmp_path, monkeypatch):
    """The expected grams from method 1046 must convert to mm at the same
    density the print once pinned, not the printer's stale 1.24 default."""
    import gcode
    f = tmp_path / "g.gcode"
    f.write_text("; filament_density = 1.3\n")
    gcode.meta_for_file(f, "g.gcode")
    p = CC2Connection("pid1", "10.0.0.5", "Test CC2")
    p.connected = True
    p.filament_density = 1.24
    p._current_filename = "g.gcode"
    p._prev_state_str = "printing"
    p._expected_filament_g = 77.46
    p._cc2_state["print_status"] = {
        "state": "printing", "print_duration": 50, "remaining_time_sec": 50,
        "filename": "g.gcode",
    }
    p._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    p._apply_cc2_status()
    import math
    expected_mm = 77.46 * 10.0 / (math.pi * 0.0875 ** 2 * 1.3)
    assert p.status["PrintInfo"]["TotalExtrusion"] == pytest.approx(expected_mm / 2)
