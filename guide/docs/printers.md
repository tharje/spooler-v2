---
sidebar_position: 2
---

# Printers

The printers Spooler supports, what each printer's card shows, and what you can do from it.

## Supported printers

| Printer | How Spooler talks to it | Status |
|---|---|---|
| Elegoo Centauri Carbon (CC1) | SDCP over a WebSocket (port 3030) | Supported |
| Elegoo Centauri Carbon 2 (CC2) | MQTT, through the broker on the printer (port 1883) | Supported |
| Klipper (Moonraker) | Moonraker's HTTP API (port 7125) | Experimental |
| Prusa (PrusaLink) | PrusaLink's HTTP API | Experimental |

**Experimental** means status, the file list and the basic controls work, but they haven't been tested on many real printers, and some features are missing. [Getting started](getting-started.md#add-your-printers) shows how to add each type.

Not every printer can do everything. Each printer type tells Spooler what it supports, and most controls only show when the printer can use them: the advanced control only shows for the Centauri Carbon printers, and the calibration tools only for the CC2. The speed control shows on every printer card while a print runs, but only the Centauri Carbon printers act on it.

## The printer card

![The Printers page: a CC1 and a CC2 printing, each with its camera, progress, temperatures and filament](/img/dashboard.png)

The **Printers** page has a card for each printer you may see. A card shows:


- **Status**: idle, preparing, printing, paused, complete, cancelled or error. While a printer prepares, the card says what it's doing: heating, homing, levelling or loading filament. When a print pauses or fails, it shows the printer's reason and error code, with the text the printer shows on its own screen.
- **Camera**: the printer's live picture, sent through Spooler behind your login (see [Camera](camera.md)).
- **Progress**: percentage, current and total layers, time spent, time left and when it should be done.
- **Pauses**: pauses the slicer put in the file, such as a colour change (`M600`). They are marked on the progress bar ahead of time, with when each comes up.
- **Temperatures**: nozzle, bed and chamber, each with its target.
- **Filament**: what this print has used so far, and the spool or Canvas slot it comes from (see [Spools](spools.md)).
- **Errors**: a recent error with its code and the printer's own wording.

### Time left

A printer's own time-left figure can jump by many minutes from one layer to the next. When Spooler knows the file, it works out time left itself instead. The slicer wrote down when each layer starts. Spooler measures how fast this print is going against that schedule, over roughly the last tenth of the print, and applies that pace to what is still to print. A changed print speed shows up in the figure by itself. While the print is paused, the time left stands still.

Spooler also learns how long each printer takes to get ready before its own clock starts: heating, levelling and homing. It uses the median of that printer's recent prints, separately with and without levelling. That warm-up time is added to the estimate before a print starts, so a planned start or a queue's "done by" time comes out right.

### Firmware

Spooler talks to printers with protocols worked out from what the printers send, and a new firmware version can change them. When a printer runs a version that hasn't been tested with this Spooler, its card shows a small yellow **Untested** pill (on a wide screen it reads **fw** and the version, then **untested**). Nothing is blocked; the notice is only there so you know where to look if something breaks. If it works, tell us the version in an issue, so it can be added to the list.

Under **Settings → Notifications** you can choose to be told when a printer's firmware changes.

## Controls

From the card:

- **Pause**, **Resume** and **Stop** the print. Stop asks first.
- **Speed**: silent, balanced, sport or ludicrous (Centauri Carbon printers).
- **Light**: on and off.

Who may use these is set by their role (see [Users and roles](users.md)). Someone with the Viewer role sees the card but not the buttons.

### Automatic light

Under **Settings → Printers**, open a printer and switch on **Automatic light**. The light then turns on when a print starts and off when it ends, after the end-of-print picture has been taken. This shows only for printers with a light Spooler can switch.

## Files on the printer

The folder button on the card opens the printer's files. From there you can:

- see each file with its preview picture, print time and filament;
- **start** one (see [Printing and the queue](printing.md#starting-a-print));
- **delete** one;
- **upload** a `.gcode`, `.gco` or `.bgcode` file from your computer, optionally starting it at once.

Uploading works for the CC1, CC2, Moonraker and PrusaLink. Files go through Spooler's disk, not its memory, and are deleted once sent. The largest file it accepts is 500 MB; change that with `SPOOLER_MAX_UPLOAD_MB`.

On a **CC2**, a file sent straight from the slicer to the printer is read back by Spooler when you open it, so its pauses and layer times are known before it starts, just as for a file uploaded through Spooler.

## Advanced control *(off)* {#advanced-control}

Direct control of the printer's heaters, fans and motors, on the CC1 and the CC2. Calibration is on the CC2 only.

To use it, switch on **Advanced control** under **Settings → Features**, and give the roles that need it the **Advanced control** permission (Admin has it). Printers that support it then get an **Advanced control** button (a sliders icon) on their card.

![The advanced control panel of a CC2: live temperatures, and tabs for heat, fans, move, calibration and log](/img/advanced-control.png)

The first time, Spooler warns that you are controlling the printer directly. Tick **Don't show this again** to skip the warning on that device. The panel shows the nozzle and bed temperature at the top and has these tabs:

- **Heat**: PLA, PETG and ABS presets, a target for the nozzle and the bed, and **Turn off all heating**.
- **Fans**: part cooling, auxiliary and chamber fan, each with a slider, a number field and Off. On the CC2, the chamber fan can't be changed while printing.
- **Move**: jog X, Y and Z in steps of 0.1, 1 or 10 mm, and home the axes. Locked while the printer is printing or paused.
- **Calibrate** (CC2): auto levelling, PID calibration of the nozzle (choose 150–280 °C, ideally the temperature you print at most) and the resonance test (input shaper; keep the bed clear). Only when the printer isn't printing.
- **Log**: who sent which command, when, and whether it worked.

:::caution[Calibration results]
The printer uses PID and resonance results at once, but Spooler can't save them to the printer's configuration. That needs `SAVE_CONFIG`, which the printer's network API can't send. They're kept if the printer saves its configuration itself later; otherwise they're gone after a restart.
:::

### Idle guard

If the nozzle or bed is left heating while the printer isn't printing, Spooler switches all heating off after 30 minutes. Printing, preheating, levelling and calibration don't count, and the timer starts over after them. The panel shows a countdown. Users who may change settings can change the minutes in the **Heat** tab; 0 switches the guard off.

## Service logbook

**Service** in the side menu keeps track of the maintenance of each printer.

![The service page: parts per printer counting down to their next service](/img/service.png)

- **Parts** are the things you look after: lubricating the Z rods, a new PTFE tube, the nozzle, the belts. Add one with **Add part**, and say how often it's due: **every** so many **print hours** or **days**. Each part counts down to its next service.
- **Log service** records what you did: the date, what, the kind (lubrication, nozzle, belt, cleaning, calibration, a part replaced, or other) and an optional note. Logging a part resets its countdown.
- **Logbook** lists everything done to the printer, newest first.
- **Error codes** lists the printer's recent errors, and a reference of the codes it can report with what they mean.

When a part comes due, you get a notification once (if you chose that event under **Settings → Notifications**). It is announced again only after you've logged the service.

Print hours are counted per printer from the moment Spooler first sees it, starting from what the history already holds.
