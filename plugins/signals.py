"""The signals a plugin may register for, and the one version that goes with them.

A name is namespaced by what it announces: ``lifecycle:`` for the core's own
moments, ``event:`` for a printer or system occurrence, ``action:`` for
something the plugin itself offers (a settings test, a card button), and
``check:`` for a decision the core asks before an action. The registry is data
only and imports nothing from this project.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The plugin API version these names belong to. Bumped only with a breaking change.
API_VERSION = 1

LIFECYCLE: frozenset[str] = frozenset({
    "install", "upgrade", "uninstall", "start", "stop", "suspend", "resume",
    "settings_changed", "printers_changed", "capabilities_changed",
})

#: Occurrences, not state (the draft's §4): read `core.prints`/`core.printers`
#: for the details. `status_update` is deliberately absent: it is a frame
#: stream, and a plugin follows printer state through `core.printers.on_change`.
EVENTS: frozenset[str] = frozenset({
    "print_started", "print_paused", "print_complete", "print_cancelled", "print_error",
    "print_ended", "filament_runout", "layer_reached", "button_pressed", "nozzle_cooled",
    "bed_cooled", "printer_online", "printer_offline", "startup_complete",
    "tray_map_changed", "tray_inventory_updated",
})

#: Checks the core asks a plugin to answer before an action. Checks have their
#: own contract (not the UI slot contract); `print_start` is contract 1.
CHECKS: frozenset[str] = frozenset({"print_start"})

ACTION_RE = re.compile(r"[a-z0-9](?:[a-z0-9_.-]{0,38}[a-z0-9])?")


@dataclass(frozen=True)
class Signal:
    """One registry entry: the payload version and the keys it must carry."""

    version: int = 1
    required: tuple[str, ...] = ()


#: The data keys each event's publisher always sends. Every printer event names
#: the printer; the occurrence's own details are in `data` and a plugin re-reads
#: `core.prints`/`core.printers` for anything it needs. Kept deliberately small:
#: adding a key later is compatible, requiring one is a contract change.
EVENT_REQUIRED: dict[str, tuple[str, ...]] = {
    **{name: ("printer_id",) for name in EVENTS},
    "startup_complete": (),
}


#: Every signal with its payload version. Lifecycle payloads always name the
#: plugin; event payloads are the bus envelope (ids and minimal context).
SIGNALS: dict[str, Signal] = {
    **{f"lifecycle:{n}": Signal(required=("plugin_id",)) for n in LIFECYCLE},
    **{f"event:{n}": Signal(required=EVENT_REQUIRED[n]) for n in EVENTS},
    **{f"check:{n}": Signal(required=("printer_id", "source")) for n in CHECKS},
}


class UnknownSignal(ValueError):
    """A name that is not in the registry, or a payload of the wrong version."""


class BadPayload(ValueError):
    """A payload missing a key the signal's registry entry requires."""


def validate(name: str) -> str:
    """Return the signal name unchanged, or raise `UnknownSignal` with the reason."""
    if not isinstance(name, str):
        raise UnknownSignal("a signal name must be a string")
    prefix, _, rest = name.partition(":")
    if prefix == "lifecycle":
        if rest in LIFECYCLE:
            return name
        raise UnknownSignal(f"no lifecycle signal {rest!r}")
    if prefix == "event":
        if rest in EVENTS:
            return name
        raise UnknownSignal(f"no event {rest!r}")
    if prefix == "check":
        if rest in CHECKS:
            return name
        raise UnknownSignal(f"no check {rest!r}")
    if prefix == "action":
        if ACTION_RE.fullmatch(rest):
            return name
        raise UnknownSignal(
            f"invalid action name {rest!r}: lowercase letters, digits, '_', '.' and '-'")
    raise UnknownSignal(
        f"{name!r} is not namespaced: use lifecycle:<name>, event:<name>, "
        f"check:<name> or action:<name>")


def signal(name: str) -> Signal:
    """The registry entry for a valid name."""
    validate(name)
    return SIGNALS[name]


def validate_payload(name: str, payload: dict) -> None:
    """Refuse a payload missing a key the signal's registry entry requires."""
    entry = SIGNALS[validate(name)]
    missing = [key for key in entry.required if key not in payload]
    if missing:
        raise BadPayload(f"{name} needs {', '.join(missing)} in its payload")
