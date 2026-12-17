---
sidebar_position: 8
---

# Slicers

Sending from your slicer straight into Spooler.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Upload from slicer (off):** OrcaSlicer, Elegoo Slicer, PrusaSlicer, Bambu Studio and Cura send to Spooler as an OctoPrint printer (URL ending in `/octoprint`). Files land in the queue's Inbox.
- **Moonraker host:** OrcaSlicer's Moonraker printer reads Spooler's slot filament (lane data) and uploads into the queue, or straight to a printer.
