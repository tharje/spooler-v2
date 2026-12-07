"""power_vendors.py — vendor adapters for power buttons.

Contract tests: a loopback HTTP server plays the real vendor endpoints
(Home Assistant REST, Shelly Gen1 and Gen2), so the request shapes and the
response parsing are checked against the documented protocol, not against
strings this module itself produced.
"""

import json

import pytest

import power_vendors
from fake_vendor import serve


@pytest.fixture()
def vendor():
    with serve() as fake:
        yield fake


# ── Detection: GET-only probes, in order HA → Shelly Gen2 → Gen1 ──────────────

def test_detect_finds_home_assistant(vendor):
    vendor.routes["/api/config"] = (200, {"location_name": "Home", "version": "2026.11.0"})
    creds = power_vendors.Credentials(token="tok")
    assert power_vendors.detect(vendor.base, creds) == "home_assistant"
    assert vendor.calls == [{"method": "GET", "path": "/api/config", "body": None,
                             "authorization": "Bearer tok"}]


def test_detect_finds_shelly_gen2(vendor):
    vendor.routes["/rpc/Shelly.GetDeviceInfo"] = (
        200, {"id": "shellyplus1-abc", "app": "Plus1", "gen": 2})
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) == "shelly_gen2"


def test_detect_falls_back_to_shelly_gen1(vendor):
    vendor.routes["/shelly"] = (200, {"type": "SHSW-1", "mac": "AA:BB:CC:DD:EE:FF"})
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) == "shelly_gen1"


def test_detect_prefers_gen2_over_gen1(vendor):
    vendor.routes["/rpc/Shelly.GetDeviceInfo"] = (200, {"id": "x", "gen": 2})
    vendor.routes["/shelly"] = (200, {"type": "SHSW-1"})
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) == "shelly_gen2"


def test_detect_returns_none_for_something_else(vendor):
    vendor.routes["/"] = (200, {"hello": "world"})
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) is None


def test_detect_returns_none_when_nothing_answers():
    # Port 9 (discard) on loopback refuses connections.
    assert power_vendors.detect("http://127.0.0.1:9", power_vendors.Credentials()) is None


def test_detect_needs_a_base_url():
    with pytest.raises(power_vendors.VendorError):
        power_vendors.detect("", power_vendors.Credentials())


# ── Targets: what the admin picks from ───────────────────────────────────────

def test_list_targets_lists_home_assistant_switches(vendor):
    vendor.routes["/api/states"] = (200, [
        {"entity_id": "light.kitchen", "state": "on",
         "attributes": {"friendly_name": "Kitchen light"}},
        {"entity_id": "switch.printer_plug", "state": "off",
         "attributes": {"friendly_name": "Printer plug"}},
        {"entity_id": "sensor.temp", "state": "21",
         "attributes": {"friendly_name": "Temp"}},
    ])
    creds = power_vendors.Credentials(token="tok")
    assert power_vendors.list_targets("home_assistant", vendor.base, creds) == [
        {"id": "switch.printer_plug", "name": "Printer plug"}]
    assert vendor.calls[0]["authorization"] == "Bearer tok"


def test_list_targets_falls_back_to_the_entity_id_as_a_name(vendor):
    vendor.routes["/api/states"] = (200, [
        {"entity_id": "switch.plug", "state": "off", "attributes": {}}])
    got = power_vendors.list_targets("home_assistant", vendor.base,
                                     power_vendors.Credentials(token="t"))
    assert got == [{"id": "switch.plug", "name": "switch.plug"}]


def test_list_targets_lists_shelly_gen2_switch_channels(vendor):
    vendor.routes["/rpc/Shelly.GetComponents"] = (200, {
        "components": [
            {"key": "switch:0", "config": {"id": 0, "name": "Printer"}},
            {"key": "switch:1", "config": {"id": 1, "name": ""}},
            {"key": "input:0"},
        ],
        "cfg_rev": 3,
    })
    got = power_vendors.list_targets("shelly_gen2", vendor.base,
                                     power_vendors.Credentials())
    assert got == [{"id": "0", "name": "Printer"}, {"id": "1", "name": "Switch 2"}]


def test_list_targets_lists_shelly_gen1_relays(vendor):
    vendor.routes["/status"] = (200, {"relays": [{"ison": False}, {"ison": True}]})
    got = power_vendors.list_targets("shelly_gen1", vendor.base,
                                     power_vendors.Credentials())
    assert got == [{"id": "0", "name": "Relay 1"}, {"id": "1", "name": "Relay 2"}]


def test_list_targets_explains_a_401(vendor):
    vendor.routes["/api/states"] = (401, {"message": "unauthorized"})
    with pytest.raises(power_vendors.VendorError, match="credentials"):
        power_vendors.list_targets("home_assistant", vendor.base,
                                   power_vendors.Credentials())


def test_list_targets_rejects_an_unknown_vendor(vendor):
    with pytest.raises(power_vendors.VendorError):
        power_vendors.list_targets("tasmota", vendor.base, power_vendors.Credentials())


# ── Reading the state: a poll, so a failure is "unknown", not an error ───────

def test_read_state_home_assistant(vendor):
    vendor.routes["/api/states/switch.plug"] = (
        200, {"entity_id": "switch.plug", "state": "on", "attributes": {}})
    creds = power_vendors.Credentials(token="tok")
    assert power_vendors.read_state("home_assistant", vendor.base, "switch.plug", creds) == "on"
    assert vendor.calls[0]["path"] == "/api/states/switch.plug"
    assert vendor.calls[0]["authorization"] == "Bearer tok"


def test_read_state_shelly_gen2(vendor):
    vendor.routes["/rpc/Switch.GetStatus"] = (200, {"id": 0, "output": True})
    assert power_vendors.read_state("shelly_gen2", vendor.base, "0",
                                    power_vendors.Credentials()) == "on"
    assert "id=0" in vendor.calls[0]["path"]


def test_read_state_shelly_gen1(vendor):
    vendor.routes["/status"] = (200, {"relays": [{"ison": False}, {"ison": True}]})
    assert power_vendors.read_state("shelly_gen1", vendor.base, "1",
                                    power_vendors.Credentials()) == "on"
    assert power_vendors.read_state("shelly_gen1", vendor.base, "0",
                                    power_vendors.Credentials()) == "off"


def test_read_state_is_unknown_when_the_body_says_nothing(vendor):
    vendor.routes["/api/states/switch.plug"] = (200, {"entity_id": "switch.plug"})
    assert power_vendors.read_state("home_assistant", vendor.base, "switch.plug",
                                    power_vendors.Credentials()) is None


def test_read_state_is_unknown_when_the_switch_is_offline():
    assert power_vendors.read_state("home_assistant", "http://127.0.0.1:9", "switch.plug",
                                    power_vendors.Credentials()) is None


def test_read_state_is_unknown_for_a_missing_channel(vendor):
    vendor.routes["/status"] = (200, {"relays": [{"ison": True}]})
    assert power_vendors.read_state("shelly_gen1", vendor.base, "7",
                                    power_vendors.Credentials()) is None


# ── Actions: toggle (manual press) and the deterministic turn_off ────────────

def test_toggle_home_assistant_posts_the_entity(vendor):
    vendor.routes["/api/services/switch/toggle"] = (200, [
        {"entity_id": "switch.plug", "state": "off", "attributes": {}}])
    creds = power_vendors.Credentials(token="tok")
    res = power_vendors.toggle("home_assistant", vendor.base, "switch.plug", creds)
    assert res["state"] == "off" and res["status"] == 200
    assert vendor.calls[0]["method"] == "POST"
    assert json.loads(vendor.calls[0]["body"]) == {"entity_id": "switch.plug"}
    assert vendor.calls[0]["authorization"] == "Bearer tok"


def test_toggle_home_assistant_without_a_state_is_unknown(vendor):
    vendor.routes["/api/services/switch/toggle"] = (200, [])
    res = power_vendors.toggle("home_assistant", vendor.base, "switch.plug",
                               power_vendors.Credentials(token="tok"))
    assert res["state"] is None


def test_turn_off_home_assistant_uses_the_deterministic_service(vendor):
    vendor.routes["/api/services/switch/turn_off"] = (200, [
        {"entity_id": "switch.plug", "state": "off", "attributes": {}}])
    res = power_vendors.turn_off("home_assistant", vendor.base, "switch.plug",
                                 power_vendors.Credentials(token="tok"))
    assert res["state"] == "off"
    assert vendor.calls[0]["path"] == "/api/services/switch/turn_off"
    assert json.loads(vendor.calls[0]["body"]) == {"entity_id": "switch.plug"}


def test_toggle_shelly_gen2_reads_the_new_state_from_was_on(vendor):
    vendor.routes["/rpc/Switch.Toggle"] = (200, {"was_on": True})
    res = power_vendors.toggle("shelly_gen2", vendor.base, "0", power_vendors.Credentials())
    assert res["state"] == "off"
    assert vendor.calls[0]["path"] == "/rpc/Switch.Toggle?id=0"


def test_turn_off_shelly_gen2_sets_the_channel_off(vendor):
    vendor.routes["/rpc/Switch.Set"] = (200, {"was_on": True})
    res = power_vendors.turn_off("shelly_gen2", vendor.base, "0", power_vendors.Credentials())
    assert res["state"] == "off"
    assert vendor.calls[0]["path"] == "/rpc/Switch.Set?id=0&on=false"


def test_toggle_shelly_gen1_uses_the_relay_toggle(vendor):
    vendor.routes["/relay/0"] = (200, {"ison": True})
    res = power_vendors.toggle("shelly_gen1", vendor.base, "0", power_vendors.Credentials())
    assert res["state"] == "on"
    assert vendor.calls[0]["path"] == "/relay/0?turn=toggle"


def test_turn_off_shelly_gen1_uses_the_relay_off(vendor):
    vendor.routes["/relay/0"] = (200, {"ison": False})
    res = power_vendors.turn_off("shelly_gen1", vendor.base, "0", power_vendors.Credentials())
    assert res["state"] == "off"
    assert vendor.calls[0]["path"] == "/relay/0?turn=off"


def test_an_action_explains_a_401(vendor):
    vendor.routes["/api/services/switch/toggle"] = (401, {"message": "unauthorized"})
    with pytest.raises(power_vendors.VendorError, match="credentials"):
        power_vendors.toggle("home_assistant", vendor.base, "switch.plug",
                             power_vendors.Credentials())


def test_an_action_rejects_an_unknown_vendor(vendor):
    with pytest.raises(power_vendors.VendorError):
        power_vendors.turn_off("tasmota", vendor.base, "0", power_vendors.Credentials())


def test_detect_names_home_assistant_that_wants_a_token(vendor):
    """Without a token Home Assistant answers 401 on /api/config — the path is
    still the vendor's fingerprint, so name it instead of saying nothing."""
    vendor.routes["/api/config"] = (401, {"message": "401: Unauthorized"})
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) == "home_assistant"


def test_detect_stays_ambiguous_when_every_probe_wants_credentials(vendor):
    """A protected Shelly 401s all three probes; guessing one vendor would be
    wrong, so the admin picks from the dropdown."""
    for path in ("/api/config", "/rpc/Shelly.GetDeviceInfo", "/shelly"):
        vendor.routes[path] = (401, b"")
    assert power_vendors.detect(vendor.base, power_vendors.Credentials()) is None


# ── Credentials stay with the vendor that uses them ──────────────────────────

def test_a_shelly_never_receives_the_bearer_token(vendor):
    vendor.routes["/rpc/Switch.Toggle"] = (200, {"was_on": True})
    creds = power_vendors.Credentials(token="ha-token", username="admin", password="pw")
    power_vendors.toggle("shelly_gen2", vendor.base, "0", creds)
    assert not (vendor.calls[0]["authorization"] or "").startswith("Bearer")


def test_home_assistant_never_receives_basic_auth(vendor):
    vendor.routes["/api/states/switch.plug"] = (
        200, {"entity_id": "switch.plug", "state": "on"})
    creds = power_vendors.Credentials(token="tok", username="admin", password="pw")
    power_vendors.read_state("home_assistant", vendor.base, "switch.plug", creds)
    assert vendor.calls[0]["authorization"] == "Bearer tok"


def test_detection_offers_shelly_credentials_only_to_a_shelly(vendor):
    vendor.routes["/api/config"] = (200, {"location_name": "Home"})
    creds = power_vendors.Credentials(token="tok", username="admin", password="pw")
    power_vendors.detect(vendor.base, creds)
    # Home Assistant is probed first; it must only see the bearer token.
    assert vendor.calls[0]["path"] == "/api/config"
    assert vendor.calls[0]["authorization"] == "Bearer tok"
