"""The capability registry: the names a driver or a file can declare.

A capability is a promise about the interface, not a value: "the canonical
state reports this", "the driver accepts this command", "this file carries
this information". The name is qualified with its scope (`printer.` or
`file.`) so a consumer can require one without knowing the printer type.

Support is what the set says: a name in a driver's ``capabilities`` means
supported, a missing name means not supported. A value that is supported but
not known yet is ``null`` at the value level (for example a layer before the
printer reports one); that is separate from the capability itself.

The registry is data only. It imports nothing from this project, so the
drivers, the parser and the plugin host can all use it.
"""

from dataclasses import dataclass

PRINTER = "printer"
FILE = "file"


@dataclass(frozen=True)
class Capability:
    """One named thing a driver or a file can provide."""

    name: str          # short name, e.g. "temp_nozzle"
    scope: str         # PRINTER or FILE
    description: str
    api_version: int = 1   # the plugin API version that introduced it
    control: bool = False  # opens the advanced-control panel


def _printer(name: str, description: str, control: bool = False) -> Capability:
    return Capability(name, PRINTER, description, control=control)


def _file(name: str, description: str) -> Capability:
    return Capability(name, FILE, description)


CAPABILITIES: dict[str, Capability] = {
    f"{cap.scope}.{cap.name}": cap
    for cap in (
        _printer("temp_nozzle", "Nozzle temperature: reported and settable", control=True),
        _printer("temp_bed", "Bed temperature: reported and settable", control=True),
        _printer("temp_chamber", "Chamber temperature: reported and settable", control=True),
        _printer("fan_part", "Part-cooling fan speed: reported and settable", control=True),
        _printer("fan_aux", "Auxiliary fan speed: reported and settable", control=True),
        _printer("fan_chamber", "Chamber fan speed: reported and settable", control=True),
        _printer("move", "Jog an axis", control=True),
        _printer("home", "Home the printer", control=True),
        _printer("home_axes", "Home axes individually", control=True),
        _printer("level", "Run bed levelling", control=True),
        _printer("pid", "Run PID calibration", control=True),
        _printer("shaper", "Run the input-shaper (resonance) test", control=True),
        _printer("upload", "Accept a file upload from Spooler"),
        _printer("light", "Switch the chamber light from Spooler"),
        _printer("layer", "Report the layer currently printing"),
        _printer("canvas_records", "A Canvas slot's record changes only when a tag is scanned "
                                   "or the slot is set on the printer, and the slot reports "
                                   "status 0 while no spool is in it (Canvas auto-link)"),
        _printer("file_info", "Look up a file on the printer's storage: its size, print time "
                              "and filament, for the print dialog"),
        _printer("read_back", "Read a file back from the printer's storage, so Spooler learns "
                              "the pauses and layer times of a file it never received"),
        _file("pauses_by_layer", "Every planned pause carries the layer it belongs to"),
    )
}


#: The printer capabilities that open the advanced-control panel. The
#: frontends read `control_available` from to_dict(); this is the one list.
CONTROL_CAPABILITIES = frozenset(
    cap.name for cap in CAPABILITIES.values() if cap.scope == PRINTER and cap.control
)


def get(name: str) -> Capability | None:
    """The registry entry for a qualified name, or None."""
    return CAPABILITIES.get(name)


def names(scope: str | None = None) -> frozenset[str]:
    """Every qualified name, optionally limited to one scope."""
    return frozenset(
        qualified for qualified, cap in CAPABILITIES.items()
        if scope is None or cap.scope == scope
    )
