"""power.py — switch the plug off after a print, once the nozzle has cooled.

A channel (wired in channels.py): it subscribes to the bus and keeps one small
state machine per auto-off power button. The printer core knows nothing about
it; the only coupling is the events it reads and the vendor adapter it calls.

Why the nozzle and not the bed: switching off stops the hotend fan, and a hot
nozzle risks heat creep and a clog. The bed cools safely on its own.

Timing is read through `_now()` (monotonic seconds) so tests can move the
clock without sleeping.
"""

import asyncio
import logging
import time

import buttons
import features
import power_vendors
import state
from push import load_notif_settings

log = logging.getLogger(__name__)

SETTLE_S = 30.0          # idle + cool must hold this long before the delay starts
RETRY_S = 60.0           # between attempts
MAX_ATTEMPTS = 3
DEFAULT_DELAY_MIN = 5
DEFAULT_THRESHOLD = 50.0

# One machine per (printer_id, button_id).
# {"state", "cool_since", "fire_at", "attempts", "last_error", "delay_min"}
_machines: dict[tuple[str, str], dict] = {}

ARMED = "armed"                  # a print ended; waiting for the nozzle
COOLING = "cooling"              # cool and idle; waiting out the delay
SWITCHING = "switching_off"      # the turn_off request is in flight


def _now() -> float:
    """Monotonic clock, replaceable in tests."""
    return time.monotonic()


def _threshold() -> float:
    try:
        value = load_notif_settings().get("nozzle_cooled", {}).get("threshold", DEFAULT_THRESHOLD)
        return float(value)
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD


def _eligible(button: dict) -> bool:
    """Auto-off needs a power button on a built-in vendor: only those have a
    deterministic turn_off and a readable target."""
    return (button.get("kind") == "power"
            and bool(button.get("auto_off"))
            and (button.get("vendor") or "custom") != "custom")


def state_for(button_id: str) -> str | None:
    """The pending state a client shows on the power button, or None."""
    for (_pid, bid), machine in _machines.items():
        if bid == button_id:
            return machine["state"]
    return None


def pending() -> dict:
    """A snapshot for tests and diagnostics: {(printer_id, button_id): machine}."""
    return {key: dict(machine) for key, machine in _machines.items()}


def reset() -> None:
    """Forget every machine (tests, and a re-wire)."""
    _machines.clear()


def wire() -> None:
    """Subscribe to the bus. Called from channels.wire(), never at import."""
    state.subscribe("print_complete", _on_print_end)
    state.subscribe("print_cancelled", _on_print_end)
    state.subscribe("print_error", _on_print_end)
    state.subscribe("status_update", _on_status)
    state.subscribe("button_pressed", _on_button_pressed)
    state.subscribe("buttons_changed", _on_buttons_changed)
    state.subscribe("startup_complete", _on_startup)


async def _on_startup(_payload: dict) -> None:
    """The server is up: read the switches once (see refresh_states)."""
    await refresh_states()


async def refresh_states() -> None:
    """Read every built-in vendor button's switch once.

    The switch is the source of truth, so nothing is persisted: a restart (or a
    plug flipped while Spooler was down) would otherwise leave the card saying
    "state unknown" until the button is pressed. Runs on the startup_complete
    event (and can be called after a reconnect); a Custom button has no
    readable state and is skipped.
    """
    loop = asyncio.get_running_loop()
    for button in buttons.list_buttons():
        vendor = str(button.get("vendor") or "custom")
        if button.get("kind") != "power" or vendor == "custom":
            continue
        creds = buttons.credentials_for(button)
        try:
            current = await loop.run_in_executor(
                None, power_vendors.read_state, vendor, button.get("base_url"),
                str(button.get("target") or ""), creds)
        except power_vendors.VendorError as e:
            log.debug("[Power] %s: could not read the switch state (%s)",
                      button.get("label"), e)
            continue
        except Exception as e:
            log.debug("[Power] %s: could not read the switch state (%s: %s)",
                      button.get("label"), type(e).__name__, e)
            continue
        if not current:
            continue
        buttons.set_state(button["id"], current)
        log.info("[Power] %s: switch is %s", button.get("label"), current)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"], "state": current,
        })


async def _on_print_end(payload: dict) -> None:
    """Arm on a print that the printer ended by itself. A cancel Spooler sent
    is a deliberate user action, not a finished print to power down after."""
    if not features.is_enabled("webhook_buttons"):
        return
    if payload.get("event") == "print_cancelled" and payload.get("data", {}).get("initiated_by") == "spooler":
        return
    printer_id = payload.get("printer_id") or ""
    for button in buttons.list_buttons():
        if button.get("placement") != printer_id or not _eligible(button):
            continue
        key = (printer_id, button["id"])
        machine = _machines.get(key)
        if machine is not None and machine["state"] is not None:
            continue                      # already waiting; a second event changes nothing
        _machines[key] = {
            "state": ARMED,
            "cool_since": None,
            "fire_at": None,
            "attempts": 0,
            "last_error": None,
            "delay_min": button.get("auto_off_delay_min") or DEFAULT_DELAY_MIN,
        }
        log.info("[Power] %s: auto-off armed after %s", button.get("label"), payload.get("event"))
        await _broadcast(button["id"], ARMED)


async def _on_status(payload: dict) -> None:
    """Advance every machine that belongs to this printer."""
    printer_id = payload.get("printer_id") or ""
    facts = payload.get("printer") or {}
    for key in [k for k in _machines if k[0] == printer_id]:
        machine = _machines.get(key)
        if machine is None:
            continue
        button = buttons.get_button(key[1])
        if button is None or not _eligible(button):
            await _disarm(key, "the button changed")
            continue
        if not facts.get("connected"):
            await _disarm(key, "the printer disconnected")
            continue
        display_state = facts.get("state")
        if display_state in ("printing", "paused"):
            # A new print started: the user wants the printer on.
            await _disarm(key, "a new print started")
            continue
        if display_state != "idle":
            # "busy"/"preparing" right after a print ends is the printer
            # retracting and cooling, not a new job. Wait it out instead of
            # disarming on a transient — the safety is that nothing fires
            # until the printer is genuinely idle.
            continue
        try:
            nozzle = float(facts.get("nozzle_temp") or 0)
        except (TypeError, ValueError):
            nozzle = 0.0
        threshold = _threshold()
        if machine["state"] == ARMED:
            if nozzle > threshold:
                machine["cool_since"] = None
                continue
            if machine["cool_since"] is None:
                machine["cool_since"] = _now()
                continue
            if _now() - machine["cool_since"] < SETTLE_S:
                continue
            machine["state"] = COOLING
            machine["fire_at"] = _now() + machine["delay_min"] * 60
            log.info("[Power] %s: nozzle at %.0f °C, switching off in %d min",
                     button.get("label"), nozzle, machine["delay_min"])
            await _broadcast(button["id"], COOLING)
        elif machine["state"] == COOLING:
            if nozzle > threshold:
                machine["state"] = ARMED
                machine["cool_since"] = None
                machine["fire_at"] = None
                log.info("[Power] %s: nozzle heated again, auto-off re-armed", button.get("label"))
                await _broadcast(button["id"], ARMED)
                continue
            if _now() >= machine["fire_at"]:
                await _fire(key, button, nozzle)


async def _fire(key: tuple[str, str], button: dict, nozzle: float) -> None:
    """One turn_off attempt. Success clears the machine; a failure retries."""
    machine = _machines[key]
    machine["state"] = SWITCHING
    await _broadcast(button["id"], SWITCHING)
    error = None
    vendor = str(button.get("vendor") or "")
    base_url = button.get("base_url")
    target = str(button.get("target") or "")
    creds = buttons.credentials_for(button)
    try:
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: power_vendors.turn_off(vendor, base_url, target, creds))
    except power_vendors.VendorError as e:
        error = str(e)
    except Exception as e:                    # never let one button take the channel down
        error = f"{type(e).__name__}: {e}"
    if error is None:
        log.info("[Power] %s: switched off after cooldown", button.get("label"))
        buttons.set_state(button["id"], "off")
        _expect_offline(key[0])
        _machines.pop(key, None)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"],
            "state": "off", "auto_off_state": None,
        })
        state.publish("auto_power_off", printer_id=key[0], data={"temp": nozzle})
        return
    machine["attempts"] += 1
    machine["last_error"] = error
    if machine["attempts"] >= MAX_ATTEMPTS:
        log.warning("[Power] %s: could not switch off after %d attempts (%s)",
                    button.get("label"), machine["attempts"], error)
        _machines.pop(key, None)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"], "auto_off_state": None,
        })
        return
    machine["state"] = COOLING
    machine["fire_at"] = _now() + RETRY_S
    log.warning("[Power] %s: switch-off failed (%s), retrying in %d s",
                button.get("label"), error, RETRY_S)
    await _broadcast(button["id"], COOLING)


def _expect_offline(printer_id: str) -> None:
    """The printer is about to go offline because we switched it off: the
    delayed 'printer offline' notice is noise, not news."""
    printer = state.printers.get(printer_id)
    if printer is not None:
        printer._expected_offline_until = _now() + 15 * 60


async def cancel(button_id: str, reason: str = "cancelled by the user") -> bool:
    """Drop a pending switch-off for this button. Returns whether one was pending.

    The button press goes through here instead of firing the switch while a
    switch-off is pending: a pulsating power button means "cancel that", not
    "toggle the plug now"."""
    keys = [key for key in _machines if key[1] == button_id]
    for key in keys:
        await _disarm(key, reason)
    return bool(keys)


async def _on_button_pressed(payload: dict) -> None:
    """A manual press is a deliberate action: stop any pending switch-off."""
    button_id = payload.get("data", {}).get("button_id") or ""
    for key in [k for k in _machines if k[1] == button_id]:
        await _disarm(key, "the button was pressed")


async def _on_buttons_changed(_payload: dict) -> None:
    """A save or delete can retarget or remove a button: nothing pending
    survives that."""
    for key in list(_machines):
        await _disarm(key, "the button was changed")


async def _disarm(key: tuple[str, str], reason: str) -> None:
    machine = _machines.pop(key, None)
    if machine is None:
        return
    log.info("[Power] auto-off cancelled for %s (%s)", key[1], reason)
    await state.broadcast_to_browsers({
        "type": "button_state", "button_id": key[1], "auto_off_state": None,
    })


async def _broadcast(button_id: str, auto_off_state: str | None) -> None:
    await state.broadcast_to_browsers({
        "type": "button_state", "button_id": button_id,
        "auto_off_state": auto_off_state,
    })
