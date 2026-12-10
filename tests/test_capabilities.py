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


def test_the_upload_and_light_aliases_read_the_capabilities():
    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p.capabilities = frozenset({"upload"})
    assert p.supports_upload is True and p.supports_light is False

    p.capabilities = frozenset({"light"})
    assert p.supports_upload is False and p.supports_light is True


def test_a_connection_can_override_the_class_capabilities():
    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p.capabilities = frozenset({"upload", "layer"})
    assert "upload" in p.capabilities and "upload" not in PrinterConnection.capabilities


def test_control_available_comes_from_the_control_capabilities():
    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p.capabilities = frozenset({"upload", "layer"})
    assert p.to_dict()["control_available"] is False

    p.capabilities = frozenset({"upload", "temp_nozzle"})
    assert p.to_dict()["control_available"] is True


def test_the_control_list_is_derived_from_the_registry():
    assert "temp_nozzle" in capabilities.CONTROL_CAPABILITIES
    assert "upload" not in capabilities.CONTROL_CAPABILITIES
    assert "layer" not in capabilities.CONTROL_CAPABILITIES


def test_the_drivers_that_report_a_layer_declare_it():
    assert "layer" in PRINTER_TYPES["cc1"].capabilities
    assert "layer" in PRINTER_TYPES["cc2"].capabilities
    assert "layer" in PRINTER_TYPES["moonraker"].capabilities
    assert "layer" not in PRINTER_TYPES["prusa"].capabilities   # it hardcodes 0


def test_only_the_tested_canvas_declares_what_its_slot_records_mean():
    """Canvas auto-link trusts a changed slot record; that was tested on a CC2 only."""
    assert "canvas_records" in PRINTER_TYPES["cc2"].capabilities
    assert "canvas_records" not in PRINTER_TYPES["cc1"].capabilities
