---
sidebar_position: 2
---

# Printers

The printers Spooler supports, what the printer card shows and what you can do from it.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Supported printers:**
  - Elegoo Centauri Carbon (CC1, SDCP)
  - Centauri Carbon 2 (CC2, MQTT)
  - Klipper/Moonraker
  - PrusaLink
- **Printer card:** status, temperatures, progress, layer, time left, file, thumbnail and errors with their on-screen text.
- **Time left:** comes from the slicer's own time map when the file is known, not the printer's jumpy estimate. Prep time (heating, levelling, homing) is learned per printer and added.
- **Tested firmware:** the card warns when a printer runs a firmware version not listed as tested with this Spooler.
- **Advanced control (off):** temperatures, fans, moving and homing from the card. Only where the printer supports it.
- **Idle guard:** heaters left on while a printer is idle are switched off after N minutes (Settings, `control.idle_heater_min`).
- **Light:** on and off from the card. Optionally turned on automatically during a print.
- **Service logbook:** a log of service per printer, with reminders after N print hours. Service page.
- **CC2 file read-back:** files sent straight from the slicer are read back from the printer, so their pauses and layer times are known.
