---
sidebar_position: 8
---

# Slicers

Send files from your slicer straight into Spooler, without saving them first. Spooler can pretend to be two kinds of printer for your slicer:

- an **OctoPrint** printer, which almost every slicer can talk to: files go into the print queue;
- a **Moonraker** printer, for OrcaSlicer: files go into the queue or straight to one printer, and Orca reads which filament is in each slot.

## Upload from slicer (OctoPrint) *(off)* {#octoprint}

Works with OrcaSlicer, Elegoo Slicer, PrusaSlicer, and Cura through its OctoPrint connection plugin.

1. Switch on **Upload from slicer** under **Settings → Features**. It needs the [print queue](printing.md#the-print-queue) on.
2. Under **Settings → API access**, create a key with the scope **Upload to the queue**.
3. In the slicer, add Spooler as a physical printer:
   - **Host type**: Octo/Klipper (OctoPrint)
   - **URL**: `http://<spooler>:8080/octoprint`
   - **API key**: the key from step 2

In the slicer:

- **Upload** puts the file in the queue's **Inbox**. It waits there, without a printer, until you set what it needs and press **To queue**, or drag it to Waiting on the board.
- **Upload and print** puts it straight in the queue. It still starts only when you confirm the plate is clear.

Spooler reads the printer type from the printer model the slicer wrote in the file. A folder in the file name (`Garmin/stand.gcode`) becomes the job's project.

## OrcaSlicer as a Moonraker printer {#moonraker}

OrcaSlicer 2.3.2 or newer can add Spooler as a **Moonraker** printer. Orca then reads which filament is in each slot (from the spool linked to it in Spoolman) and picks the right filament profiles by itself. It also uploads files, like the OctoPrint route.

Orca keeps only the host and port of a Moonraker address, so the API key says which printer it is:

1. Under **Settings → API access**, create a key **for one printer**, with one of these scopes:
   - **Upload to the queue**: files go into that printer's queue.
   - **Send to a printer and start it**: files go straight to the printer.
2. In Orca, add a physical printer:
   - **Host type**: Moonraker
   - **Host**: `<spooler>:8080` (no path)
   - **API key**: the key from step 1

Make one key, and one printer in Orca, per printer and per choice.

| | With a queue key | With a direct key |
|---|---|---|
| **Upload** | The file lands in the Inbox, for that printer. | The file is sent to the printer. |
| **Upload and print** | The file goes into that printer's queue, and starts once you confirm the plate is clear. | The file is sent and the print starts at once. |

A direct start is refused while the printer is busy, or when a [plugin's print-start check](plugins.md) says no. Orca shows the reason. Sending g-code commands from the slicer to the printer is refused with every key.

This works for every printer that reports its slots and can take files, whichever driver it comes from.

## A slicer in the browser

If you run a browser-based slicer (for example a self-hosted [OrcaSlicer](https://github.com/linuxserver/docker-orcaslicer)), paste its address under **Settings → Services and data → Slicer URL**. A **Slicer** link then appears in the side menu and opens it in a new tab.
