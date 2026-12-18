"""mqtt_bridge.py — Home Assistant MQTT bridge (read-only v1).

Tests run against tests/fake_mqtt.py, an in-process broker. The bridge is
never tested through its internals: tests read the broker's recorded
connect/publish log.
"""


import asyncio
import ipaddress
import json
import os
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import aiomqtt
import config
import fake_mqtt
import mqtt_bridge
import state
from config import set as config_set
from printers.base import PrinterConnection


@pytest.fixture
async def broker(monkeypatch):
    b = fake_mqtt.FakeBroker()
    await b.start()
    _reset_bridge_state(monkeypatch)
    config_set("mqtt.url", f"mqtt://127.0.0.1:{b.port}")
    yield b
    await _stop_bridge(b)


def _reset_bridge_state(monkeypatch):
    # Reset the bridge's per-test state BEFORE pointing it at the broker:
    # the URL's on_change hook pokes the owner (channels are wired in
    # conftest), so the owner may start here — it must not see another
    # test's ledger.
    monkeypatch.setattr(mqtt_bridge, "_published", {})
    monkeypatch.setattr(mqtt_bridge, "_discovered", {})
    monkeypatch.setattr(mqtt_bridge, "_camera_last_sent", {})
    monkeypatch.setattr(mqtt_bridge, "_camera_gate_logged", {})
    monkeypatch.setattr(mqtt_bridge, "_event_frame_last", {})
    monkeypatch.setattr(mqtt_bridge, "_event_frame_pending", set())
    mqtt_bridge._camera_frame_out.clear()   # the real object: a setattr would mask type bugs
    monkeypatch.setattr(mqtt_bridge, "_announced_online", False)
    monkeypatch.setattr(mqtt_bridge, "_ledger_broker", None)
    monkeypatch.setattr(mqtt_bridge, "_client", None)
    monkeypatch.setattr(mqtt_bridge, "_off_clear_failed", False)
    # Tests must not sit 10 s waiting for a deliberate broker-down off-clear.
    monkeypatch.setattr(mqtt_bridge, "ACK_TIMEOUT_S", 0.5)


async def _stop_bridge(b):
    config_set("mqtt.url", "")                  # off means off, also for the owner
    await mqtt_bridge.sync_lifecycle()
    t = mqtt_bridge._owner_task
    if t is not None:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    await b.stop()


@pytest.fixture
async def tls_broker(monkeypatch, tls_cert):
    # TLS from birth: the only listener that ever exists speaks TLS, so the
    # URL poke at fixture time already connects over TLS — no plain port to
    # race a mid-test rebind against (that race was the flake).
    import ssl
    b = fake_mqtt.FakeBroker()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tls_cert, tls_cert)
    await b.start(ssl_ctx=ctx)
    _reset_bridge_state(monkeypatch)
    config_set("mqtt.url", f"mqtts://127.0.0.1:{b.port}")
    config_set("mqtt.tls_ca", str(tls_cert))
    yield b
    await _stop_bridge(b)


# ── mqtts:// — TLS with the system CAs, or a configured CA bundle ────────────
# The handshake is pinned against real TLS: the fake broker wraps its socket
# with a self-signed certificate generated in-process (cryptography rides in
# via pywebpush), and the bridge must present mqtt.tls_ca as its trust
# anchor and complete the MQTT session over it.

@pytest.fixture
def tls_cert(tmp_path_factory):
    """A self-signed server certificate (SAN 127.0.0.1/localhost): the same
    file is the server's cert+key source and the client's CA bundle."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:     # cryptography is not a direct requirement
        pytest.skip("cryptography not available")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(minutes=5))
            .not_valid_after(datetime.now(UTC) + timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                 x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    keypem = key.private_bytes(serialization.Encoding.PEM,
                               serialization.PrivateFormat.TraditionalOpenSSL,
                               serialization.NoEncryption())
    path = tmp_path_factory.mktemp("tls") / "mqtt-test-server.pem"
    path.write_bytes(pem + keypem)
    return path


async def test_mqtts_url_connects_over_tls(tls_broker, monkeypatch):
    # The fixture's first poke already rides TLS: the listener speaks TLS
    # from the first packet, so there is no plain port and no rebind race
    # (the flake — a plain connect in flight while the test rebound the port
    # — is structurally gone).
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    # the full session rides the TLS connection: discovery config goes out
    await tls_broker.wait_for_publish("homeassistant/sensor/p1/nozzle_temp/config")


async def test_config_accepts_mqtts_url():
    config_set("mqtt.url", "mqtts://mosquitto.example:8883")
    assert config.get("mqtt.url") == "mqtts://mosquitto.example:8883"


def test_broker_params_split_scheme_and_default_ports():
    config_set("mqtt.url", "mqtt://b.example:1234")
    assert mqtt_bridge._broker_params() == ("mqtt", "b.example", 1234, None, None)
    config_set("mqtt.url", "mqtts://b.example")
    assert mqtt_bridge._broker_params() == ("mqtts", "b.example", 8883, None, None)
    config_set("mqtt.url", "")


def test_tls_params_follow_the_scheme_and_ca_bundle():
    config_set("mqtt.tls_ca", "")
    assert mqtt_bridge._tls_params("mqtt") is None
    assert mqtt_bridge._tls_params("mqtts") == aiomqtt.TLSParameters()   # system CAs
    config_set("mqtt.tls_ca", "/etc/mqtt/ca.pem")
    assert mqtt_bridge._tls_params("mqtts") == aiomqtt.TLSParameters(ca_certs="/etc/mqtt/ca.pem")
    config.clear("mqtt.tls_ca")


async def _wait_for_publish_after(broker, topic, n, timeout=2.0):
    """Wait until the broker has seen MORE than `n` publishes of `topic`."""
    async def _poll():
        while len(broker.payloads(topic)) <= n:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_poll(), timeout)


async def test_sync_lifecycle_connects_to_broker(broker):
    await mqtt_bridge.sync_lifecycle()
    conn = await broker.wait_for_connect()
    assert conn.client_id.startswith("spooler")


async def test_client_id_is_per_instance_not_a_shared_constant(broker):
    """A shared client id makes two Spooler processes on one broker take over
    each other's session (the broker allows one session per id), which put a
    development copy and a deployed instance in a mutual kick loop. The id the
    broker sees must carry this process's identity."""
    await mqtt_bridge.sync_lifecycle()
    conn = await broker.wait_for_connect()
    assert conn.client_id == f"spooler-bridge-{socket.gethostname()}-{os.getpid()}"


def test_two_spooler_processes_present_different_client_ids(tmp_path):
    """The live failure was across processes: two real Python processes must
    compute different ids from the same code. Each child is a fresh process
    with its own pid (and its own data dir, so nothing in the tree is touched)."""
    repo = Path(__file__).resolve().parents[1]
    script = "import mqtt_bridge; print(mqtt_bridge._client_id)"
    ids = []
    for _ in range(2):
        env = {**os.environ, "DATA_DIR": str(tmp_path)}
        out = subprocess.run(
            [sys.executable, "-c", script], cwd=repo, env=env,
            capture_output=True, text=True, timeout=30, check=True)
        ids.append(out.stdout.strip())
    assert ids[0].startswith("spooler-bridge-")
    assert ids[0] != ids[1], f"two processes share the client id {ids[0]!r}"


# ── bridge_state: thin projection of to_dict() ──────────────────────────────

PROJECTION_KEYS = {"state", "connected", "printing", "nozzle_temp", "nozzle_target",
                   "bed_temp", "bed_target", "chamber_temp", "chamber_target",
                   "fan_part", "fan_aux", "fan_chamber",
                   "progress", "layer", "total_layer", "time_remaining", "time_elapsed",
                   "eta", "filament_mm", "filament_g", "speed_factor", "firmware_version",
                   "filename", "filament_planned_g",
                   # CC printers always carry the stable spool-slot key set
                   # (null until a tray is linked).
                   *{f"spool_tray{tid}_{k}" for tid in range(4) for k in (
                       "name", "vendor", "material", "color", "spool_id",
                       "remaining_g", "remaining_pct", "total_g", "archived",
                       "link_status", "stale")}}


# ── discovery on connect ─────────────────────────────────────────────────────

def test_discovery_topics_match_has_grammar():
    """HA silently ignores configs published outside its discovery-topic
    grammar (homeassistant/<component>/[<node_id>/]<object_id>/config —
    5 or 6 segments total). This was a real bug: an extra namespace level
    made every real config invalid while the tests asserted our own strings."""
    import mqtt_bridge as mb
    for component in ("sensor", "binary_sensor", "camera"):
        topic = mb._discovery_topic(component, "7ff68cf82d3140e49dac6c423c0eb2b5", "nozzle_temp")
        parts = topic.split("/")
        assert parts[0] == "homeassistant" and parts[1] == component
        assert parts[2] == "7ff68cf82d3140e49dac6c423c0eb2b5"   # node_id = the printer
        assert parts[3] == "nozzle_temp" and parts[4] == "config"
        assert len(parts) == 5, f"{topic}: HA accepts 5 segments, got {len(parts)}"

def _register_printer(monkeypatch, **status):
    import state
    from printers.base import PrinterConnection
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.tray_slots = 4          # the base class has none; test printers model a CC
    pr.attrs = {"FirmwareVersion": "1.2.3"}
    pr.status = {"PrintInfo": {"CurrentLayer": 12, "TotalLayer": 100, "RemainTime": 300}, **status}
    monkeypatch.setattr(state, "printers", {"p1": pr})
    return pr


async def test_connect_publishes_retained_discovery_with_device_info(broker, monkeypatch):
    _register_printer(monkeypatch, TempOfNozzle=210, TempTargetNozzle=215, TempOfHotbed=60)
    await mqtt_bridge.sync_lifecycle()

    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/nozzle_temp/config")
    assert cfg.retain
    payload = json.loads(cfg.payload)
    assert payload["name"] == "Nozzle temperature"
    assert payload["state_topic"] == "spooler/p1/state"
    assert "value_json.nozzle_temp" in payload["value_template"]
    assert payload["unique_id"] == "spooler-p1-nozzle_temp"
    assert payload["unit_of_measurement"] == "°C"
    assert payload["device_class"] == "temperature"
    assert payload["device"]["identifiers"] == ["p1"]
    assert payload["device"]["name"] == "Spooler Workshop"
    assert payload["device"]["sw_version"] == "1.2.3"
    assert payload["availability_topic"] == "spooler/bridge/availability"


async def test_connect_announces_the_sensor_set_per_printer(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")   # last thing _announce publishes

    topics = {p.topic for p in broker.topics("homeassistant")}
    for key in ("state", "nozzle_temp", "nozzle_target", "bed_temp", "bed_target",
                "chamber_temp", "progress", "layer", "total_layer", "time_remaining",
                "time_elapsed", "filament_mm", "filament_g", "speed_factor", "firmware_version"):
        assert f"homeassistant/sensor/p1/{key}/config" in topics, key
    for key in ("connected", "printing"):
        assert f"homeassistant/binary_sensor/p1/{key}/config" in topics, key


# ── ETA: the wall-clock finish time, computed server-side ────────────────────

def test_bridge_state_eta_is_the_wall_clock_finish_time():
    """Mirrors the UI's formatFinishAt anchor (now + remaining) on the
    server's clock, as ISO 8601 with the local UTC offset — HA's timestamp
    device class renders it correctly in any timezone."""
    from datetime import datetime, timedelta
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.connected = True
    pr.status = {"PrintInfo": {"Status": 3, "RemainTime": 88 * 60}}
    out = mqtt_bridge.bridge_state(pr.to_dict())
    eta = datetime.fromisoformat(out["eta"])
    expected = datetime.now().astimezone() + timedelta(seconds=88 * 60)
    assert abs((eta - expected).total_seconds()) < 5
    assert eta.tzinfo is not None and eta.utcoffset() is not None


def test_bridge_state_eta_is_none_when_nothing_remains():
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.connected = True
    pr.status = {"PrintInfo": {"Status": 0}}       # idle: remaining reads 0
    assert mqtt_bridge.bridge_state(pr.to_dict())["eta"] is None


async def test_eta_sensor_is_announced_as_a_timestamp(broker, monkeypatch):
    _register_printer(monkeypatch, TempOfNozzle=210)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    cfg = json.loads(broker.payloads("homeassistant/sensor/p1/eta/config")[-1])
    assert cfg["device_class"] == "timestamp"
    assert "value_json.eta" in cfg["value_template"]


# ── fan sensors: announced only for printers whose capabilities declare them ─

async def test_fan_sensors_are_announced_for_printers_that_declare_the_capability(broker, monkeypatch):
    pr = _register_printer(monkeypatch, FanSpeed={"part": 85, "aux": 0, "chamber": 100})
    pr.capabilities = frozenset({"temp_nozzle", "fan_part", "fan_aux", "fan_chamber"})
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    for key in ("fan_part", "fan_aux", "fan_chamber"):
        cfg = await broker.wait_for_publish(f"homeassistant/sensor/p1/{key}/config")
        payload = json.loads(cfg.payload)
        assert payload["unit_of_measurement"] == "%", key
        assert f"value_json.{key}" in payload["value_template"], key
        assert payload["unique_id"] == f"spooler-p1-{key}", key


async def test_fan_sensors_are_absent_without_the_capability(broker, monkeypatch):
    """Raw fan data without the declared capability must not create entities —
    a printer that only reports speed sometimes shouldn't grow fan entities."""
    _register_printer(monkeypatch, FanSpeed={"part": 85})
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    topics = {p.topic for p in broker.topics("homeassistant")}
    assert not [t for t in topics if "/fan_" in t], topics


async def test_off_clear_sweeps_stale_fan_topics_from_a_previous_instance(broker, monkeypatch):
    """A previous instance may have announced fan entities (different code, a
    printer whose capabilities changed) — the registry superset sweeps them
    even though this one never announces them."""
    import aiomqtt

    _register_printer(monkeypatch)      # no fan capabilities in this state
    async with aiomqtt.Client(hostname="127.0.0.1", port=broker.port,
                              identifier="previous-instance") as seed:
        for key in ("fan_part", "fan_chamber"):
            await seed.publish(f"homeassistant/sensor/p1/{key}/config",
                               b'{"name": "stale"}', retain=True, timeout=5.0)
        await asyncio.sleep(0.2)

    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    config_set("mqtt.url", "")
    await mqtt_bridge.sync_lifecycle()

    for key in ("fan_part", "fan_chamber"):
        topic = f"homeassistant/sensor/p1/{key}/config"
        assert broker.payloads(topic)[-1] == b"", f"{topic} (stale) survived the off-clear"


async def test_state_topic_publishes_the_canonical_projection(broker, monkeypatch):
    pr = _register_printer(monkeypatch, TempOfNozzle=210, TempTargetNozzle=215, TempOfHotbed=60)
    pr.status["PrintInfo"].update({"PrintTime": 120, "RemainTime": 300})
    pr.connected = True   # offline printers zero their temps (history, not a reading)
    await mqtt_bridge.sync_lifecycle()

    msg = await broker.wait_for_publish("spooler/p1/state")
    assert msg.retain
    s = json.loads(msg.payload)
    assert set(s) == PROJECTION_KEYS
    assert s["nozzle_temp"] == 210
    assert s["progress"] == 12          # from layers 12/100, computed by to_dict()
    assert s["printing"] is False       # printer is not printing → "idle"
    assert s["firmware_version"] == "1.2.3"
    assert s["time_remaining"] == 300 and s["time_elapsed"] == 120


async def test_state_topic_zeroes_temps_for_an_offline_printer(broker, monkeypatch):
    # An offline printer's last readings are history, not a measurement —
    # the projection must not hand HA a stale 210 °C.
    _register_printer(monkeypatch, TempOfNozzle=210, TempTargetNozzle=215, TempOfHotbed=60)
    await mqtt_bridge.sync_lifecycle()

    msg = await broker.wait_for_publish("spooler/p1/state")
    s = json.loads(msg.payload)
    assert (s["nozzle_temp"], s["nozzle_target"], s["bed_temp"]) == (0, 0, 0)


# ── status_update fan-out: transitions immediate, numerics throttled ────────

async def test_status_update_republishes_on_a_state_transition(broker, monkeypatch):
    pr = _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    first = await broker.wait_for_publish("spooler/p1/state")
    assert json.loads(first.payload)["state"] == "offline"    # announce's initial state

    pr.connected = True                                        # → "idle": a transition
    n = len(broker.payloads("spooler/p1/state"))
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_publish_after(broker, "spooler/p1/state", n)
    assert json.loads(broker.payloads("spooler/p1/state")[-1])["state"] == "idle"


async def test_numeric_changes_are_throttled_to_the_window(broker, monkeypatch):
    monkeypatch.setattr(mqtt_bridge, "NUMERIC_THROTTLE_S", 0.2)
    pr = _register_printer(monkeypatch, TempOfNozzle=210)
    pr.connected = True
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")          # announce
    n = len(broker.payloads("spooler/p1/state"))

    pr.status = {"PrintInfo": {"CurrentLayer": 12, "TotalLayer": 100, "RemainTime": 300},
                 "TempOfNozzle": 215}                          # numeric-only change
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await asyncio.sleep(0.05)
    assert len(broker.payloads("spooler/p1/state")) == n       # suppressed inside the window

    await asyncio.sleep(0.25)                                  # past the window: the next
    pr.status = {"PrintInfo": {"CurrentLayer": 12, "TotalLayer": 100, "RemainTime": 300},
                 "TempOfNozzle": 218}                          # update flushes the latest
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_publish_after(broker, "spooler/p1/state", n)
    assert json.loads(broker.payloads("spooler/p1/state")[-1])["nozzle_temp"] == 218


async def test_a_transition_is_never_throttled_even_inside_the_window(broker, monkeypatch):
    monkeypatch.setattr(mqtt_bridge, "NUMERIC_THROTTLE_S", 60)
    pr = _register_printer(monkeypatch)
    pr.connected = True
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    n = len(broker.payloads("spooler/p1/state"))

    pr.status = {"PrintInfo": {"Status": 2, "Filename": "a.gcode",
                               "CurrentLayer": 1, "TotalLayer": 100}}   # → printing
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_publish_after(broker, "spooler/p1/state", n)
    assert json.loads(broker.payloads("spooler/p1/state")[-1])["printing"] is True


async def test_state_transition_pushes_a_fresh_camera_frame(broker, monkeypatch):
    # A state event is exactly when the picture changes (print start, pause,
    # finish): the frame must arrive with the transition, not one cadence behind.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 60.0)      # cadence silent
    monkeypatch.setattr(mb, "_EVENT_FRAME_COOLDOWN_S", 0.2)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    # The first frame — wait for it to arrive, however slow the runner.
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
    await asyncio.sleep(0.3)                    # the announce frame's window closes
    n = len(broker.payloads("spooler/p1/camera/frame"))
    assert n >= 1

    pr.status["PrintInfo"]["Status"] = 2                   # idle → printing
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_publish_after(broker, "spooler/p1/camera/frame", n, timeout=10.0)
    assert len(broker.payloads("spooler/p1/camera/frame")) == n + 1


async def _first_camera_frame(broker):
    while not broker.payloads("spooler/p1/camera/frame"):
        await asyncio.sleep(0.01)


async def test_state_transition_with_discovery_republish_still_frames(broker, monkeypatch):
    # The event frame must not depend on which publish path the transition
    # takes: when _sync_discovery republishes (announce gap), the early
    # return used to skip the frame entirely.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 60.0)
    monkeypatch.setattr(mb, "_EVENT_FRAME_COOLDOWN_S", 0.2)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    monkeypatch.setattr(mb, "_sync_discovery", lambda pid, d: _true())
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)   # the announce frame
    await asyncio.sleep(0.3)                    # its window closes
    n = len(broker.payloads("spooler/p1/camera/frame"))

    pr.status["PrintInfo"]["Status"] = 2                   # idle → printing
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_publish_after(broker, "spooler/p1/camera/frame", n, timeout=10.0)
    assert len(broker.payloads("spooler/p1/camera/frame")) == n + 1   # via the event path


async def _true():
    return True


async def test_numeric_update_pushes_no_camera_frame(broker, monkeypatch):
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 60.0)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch, TempOfNozzle=210)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    pr.status["PrintInfo"]["Status"] = 2                   # printing
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
    n = len(broker.payloads("spooler/p1/camera/frame"))
    assert n >= 1

    pr.status["TempOfNozzle"] = 215                        # numeric-only change
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await asyncio.sleep(0.1)
    assert len(broker.payloads("spooler/p1/camera/frame")) == n, "no transition, no frame"


# ── camera: frames ride events; a printer between prints rests ──────────────
# The idle camera grabbed every 60 s while camera_hub lingers ~90 s after a
# grab — the stream never closed, the CC2 camera (#21) streamed around the
# clock. Now a state transition carries a fresh frame (and a printer already
# connected when the bridge comes up gets its first frame from the announce),
# a print on the bed refreshes at a configurable cadence, and an idle printer
# takes no scheduled frames at all — its camera stream can close.


async def test_idle_printer_takes_no_scheduled_camera_frames(broker, monkeypatch):
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
    await asyncio.sleep(0.2)                    # announce/first-sight frames settle
    n = len(broker.payloads("spooler/p1/camera/frame"))
    await asyncio.sleep(0.3)                    # several 0.05 s ticks
    assert len(broker.payloads("spooler/p1/camera/frame")) == n, \
        "an idle printer's camera must rest — frames ride the status events"


@pytest.mark.parametrize("status", [2, 6], ids=["printing", "paused"])
async def test_print_camera_cadence_refreshes_while_printing(broker, monkeypatch, status):
    # The config→interval mapping is pinned by the clamp test; shorten the
    # cadence here so the refresh does not need to wait 3 real seconds.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "_print_camera_interval", lambda: 0.1)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    pr.status["PrintInfo"]["Status"] = status           # a print on the bed
    await mqtt_bridge.sync_lifecycle()
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
    n = len(broker.payloads("spooler/p1/camera/frame"))
    await _wait_for_publish_after(broker, "spooler/p1/camera/frame", n, timeout=2.0)
    assert len(broker.payloads("spooler/p1/camera/frame")) == n + 1, \
        f"state {status}: the cadence must refresh the frame"


def test_camera_interval_config_is_clamped_to_sane_bounds():
    # 0 ("off") and unparseable values fall back to the default; anything
    # under 3 s clamps up — the camera is never hammered.
    config_set("mqtt.camera_interval", 0)
    assert mqtt_bridge._print_camera_interval() == mqtt_bridge.DEFAULT_CAMERA_INTERVAL_S
    config_set("mqtt.camera_interval", 1)
    assert mqtt_bridge._print_camera_interval() == 3.0
    config_set("mqtt.camera_interval", 30)
    assert mqtt_bridge._print_camera_interval() == 30.0
    config.clear("mqtt.camera_interval")


async def test_event_storm_coalesces_into_leading_and_trailing_frames(broker, monkeypatch):
    # CC2 status flicker is real (ten events in a row once). Every transition
    # must NOT grab: the first one frames immediately, the rest of the window
    # coalesces, and one trailing frame captures the settled state — at most
    # two grabs per storm, however long it runs.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "_EVENT_FRAME_COOLDOWN_S", 0.3)
    grabs = []
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: grabs.append(url) or b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)   # the announce frame
    await asyncio.sleep(0.5)                                    # its cooldown passes

    for status in (26, 0, 26, 0):                               # idle↔preparing storm
        pr.status["PrintInfo"]["Status"] = status
        state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await asyncio.sleep(0.1)                                    # still inside the window
    n = len(grabs)
    assert n == 2, "announce + the storm's first transition; the rest coalesce"

    await asyncio.sleep(0.7)                                    # cooldown + a tick
    assert len(grabs) == n + 1, "one trailing frame for the settled state"
    await asyncio.sleep(0.3)
    assert len(grabs) == n + 1, "then silence — no per-event grabbing"


# ── Canvas: canonical to_dict["canvas"] projected + discovered ──────────────
# The sensors read only the canonical keys ; raw
# -1/0/1/2 semantics are rendered here, at the presentation layer.

CANVAS_INFO = {
    "active_canvas_id": 0,
    "active_tray_id": 2,
    "auto_refill": False,
    "canvas_list": [{
        "canvas_id": 0, "connected": 1,
        "tray_list": [
            {"tray_id": 0, "status": 1, "brand": "ELEGOO", "filament_code": "0x0001",
             "filament_color": "#FFFFFF", "filament_name": "PLA+", "filament_type": "PLA",
             "min_nozzle_temp": 190, "max_nozzle_temp": 230},
            {"tray_id": 2, "status": 2, "brand": "ELEGOO", "filament_code": "0x0006",
             "filament_color": "#FFFFFF", "filament_name": "PLA Matte", "filament_type": "PLA",
             "min_nozzle_temp": 190, "max_nozzle_temp": 230},
            {"tray_id": 3, "status": 0, "brand": "ELEGOO", "filament_code": "0x0100",
             "filament_color": "#BCBCBC", "filament_name": "PETG", "filament_type": "PETG",
             "min_nozzle_temp": 230, "max_nozzle_temp": 260},
        ],
    }],
}


def test_bridge_state_projects_canvas_canonical_keys():
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.status = {"canvas_info": CANVAS_INFO}
    out = mqtt_bridge.bridge_state(pr.to_dict())
    # tray_id 2 is "Tray 3" (0-based protocol, 1-based screen/entities): the
    # sensor shows what the printer's screen shows.
    assert out["canvas_active_tray"] == 3
    assert out["canvas_tray2_status"] == "active"  # 0/1/2 rendered once, here
    assert out["canvas_tray2_material"] == "PLA"
    assert out["canvas_tray2_brand"] == "ELEGOO"
    assert out["canvas_tray2_color"] == "#FFFFFF"
    assert out["canvas_tray3_status"] == "empty"
    assert out["canvas_tray0_status"] == "loaded"


def test_bridge_state_renders_negative_active_tray_as_none():
    ci = {**CANVAS_INFO, "active_tray_id": -1}
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.status = {"canvas_info": ci}
    out = mqtt_bridge.bridge_state(pr.to_dict())
    assert out["canvas_active_tray"] == "none"     # never invent a tray 0


def test_bridge_state_without_canvas_has_no_canvas_keys():
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.status = {}
    out = mqtt_bridge.bridge_state(pr.to_dict())
    assert not [k for k in out if k.startswith("canvas_")]


async def test_connect_discovers_canvas_entities(broker, monkeypatch):
    _register_printer(monkeypatch, canvas_info=CANVAS_INFO)
    await mqtt_bridge.sync_lifecycle()

    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/canvas_tray2_status/config")
    assert cfg.retain
    payload = json.loads(cfg.payload)
    assert payload["name"] == "Tray 3 status"      # tray_id + 1, like the browser
    assert "value_json.canvas_tray2_status" in payload["value_template"]
    assert payload["unique_id"] == "spooler-p1-canvas_tray2_status"

    topics = {p.topic for p in broker.topics("homeassistant")}
    for key in ("canvas_active_tray", "canvas_tray0_status", "canvas_tray0_material",
                "canvas_tray0_brand", "canvas_tray0_color",
                "canvas_tray2_status", "canvas_tray2_material",
                "canvas_tray3_status", "canvas_tray3_color"):
        assert f"homeassistant/sensor/p1/{key}/config" in topics, key


async def test_no_canvas_no_canvas_discovery(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.topics("homeassistant") if "canvas" in p.topic]


async def test_canvas_arriving_later_still_gets_discovered(broker, monkeypatch):
    pr = _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.topics("homeassistant") if "canvas" in p.topic]

    pr.status["canvas_info"] = CANVAS_INFO          # the 30 s poll lands
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())

    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/canvas_tray2_status/config")
    payload = json.loads(cfg.payload)
    assert payload["name"] == "Tray 3 status"
    # and the fresh state (with the canvas keys) is published right away, not
    # left behind the numeric throttle for the new entities to read as unknown
    async def _state_has_canvas():
        while "canvas_active_tray" not in json.loads(broker.payloads("spooler/p1/state")[-1]):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_state_has_canvas(), 2.0)
    last = json.loads(broker.payloads("spooler/p1/state")[-1])
    assert last["canvas_active_tray"] == 3         # tray_id 2 = "Tray 3" (1-based, like the screen)


# ── tray→Spoolman inventory: spool_trayN_* --------------------------------

TRAY_SPOOLS = [{
    "tray_id": 0, "spool_id": 7, "name": "Elegoo PETG Pro", "vendor": "Elegoo",
    "material": "PETG", "color_hex": "#FF0000", "remaining_g": 250.0,
    "total_g": 1000.0, "remaining_pct": 25, "archived": False,
    "link_status": "ok", "stale": False,
}]


def test_bridge_state_projects_the_tray_spool_inventory():
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.connected = True
    d = pr.to_dict()
    d["tray_slots"] = 4
    d["tray_spools"] = TRAY_SPOOLS

    out = mqtt_bridge.bridge_state(d)

    assert out["spool_tray0_name"] == "Elegoo PETG Pro"
    assert out["spool_tray0_vendor"] == "Elegoo"
    assert out["spool_tray0_material"] == "PETG"
    assert out["spool_tray0_color"] == "#FF0000"
    assert out["spool_tray0_spool_id"] == 7
    assert out["spool_tray0_remaining_g"] == 250.0
    assert out["spool_tray0_remaining_pct"] == 25
    assert out["spool_tray0_total_g"] == 1000.0
    assert out["spool_tray0_archived"] is False
    assert out["spool_tray0_link_status"] == "ok"
    assert out["spool_tray0_stale"] is False


def test_bridge_state_publishes_null_spool_keys_for_unlinked_cc_trays():
    """The entity set is stable: every Canvas slot has well-defined keys even
    when nothing is linked, so a retained config never reads a missing key."""
    out = mqtt_bridge.bridge_state({"tray_slots": 4})
    for tid in range(4):
        assert out[f"spool_tray{tid}_name"] is None
        assert out[f"spool_tray{tid}_remaining_g"] is None
        assert out[f"spool_tray{tid}_link_status"] == "unlinked"


def test_bridge_state_has_no_spool_keys_for_a_printer_without_canvas_slots():
    out = mqtt_bridge.bridge_state({"tray_slots": 0})
    assert not [k for k in out if k.startswith("spool_tray")]


# ── planned filament: the slicer's total for the file on the bed ────────────

def test_bridge_state_projects_planned_filament_and_filename():
    out = mqtt_bridge.bridge_state({
        "printer_type": "cc2", "filename": "benchy.gcode", "filament_planned_g": 53.2})
    assert out["filename"] == "benchy.gcode"
    assert out["filament_planned_g"] == 53.2


def test_bridge_state_planned_filament_is_null_without_metadata():
    out = mqtt_bridge.bridge_state({"printer_type": "cc2"})
    assert out["filename"] == ""
    assert out["filament_planned_g"] is None


async def test_planned_filament_sensor_is_announced(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()

    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/filament_planned_g/config")
    payload = json.loads(cfg.payload)
    assert payload["name"] == "Filament planned"
    assert payload["unit_of_measurement"] == "g"
    assert payload["device_class"] == "weight"
    assert payload["state_class"] == "measurement"
    # HA 0.85 deprecated the json_attributes list and current discovery drops
    # unknown keys, so only the template form selects attributes.
    assert "json_attributes" not in payload
    assert "value_json.filename" in payload["json_attributes_template"]
    assert "| tojson" in payload["json_attributes_template"]
    assert "value_json.filament_planned_g" in payload["value_template"]

    state_msg = await broker.wait_for_publish("spooler/p1/state")
    assert "filament_planned_g" in json.loads(state_msg.payload)


def test_superset_sweeps_the_planned_filament_topic():
    assert ("homeassistant/sensor/p1/filament_planned_g/config"
            in set(mqtt_bridge._superset_discovery_topics("p1")))


def test_nullable_templates_render_the_none_sentinel():
    """A numeric MQTT sensor rejects the string 'unknown' (device_class or
    state_class make it strict) and stays unavailable, logging an error per
    message. HA only maps null to `unknown` when the template renders the
    literal None payload, so 'unknown' must never appear in one."""
    template = mqtt_bridge._template("progress", True)
    assert template == "{{ value_json.progress if value_json.progress is not none else none }}"
    for key in ("eta", "firmware_version", "filament_planned_g"):
        assert "unknown" not in mqtt_bridge._template(key, True), key


def test_discovery_never_uses_the_removed_json_attributes_key():
    """HA deprecated the json_attributes list in 0.85 and current discovery
    drops keys it doesn't know (REMOVE_EXTRA), which silently exposes the whole
    state payload as attributes. Anything selecting attributes has to use
    json_attributes_template."""
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.tray_slots = 4
    pr.status = {"canvas_info": CANVAS_INFO}
    d = pr.to_dict()
    d["tray_spools"] = TRAY_SPOOLS
    seen = 0
    for topic, raw in mqtt_bridge._discovery_messages("p1", d):
        payload = json.loads(raw)
        seen += 1
        assert "json_attributes" not in payload, topic
        if "json_attributes_topic" in payload:
            assert "json_attributes_template" in payload, topic
    assert seen > 20
    # The notification entity is published separately; its payload already is
    # the attribute set, so it keeps the topic but must not use the dead list.
    assert "json_attributes" not in mqtt_bridge._notification_sensor_config()


async def test_spool_tray_entities_are_announced_when_a_tray_is_linked(broker, monkeypatch):
    _register_printer(monkeypatch)
    monkeypatch.setattr(state, "tray_spools", {"p1": TRAY_SPOOLS})
    await mqtt_bridge.sync_lifecycle()

    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/spool_tray0_name/config")
    payload = json.loads(cfg.payload)
    assert payload["name"] == "Tray 1 spool"
    assert payload["unique_id"] == "spooler-p1-spool_tray0_name"
    assert "value_json.spool_tray0_name" in payload["value_template"]
    assert payload["json_attributes_topic"] == "spooler/p1/state"
    assert "json_attributes" not in payload
    attrs = payload["json_attributes_template"]
    assert "| tojson" in attrs
    for name in ("vendor", "material", "color", "spool_id", "archived",
                 "total_g", "link_status", "stale"):
        assert f"'{name}': value_json.spool_tray0_{name}" in attrs, name

    weight = json.loads((await broker.wait_for_publish(
        "homeassistant/sensor/p1/spool_tray0_remaining_g/config")).payload)
    assert weight["device_class"] == "weight"
    assert weight["unit_of_measurement"] == "g"
    # measurement, not total_increasing: a spool swap raises the value
    assert weight["state_class"] == "measurement"

    pct = json.loads((await broker.wait_for_publish(
        "homeassistant/sensor/p1/spool_tray0_remaining_pct/config")).payload)
    assert pct["unit_of_measurement"] == "%"
    assert pct["state_class"] == "measurement"
    # "level", not "remaining %": HA slugifies the % away, which would collide
    # with the grams entity and give this one an _2 entity id.
    assert pct["name"] == "Tray 1 spool level"

    # the stable set: all four slots, not just the linked one
    topics = {p.topic for p in broker.topics("homeassistant")}
    assert "homeassistant/sensor/p1/spool_tray3_name/config" in topics


async def test_no_spool_entities_without_canvas_or_links(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.topics("homeassistant") if "spool_tray" in p.topic]


async def test_spool_entities_arrive_with_a_late_link(broker, monkeypatch):
    pr = _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    monkeypatch.setattr(state, "tray_spools", {"p1": TRAY_SPOOLS})
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())

    await broker.wait_for_publish("homeassistant/sensor/p1/spool_tray0_name/config")


async def test_spool_entities_stay_announced_after_unlink(broker, monkeypatch):
    """Unlinking a tray must not remove or blank the announced entities: they
    stay retained and read "unknown" from the state topic, so user automations
    survive an unlink/relink."""
    _register_printer(monkeypatch)
    monkeypatch.setattr(state, "tray_spools", {"p1": TRAY_SPOOLS})
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("homeassistant/sensor/p1/spool_tray0_name/config")
    before = len(broker.topics("homeassistant"))

    monkeypatch.setattr(state, "tray_spools", {"p1": []})
    await mqtt_bridge.on_tray_map_changed({"printer_id": "p1"})

    # nothing re-announced, nothing cleared on the discovery topics
    assert len(broker.topics("homeassistant")) == before

    async def _state_unlinked():
        while json.loads(broker.payloads("spooler/p1/state")[-1]).get("spool_tray0_name") is not None:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_state_unlinked(), 2.0)
    last = json.loads(broker.payloads("spooler/p1/state")[-1])
    assert last["spool_tray0_name"] is None
    assert last["spool_tray0_link_status"] == "unlinked"


def test_superset_sweeps_the_spool_tray_topics():
    topics = set(mqtt_bridge._superset_discovery_topics("p1"))
    for tid in range(8):
        for suffix in ("name", "remaining_g", "remaining_pct"):
            assert (f"homeassistant/sensor/p1/spool_tray{tid}_{suffix}/config"
                    in topics), (tid, suffix)


async def test_a_tray_link_change_republishes_state_and_discovery_through_the_bus(broker, monkeypatch):
    """Editing the tray table while the printer is offline produces no
    status_update to piggyback on: the bus event is the path."""
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.topics("homeassistant") if "spool_tray" in p.topic]

    # the bus path: ws_handler edits state.tray_map, then publishes the event;
    # the wired spoolman subscriber rebuilds the join from the snapshot.
    import spoolman
    monkeypatch.setattr(state, "tray_map", {"p1": {"0": 7}})
    monkeypatch.setattr(spoolman, "_spool_snapshot", {
        7: {"name": "Elegoo PETG Pro", "vendor": "Elegoo", "material": "PETG",
            "color_hex": "FF0000", "remaining_g": 250.0, "total_g": 1000.0,
            "location": None, "archived": False}})
    monkeypatch.setattr(spoolman, "_spool_snapshot_at", 1.0)
    await state.publish_now("tray_map_changed", printer_id="p1")

    await broker.wait_for_publish("homeassistant/sensor/p1/spool_tray0_name/config")

    async def _state_has_spool():
        while "spool_tray0_name" not in json.loads(broker.payloads("spooler/p1/state")[-1]):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_state_has_spool(), 2.0)


# ── lifecycle: the bridge must start through the REAL startup path ──────────# Not via tests driving the bridge directly (which is why a missing production
# wiring passed 25 tests): channels.wire() is what production runs.

async def test_the_bridge_starts_through_the_real_startup_path(broker, monkeypatch):
    from notify import channels
    import features
    config_set("mqtt.url", "")                      # no broker configured yet
    channels.wire()                                 # what server startup runs
    _register_printer(monkeypatch)
    await asyncio.sleep(0)                          # the startup sync task
    assert broker.connects == []                    # nothing to connect to

    config_set("mqtt.url", f"mqtt://127.0.0.1:{broker.port}")   # config change
    conn = await broker.wait_for_connect()
    assert conn.client_id.startswith("spooler")

    # and the feature flag is a live switch, not a restart requirement:
    # off means off (everything cleared), back on reconnects
    features.set_enabled("mqtt_integration", False)
    await _wait_for_payload(broker, "spooler/bridge/availability", b"")
    features.set_enabled("mqtt_integration", True)
    async def _reconnected():
        while len(broker.connects) < 2:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_reconnected(), 2.0)


async def _wait_for_payload(broker, topic, payload):
    async def _poll():
        while payload not in broker.payloads(topic):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_poll(), 2.0)


# ── availability LWT: the bridge dying must not leave a stale "online" ───────

async def test_lwt_declared_and_offline_fires_when_the_connection_dies(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    conn = await broker.wait_for_connect()
    assert conn.will_topic == "spooler/bridge/availability"
    assert conn.will_payload == b"offline"

    online = await broker.wait_for_publish("spooler/bridge/availability")
    assert online.payload == b"online" and online.retain

    await broker.drop_client()          # bridge dies without a DISCONNECT
    async def _offline_fires():
        while b"offline" not in broker.payloads("spooler/bridge/availability"):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_offline_fires(), 2.0)
    offline = [p for p in broker.publishes
               if p.topic == "spooler/bridge/availability" and p.payload == b"offline"][-1]
    assert offline.retain


async def test_an_idle_bridge_reconnects_when_the_broker_drops_it(broker, monkeypatch):
    # #309: the broker restarts while the printer is idle. Nothing publishes
    # on an idle bridge, so a lost connection must still be noticed and the
    # bridge must log in again by itself, not wait for a Spooler restart.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    _register_printer(monkeypatch)              # idle, no camera: the owner publishes nothing
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/bridge/availability")
    connects = len(broker.connects)

    await broker.drop_client()                  # the broker goes away (restart)

    async def _logged_in_again():
        while len(broker.connects) <= connects:
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_logged_in_again(), 5.0)


# ── turning off: "off means off" — entities vanish, not go stale ────────────

async def test_the_off_clear_empties_are_broker_confirmed(broker, monkeypatch):
    """The off-clear's empties must be QoS-1: publish() then awaits the
    broker's PUBACK, so a completed sweep is confirmed, not guessed with a
    grace sleep. QoS-0 empties left a flush race — the discovery-toggle
    flake: the readiness probe (an early topic's empty) fired while the
    later canvas empties were still in flight."""
    _register_printer(monkeypatch, canvas_info=CANVAS_INFO)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    config_set("mqtt.home_assistant", False)
    # The sweep's LAST topic: when its empty has arrived, the sweep is done.
    await _wait_for_payload(broker, "homeassistant/sensor/p1/spool_tray7_remaining_pct/config", b"")

    cleared = [p for p in broker.publishes if p.topic.startswith("homeassistant/") and p.payload == b""]
    assert cleared, "the off-clear published no empties"
    bad = [(p.topic, p.qos) for p in cleared if p.qos != 1]
    assert not bad, f"non-broker-confirmed empties: {bad}"


async def test_turning_off_empties_every_retained_topic(broker, monkeypatch):
    _register_printer(monkeypatch, canvas_info=CANVAS_INFO)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    announced = sorted({p.topic for p in broker.publishes if p.retain})

    config_set("mqtt.url", "")
    await mqtt_bridge.sync_lifecycle()

    cleared = {p.topic: p for p in broker.publishes if p.payload == b""}
    assert "spooler/bridge/availability" in cleared
    for topic in announced:
        last = cleared.get(topic)
        assert last is not None, f"{topic} was never cleared"
        assert last.retain, f"{topic} was cleared non-retained"


async def test_off_clear_empties_topics_a_previous_instance_published(broker, monkeypatch):
    """The ledger only knows what THIS instance published. A previous run
    (Elli online with Canvas, different code, different state) may have left
    discovery topics on the broker that this one never announces itself —
    observed live 2026-11-27: flipping HA discovery off cleared everything
    the running instance knew about and left every canvas topic retained.
    Off-means-off must empty the registry superset for every printer the
    instance knows, not just the ledger's topics."""
    import aiomqtt

    # a previous instance's leftovers: canvas configs, retained on the broker.
    # NOTE: the printer must be registered BEFORE the first await — conftest
    # wires the real channels, so the fixture's config_set schedules a
    # lifecycle sync that runs at this test's first await and announces
    # whatever state.printers holds at that moment.
    _register_printer(monkeypatch)      # Elli offline, NO canvas in its state
    async with aiomqtt.Client(hostname="127.0.0.1", port=broker.port,
                              identifier="previous-instance") as seed:
        for key in ("canvas_tray0_status", "canvas_tray3_color", "canvas_active_tray"):
            await seed.publish(f"homeassistant/sensor/p1/{key}/config",
                               b'{"name": "stale"}', retain=True, timeout=5.0)
        await asyncio.sleep(0.2)    # let the fake broker record the QoS-0 writes

    await mqtt_bridge.sync_lifecycle()  # connects, announces (no canvas topics)
    await broker.wait_for_publish("spooler/p1/state")

    config_set("mqtt.url", "")
    await mqtt_bridge.sync_lifecycle()  # off: the superset must sweep the stale topics

    for key in ("canvas_tray0_status", "canvas_tray3_color", "canvas_active_tray"):
        topic = f"homeassistant/sensor/p1/{key}/config"
        assert broker.payloads(topic)[-1] == b"", f"{topic} (stale from a previous run) survived the off-clear"


async def test_turning_off_without_a_prior_run_is_a_no_op(broker):
    n = len(broker.publishes)
    config_set("mqtt.url", "")
    await mqtt_bridge.sync_lifecycle()
    assert len(broker.publishes) == n


# ── lifecycle v2 (consolidation): latent holes, red on the current pile ──────
# All three drive the production entry point (sync_lifecycle, what channels'
# hooks call) and assert the broker log — they survive the redesign unchanged.

async def _rebind_broker(b):
    """Stop the fake broker and listen again on the SAME port, so a URL that
    named it keeps naming it (FakeBroker.start picks a fresh port each time)."""
    await b.stop()
    b._server = await asyncio.start_server(b._handle, "127.0.0.1", b.port)


async def test_changing_the_broker_url_reconnects_and_empties_the_old_broker(broker, monkeypatch):
    """Today the running bridge ignores a broker-URL change entirely (the run
    task keeps the hostname it started with). The bridge must treat the URL
    as part of desired state: clear the old broker, announce on the new."""
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()
    await broker.wait_for_publish("spooler/p1/state")

    b2 = fake_mqtt.FakeBroker()
    await b2.start()
    try:
        config_set("mqtt.url", f"mqtt://127.0.0.1:{b2.port}")
        await mqtt_bridge.sync_lifecycle()
        await b2.wait_for_connect()
        await b2.wait_for_publish("spooler/p1/state")
        # the old broker's retained payloads are emptied, not left stale
        await _wait_for_payload(broker, "spooler/p1/state", b"")
        await _wait_for_payload(broker, "spooler/bridge/availability", b"")
    finally:
        config_set("mqtt.url", "")
        await mqtt_bridge.sync_lifecycle()
        await b2.stop()


async def test_turning_off_after_a_url_change_empties_the_broker_the_payloads_live_on(broker, monkeypatch):
    """URL moved to a second broker and the flag turned off in the same
    moment: the clear must target the broker the payloads were published to
    (the old one), never the freshly configured address."""
    import features
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    b2 = fake_mqtt.FakeBroker()
    await b2.start()
    try:
        config_set("mqtt.url", f"mqtt://127.0.0.1:{b2.port}")
        features.set_enabled("mqtt_integration", False)
        await mqtt_bridge.sync_lifecycle()
        await _wait_for_payload(broker, "spooler/p1/state", b"")
        await _wait_for_payload(broker, "spooler/bridge/availability", b"")
    finally:
        features.set_enabled("mqtt_integration", True)
        await mqtt_bridge.sync_lifecycle()
        await b2.stop()


async def test_off_while_the_broker_is_down_clears_when_the_broker_returns(broker, monkeypatch):
    """'Off while the broker is down' keeps the records and must retry the
    clear by itself — without another poke or another stop."""
    monkeypatch.setattr(mqtt_bridge, "_CLEAR_RETRY_S", 0.2, raising=False)
    monkeypatch.setattr(mqtt_bridge, "ACK_TIMEOUT_S", 0.5, raising=False)
    import features
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")

    await broker.stop()                     # broker unreachable at "off" time
    config_set("mqtt.url", "")
    features.set_enabled("mqtt_integration", False)
    await mqtt_bridge.sync_lifecycle()
    await _rebind_broker(broker)            # back up — nobody pokes again
    await _wait_for_payload(broker, "spooler/p1/state", b"")
    await _wait_for_payload(broker, "spooler/bridge/availability", b"")


async def test_poking_without_a_desire_change_keeps_the_loop_responsive(broker, monkeypatch):
    """A poke that changes nothing (the hooks fire schedule() on every
    unrelated feature/config write too) must not starve the event loop: this
    exact shape — nap ends early on an already-set wake without yielding and
    the wake was never consumed — spun the owner hot at 100 % CPU inside the
    serve loop, freezing every other task and timer with it."""
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()
    for _ in range(5):
        await mqtt_bridge.sync_lifecycle()      # desire unchanged: pure pokes
    await asyncio.wait_for(asyncio.sleep(0.5), 3.0)   # the loop must breathe


# ── camera: discovered MQTT camera fed by snapshots while printing ───────────

def _printing_printer(monkeypatch, **status):
    pr = _register_printer(monkeypatch, **status)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    pr.status["PrintInfo"]["Status"] = 2
    return pr


async def test_connect_discovers_the_camera_when_the_printer_has_one(broker, monkeypatch):
    _register_printer(monkeypatch)
    pr = state.printers["p1"]
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()

    cfg = await broker.wait_for_publish("homeassistant/camera/p1/camera/config")
    assert cfg.retain
    payload = json.loads(cfg.payload)
    assert payload["topic"] == "spooler/p1/camera/frame"
    assert payload["unique_id"] == "spooler-p1-camera"
    assert payload["availability_topic"] == "spooler/bridge/availability"


async def test_no_camera_url_no_camera_discovery(broker, monkeypatch):
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.topics("homeassistant") if p.topic.startswith("homeassistant/camera/")]


# ── agnostic core: the HA-discovery toggle gates only the discovery topics ───

async def test_discovery_toggle_off_still_publishes_the_agnostic_core(broker, monkeypatch):
    """With "Publish Home Assistant discovery" off, no homeassistant/ topics
    may exist — but the generic feeds (availability, state, camera frames) are
    the integration's core and keep flowing for any MQTT consumer."""
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    config_set("mqtt.home_assistant", False)
    pr = _register_printer(monkeypatch, canvas_info=CANVAS_INFO)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    try:
        await mqtt_bridge.sync_lifecycle()
        await broker.wait_for_publish("spooler/p1/state")
        await asyncio.wait_for(_first_camera_frame(broker), 10.0)

        assert [p for p in broker.topics("homeassistant")] == [], \
            "the HA toggle must gate every homeassistant/ topic"
        assert broker.payloads("spooler/bridge/availability"), "availability still flows"
        assert broker.payloads("spooler/p1/state"), "state still flows"
        assert broker.payloads("spooler/p1/camera/frame"), "camera frames still flow"
    finally:
        config_set("mqtt.home_assistant", True)


async def test_flipping_the_discovery_toggle_is_a_real_transition(broker, monkeypatch):
    """Off→on of "Publish Home Assistant discovery" while connected rides the
    lifecycle machinery: discovery configs are cleared (off-means-off — HA
    entities vanish rather than linger unmanaged), the generic core keeps
    flowing, and flipping back on re-announces everything."""
    _register_printer(monkeypatch, canvas_info=CANVAS_INFO)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert broker.topics("homeassistant")

    config_set("mqtt.home_assistant", False)
    await mqtt_bridge.sync_lifecycle()
    # The sweep's LAST topic gates readiness: an early topic's empty (the
    # old nozzle_temp probe) races the canvas empties, which publish last.
    await _wait_for_payload(broker, "homeassistant/sensor/p1/spool_tray7_remaining_pct/config", b"")
    ha = {p.topic for p in broker.publishes if p.topic.startswith("homeassistant/")}
    for topic in ha:
        assert broker.payloads(topic)[-1] == b"", f"{topic} was not cleared"
    assert broker.payloads("spooler/p1/state"), "the agnostic core keeps flowing"

    config_set("mqtt.home_assistant", True)
    await mqtt_bridge.sync_lifecycle()
    cfg = await broker.wait_for_publish("homeassistant/sensor/p1/nozzle_temp/config")
    assert cfg.payload != b"" and cfg.retain


async def test_camera_frames_flow_while_printing(broker, monkeypatch):
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg-" + url.encode())
    _printing_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()

    frame = await broker.wait_for_publish("spooler/p1/camera/frame")
    assert frame.payload == b"jpeg-http://192.0.2.5:8080/mjpeg"
    assert frame.retain            # any subscriber join (feature toggle, HA restart) gets the frame


async def test_offline_printer_clears_its_camera_frame(broker, monkeypatch):
    # A retained frame's lifetime is exactly the stream's: when the printer
    # drops, the frame topic is emptied — HA's tile goes dark like the card,
    # never showing a zombie view.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/camera/frame")

    pr.connected = False
    state.publish("status_update", printer_id="p1", printer=pr.to_dict())
    await _wait_for_payload(broker, "spooler/p1/camera/frame", b"")


async def test_off_clear_empties_the_camera_frame_topic(broker, monkeypatch):
    import mqtt_bridge as mb
    import features
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/camera/frame")

    features.set_enabled("mqtt_integration", False)
    try:
        await mqtt_bridge.sync_lifecycle()
        await _wait_for_payload(broker, "spooler/p1/camera/frame", b"")
    finally:
        features.set_enabled("mqtt_integration", True)


async def test_camera_feeds_nothing_while_offline(broker, monkeypatch):
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    grabs = []
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: grabs.append(url) or b"jpeg")
    _register_printer(monkeypatch)          # not connected
    state.printers["p1"].camera_url = "http://192.0.2.5:8080/mjpeg"
    await mqtt_bridge.sync_lifecycle()
    await asyncio.sleep(0.15)
    assert not grabs, "an offline printer gets no frames"



async def test_a_dead_socket_self_heals(broker, monkeypatch):
    # A silently-dead broker connection (no RST — writes never complete, no
    # error surfaces) must not hang the bridge forever: bounded publish
    # timeouts kick the owner into its reconnect cycle, and after the
    # reconnect the flow resumes on the fresh connection.
    import mqtt_bridge as mb
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 0.05)
    monkeypatch.setattr(mb, "PUBLISH_TIMEOUT_S", 0.3, raising=False)
    monkeypatch.setattr(mb, "_print_camera_interval", lambda: 0.1)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    pr.status["PrintInfo"]["Status"] = 2        # printing: the cadence keeps streaming frames
    await mqtt_bridge.sync_lifecycle()
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
    n = len(broker.payloads("spooler/p1/camera/frame"))

    dead_client = mb._client
    import paho.mqtt.client as paho_mqtt
    real_paho_publish = paho_mqtt.Client.publish

    import itertools
    stuck_mids = itertools.count(99)

    class StuckInfo:                    # the packet is queued, never flushed
        rc = 0
        def __init__(self):
            self.mid = next(stuck_mids)
        def is_published(self):
            return False

    def hang_paho_publish(self, *a, **kw):
        if self is dead_client._client:  # the dead socket: below aiomqtt's timeout layer
            return StuckInfo()
        return real_paho_publish(self, *a, **kw)

    monkeypatch.setattr(paho_mqtt.Client, "publish", hang_paho_publish)
    await _wait_for_publish_after(broker, "spooler/p1/camera/frame", n, timeout=15.0)


# ── MQTT notification channel: publish through the integration's connection ──

async def test_publish_notification_sends_the_webhook_schema_json(broker, monkeypatch):
    """Same schema_version-1 field set as the webhook channel — one receiver
    contract. Non-retained: a notification is a transient event, not state."""
    from notify import Notification
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()

    n = Notification("print_complete", "p1", "Bench — Print complete",
                     "benchy.gcode is done.", printer_name="Bench", priority="low")
    await asyncio.to_thread(mqtt_bridge.publish_notification, n)
    msg = await broker.wait_for_publish("spooler/notification")
    assert msg.retain is False
    body = json.loads(msg.payload)
    assert body["schema_version"] == 1
    assert body["event"] == "print_complete" and body["printer"] == "Bench"
    assert body["title"] == "Bench — Print complete" and body["body"] == "benchy.gcode is done."
    assert body["priority"] == "low" and body["has_image"] is False
    assert body["id"] and body["timestamp"]


async def test_notification_image_is_published_before_the_json(broker, monkeypatch):
    """Same-client publish order: when a consumer reacts to the JSON, the
    picture is already on its topic."""
    from notify import Notification
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()

    n = Notification("print_complete", "p1", "T", "B", image=b"jpeg-bytes")
    await asyncio.to_thread(mqtt_bridge.publish_notification, n)
    await broker.wait_for_publish("spooler/notification")
    pubs = [p for p in broker.publishes
            if p.topic in ("spooler/notification", "spooler/notification/image")]
    order = [p.topic for p in pubs]
    assert order.index("spooler/notification/image") < order.index("spooler/notification")
    img = [p for p in pubs if p.topic == "spooler/notification/image"][-1]
    assert img.payload == b"jpeg-bytes" and img.retain is False


async def test_publish_notification_fails_plainly_when_the_connection_is_down(broker, monkeypatch):
    """The channel must never fire-and-forget: a dead broker surfaces as a
    readable error the same way every other channel reports failures."""
    from notify import Notification
    monkeypatch.setattr(mqtt_bridge, "ACK_TIMEOUT_S", 0.2, raising=False)
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()
    await broker.stop()                    # broker gone: the owner is in backoff

    n = Notification("print_complete", "p1", "T", "B")
    with pytest.raises(mqtt_bridge.NotificationPublishError):
        await asyncio.to_thread(mqtt_bridge.publish_notification, n)


async def test_the_notification_channel_reaches_the_broker_through_notifiers(broker, monkeypatch):
    """Assembly: the real channel wiring (notifiers.CHANNELS -> _mqtt_send ->
    the bridge's connection), not a direct call to the internal helper."""
    from notify import notifiers
    from notify import Notification
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_connect()

    n = Notification("test", "p1", "Spooler — test notification", "If you can read this, this channel works.")
    await asyncio.to_thread(notifiers.send, "mqtt", n)
    msg = await broker.wait_for_publish("spooler/notification")
    assert json.loads(msg.payload)["event"] == "test"


async def test_the_notification_channel_reports_failure_when_the_integration_is_off(broker, monkeypatch):
    from notify import notifiers
    from notify import Notification
    config_set("mqtt.url", "")             # integration off: desired None
    with pytest.raises(notifiers.NotifierError):
        notifiers.send("mqtt", Notification("test", "p1", "T", "B"))


# ── the notification sensor: HA's message trigger, wrapped by the bridge ─────

async def test_notification_sensor_discovered_with_the_channel(broker, monkeypatch):
    """With MQTT notifications on, the bridge publishes a ready-made HA
    sensor reading the notification topic: state = the event name (enum),
    the payload's facts as attributes."""
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    cfg = await broker.wait_for_publish("homeassistant/sensor/spooler/notification/config")
    payload = json.loads(cfg.payload)
    assert payload["state_topic"] == "spooler/notification"
    assert payload["value_template"] == "{{ value_json.event }}"
    assert payload["device_class"] == "enum"
    assert "print_started" in payload["options"] and "test" in payload["options"]
    # Every key of the notification payload becomes an attribute; the deleted
    # json_attributes list would no longer narrow anything.
    assert payload["json_attributes_topic"] == "spooler/notification"
    assert "json_attributes" not in payload
    assert payload["availability_topic"] == "spooler/bridge/availability"
    assert payload["device"]["name"] == "Spooler Notifications"


async def test_notification_sensor_not_discovered_when_the_channel_is_off(broker, monkeypatch):
    import features
    features.set_enabled("notify_mqtt", False)
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    assert not [p for p in broker.publishes if p.topic == "homeassistant/sensor/spooler/notification/config"]


async def test_notification_sensor_is_emptied_by_the_off_clear(broker, monkeypatch):
    import features
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("homeassistant/sensor/spooler/notification/config")
    features.set_enabled("mqtt_integration", False)
    try:
        await mqtt_bridge.sync_lifecycle()
        await _wait_for_payload(broker, "homeassistant/sensor/spooler/notification/config", b"")
    finally:
        features.set_enabled("mqtt_integration", True)


async def test_flipping_the_notification_feature_reannounces_the_sensor(broker, monkeypatch):
    import features
    features.set_enabled("notify_mqtt", False)
    _register_printer(monkeypatch)
    await mqtt_bridge.sync_lifecycle()
    await broker.wait_for_publish("spooler/p1/state")
    features.set_enabled("notify_mqtt", True)
    async def _config_arrives():
        while not any(p.payload and p.topic == "homeassistant/sensor/spooler/notification/config"
                      for p in broker.publishes):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(_config_arrives(), 2.0)
    cfg = [p for p in broker.publishes
           if p.topic == "homeassistant/sensor/spooler/notification/config" and p.payload][-1]
    assert json.loads(cfg.payload)["device_class"] == "enum"


def test_every_discovered_entity_in_a_domain_has_a_unique_name(monkeypatch):
    """HA derives the entity id from the name, so two entities of one domain
    with the same name become `_2` twins — the two "Filament used" sensors did.
    A fresh install must never get that pair."""
    d = _register_printer(monkeypatch, canvas_info=CANVAS_INFO).to_dict()
    names = {}
    for topic, raw in mqtt_bridge._discovery_messages("p1", d):
        domain = topic.split("/")[1]
        names.setdefault(domain, []).append(json.loads(raw)["name"])
    for domain, found in names.items():
        assert len(found) == len(set(found)), f"{domain} has duplicate names: {found}"


def test_discovery_config_is_ha_quality():
    """Units, device classes, state classes and icons: HA should render every
    entity as a first-class citizen — duration switchable in more-info,
    weight with proper class, themed icons."""
    from printers.base import PrinterConnection
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.connected = True
    pr.attrs = {"FirmwareVersion": "1.2.3"}
    pr.status = {"PrintInfo": {"CurrentLayer": 12, "TotalLayer": 100, "RemainTime": 300}}
    d = pr.to_dict()
    payloads = {t.split("/")[1] + "/" + t.split("/")[3]:
                json.loads(p) for t, p in mqtt_bridge._discovery_messages("p1", d)}
    tr = payloads["sensor/time_remaining"]
    assert tr["device_class"] == "duration" and tr["unit_of_measurement"] == "s"
    fg = payloads["sensor/filament_g"]
    assert fg["device_class"] == "weight" and fg["state_class"] == "total_increasing"
    fm = payloads["sensor/filament_mm"]
    assert fm["state_class"] == "total_increasing" and fm["icon"] == "mdi:tape-measure"
    # the two filament sensors must not share a name (HA appends _2 to the second)
    assert fm["name"] == "Filament used (mm)" and fg["name"] == "Filament used"
    assert payloads["sensor/time_remaining"]["icon"] == "mdi:timer"
    assert payloads["sensor/speed_factor"]["icon"] == "mdi:speedometer"
    assert payloads["sensor/firmware_version"]["icon"] == "mdi:chip"
    assert payloads["binary_sensor/connected"]["device_class"] == "connectivity"
    assert payloads["binary_sensor/printing"]["icon"] == "mdi:printer-3d"
    # the Status sensor is an enum: HA renders the possible values in more-info
    st = payloads["sensor/state"]
    assert st["device_class"] == "enum"
    assert st["options"] == ["offline", "idle", "preparing", "printing", "pausing",
                             "paused", "stopping", "complete", "cancelled", "error", "unknown"]


def test_status_options_match_the_display_state_contract():
    """The enum's option list must be exactly the display states
    classify_display_state() can produce — the two lists drift together."""
    import printers.base as base_mod
    from printers.base import classify_display_state
    produced = {classify_display_state(True, code)
                for code in [*base_mod._DISPLAY_STATE_BY_CODE, None]}
    produced |= {"offline", "unknown"}          # not connected / unmapped code
    produced |= {"preparing"}                    # busy_between_prints + code 0
    assert set(mqtt_bridge.STATE_OPTIONS) == produced


async def test_camera_first_grab_is_due_on_a_fresh_boot(broker, monkeypatch):
    # time.monotonic() counts from HOST boot: a freshly booted print server
    # can be younger than the print cadence, and the first grab must still be
    # due (CI runners are ephemeral VMs — this flaked exactly there).
    import mqtt_bridge as mb
    import types
    monkeypatch.setattr(mb, "time", types.SimpleNamespace(monotonic=lambda: 30.0))
    monkeypatch.setattr(mb, "CAMERA_INTERVAL_S", 60.0)
    monkeypatch.setattr(mb, "grab_jpeg", lambda url, timeout=5.0: b"jpeg")
    pr = _register_printer(monkeypatch)
    pr.connected = True
    pr.camera_url = "http://192.0.2.5:8080/mjpeg"
    pr.status["PrintInfo"]["Status"] = 2                   # printing: the tick cadence applies
    await mqtt_bridge.sync_lifecycle()
    await asyncio.wait_for(_first_camera_frame(broker), 10.0)
