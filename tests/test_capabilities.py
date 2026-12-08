"""The capability registry: one place that names what a driver or a file can do.

A capability is a promise about the interface, not a value. Names are
qualified with their scope (`printer.` or `file.`) so a plugin can require one
without knowing which printer it is.
"""

import capabilities
from printers import PRINTER_TYPES
from printers.base import PrinterConnection


def test_every_capability_a_driver_declares_is_in_the_registry():
    for printer_type, cls in PRINTER_TYPES.items():
        for name in cls.capabilities:
            assert capabilities.get(f"printer.{name}") is not None, (
                f"{printer_type} declares {name!r}, which the registry does not know")


def test_the_registry_names_every_capability_with_its_scope_and_meaning():
    for qualified, entry in capabilities.CAPABILITIES.items():
        assert qualified == f"{entry.scope}.{entry.name}"
        assert entry.description.strip()
        assert entry.api_version >= 1


def test_file_capabilities_are_registered():
    assert capabilities.get("file.pauses_by_layer") is not None


def test_an_unknown_capability_is_none():
    assert capabilities.get("printer.no_such_thing") is None


def test_the_upload_and_light_flags_match_the_capabilities():
    """The old flags are aliases of the capabilities until 3.0; they cannot drift."""
    for cls in (PrinterConnection, *PRINTER_TYPES.values()):
        assert ("upload" in cls.capabilities) == cls.supports_upload
        assert ("light" in cls.capabilities) == cls.supports_light


def test_the_drivers_that_report_a_layer_declare_it():
    assert "layer" in PRINTER_TYPES["cc1"].capabilities
    assert "layer" in PRINTER_TYPES["cc2"].capabilities
    assert "layer" in PRINTER_TYPES["moonraker"].capabilities
    assert "layer" not in PRINTER_TYPES["prusa"].capabilities   # it hardcodes 0
