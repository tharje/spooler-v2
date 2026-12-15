"""
Spooler as a Moonraker host for OrcaSlicer (#145, feature "slicer_upload").

Orca's Moonraker printer reads the filament in each slot (lane_data) and
uploads files. Its filament sync keeps only host and port from the address
(MachineObject::connect -> Http::get_host_from_url), so the printer cannot be
in the URL: the API key picks it. A Moonraker key is a normal key bound to one
printer; its scope says what it may do there:

    upload        queue only ("Upload and print" marks the job ready)
    print.start   also send straight to the printer and start it

Everything here reads the printer as the core shows it (to_dict and its
capabilities), never a driver, so a printer a plugin adds works the same.

The shapes follow what Orca parses, in MoonrakerPrinterAgent.cpp and
Moonraker.cpp (SoftFever/OrcaSlicer), not Moonraker's full API.
"""

PATHS = ("/server/", "/printer/")


class KeyRefused(Exception):
    """A key that cannot be used here, with the status to answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def bound_printer(owner: dict) -> str:
    """The one printer a key is bound to, or KeyRefused (400) when it has none,
    or several, or every printer: Orca cannot say which printer it means."""
    printers = owner.get("printers")
    if not isinstance(printers, list) or len(printers) != 1:
        raise KeyRefused(400, "This key is not for one printer: make a key for one printer "
                             "under Settings -> API access")
    return printers[0]


def server_info(printer: dict) -> dict:
    """GET /server/info. Moonraker::upload checks result.klippy_state before
    every upload; the agent reads machine_name and moonraker_version."""
    return {"result": {
        "klippy_connected": True,
        "klippy_state": "ready",
        "machine_name": printer.get("name") or printer.get("id"),
        "moonraker_version": "spooler",
        "components": ["database", "file_manager"],
    }}


def lane_data(printer: dict) -> dict:
    """GET /server/database/item?namespace=lane_data: one lane per slot, in the
    AFC record shape Orca's fetch_moonraker_filament_data reads.

    "lane" is the slot as a 0-based string (Orca skips a number) and shows as
    AMS lane//4, slot lane%4; nozzle_temp is a number (a string reads as 0).
    The slot's own report comes first, the linked Spoolman spool fills in what
    it leaves out. A printer without slot records answers no lanes, and Orca
    falls back as it does for any Moonraker host."""
    canvas = printer.get("canvas") if "canvas_records" in (printer.get("capabilities") or []) else None
    spools = {s.get("tray_id"): s for s in printer.get("tray_spools") or []
              if s.get("link_status") == "ok"}
    lanes = {}
    for tray in (canvas or {}).get("trays") or []:
        slot = tray.get("id")
        if not isinstance(slot, int) or slot < 0:
            continue
        if tray.get("status") == 0:     # the printer says the slot is empty, whatever it last held
            lanes[f"lane{slot + 1}"] = {"lane": str(slot), "material": "", "color": ""}
            continue
        spool = spools.get(slot, {})
        lane = {"lane": str(slot),
                "material": tray.get("material") or spool.get("material") or "",
                "color": tray.get("color") or spool.get("color_hex") or ""}
        if isinstance(tray.get("max_temp"), (int, float)) and tray["max_temp"] > 0:
            lane["nozzle_temp"] = int(tray["max_temp"])
        if spool.get("spool_id") is not None:
            lane["spool_id"] = spool["spool_id"]
        lanes[f"lane{slot + 1}"] = lane
    return {"result": {"namespace": "lane_data", "value": lanes}}
