<!-- When you change this README (features, install, supported printers, disclaimer), also review docs/index.html, the project's web page, and update it to match. -->
# Spooler v2

Local web GUI for **Elegoo Centauri Carbon** FDM 3D printers (CC1 and CC2). Monitor and control multiple printers from a single browser tab — or install as a PWA on your phone. Experimental support for **Prusa (PrusaLink)** and **Klipper (Moonraker)** printers is also included.

![Status: printing, paused, idle, complete](https://img.shields.io/badge/CC1%20%26%20CC2-supported-brightgreen)
![Prusa](https://img.shields.io/badge/Prusa%20(PrusaLink)-experimental-orange)
![Klipper](https://img.shields.io/badge/Klipper%20(Moonraker)-experimental-orange)

> **Disclaimer.** Spooler is an independent project and is not affiliated with, endorsed by, or supported by ELEGOO, Prusa Research, or the Klipper/Moonraker projects. ELEGOO, Centauri Carbon, Prusa, PrusaLink, Klipper and Moonraker are trademarks or names of their respective owners and are used here only to say which printers Spooler works with.

![Short demo: dashboard, advanced control, spools grouped by type, statistics, service logbook and the Me page](docs/images/demo.gif)

![Dashboard with a CC1 and a CC2 (leveling): live camera, temperatures, Canvas slots, print controls and light](docs/images/dashboard.png)

| Filament spools (Spoolman) | Stats and history |
|---|---|
| ![Spools stacked by brand, material and colour, with search and filters](docs/images/spools.png) | ![Stats: prints, success rate, print time and filament per day](docs/images/stats.png) |
| **Me page** | **Advanced control** |
| ![Me page: role, own prints with records and milestones](docs/images/me.png) | ![Advanced control panel: live temperatures, tabs for heat, fans, move, calibration and log](docs/images/advanced-control.png) |
| **Service logbook** | **Settings** |
| ![Service logbook: parts per printer counting down to their next service](docs/images/service.png) | ![Settings: account and access, printers and alerts, system, appearance](docs/images/settings.png) |

> **Branches**
> - `main` — latest stable release. This is what the Docker image (`ghcr.io/tharje/spooler-v2:latest`) is built from.
> - `dev` — active development. New features and fixes land here first and are tested before being merged to `main`.

## Quick start

**Requires:** [Docker](https://docs.docker.com/get-docker/)

```bash
curl -fsSL https://raw.githubusercontent.com/tharje/spooler-v2/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

Open **`http://<server-ip>:8080`** in your browser. On first visit you will be prompted to create a username and password.

> **Note:** `network_mode: host` is required on Linux. On **macOS or Windows**, Docker's host networking does not work — use the [Python setup](#option-b--python-no-docker) instead.

---

## Features

- **Live status** – idle, preparing, printing, paused, complete, cancelled, error – with what the printer is doing while it prepares (heating nozzle/bed, homing, leveling, loading filament …) and the cause and error code when a print pauses or fails
- **Camera feed** – MJPEG stream from each printer, proxied through Spooler behind auth
- **Temperature monitoring** – nozzle, bed and chamber with live target values
- **Print progress** – layer count (`Layer 25 / 120`), percentage, elapsed and remaining time
- **Print speed control** – adjust speed while printing or paused (CC1 and CC2)
- **Print options** – preview thumbnail, build plate, time-lapse and bed levelling before starting a print
- **File browser and upload** – list, upload, start and delete files stored on the printer
- **Print queue** – queue G-code files for a printer type or one printer, with the next job at the top and ▲▼ to change the order; each job shows the slicer's preview picture and what the file says about it (print time, grams and metres of filament, filament type and colour, layers and layer height), and a multicolour print lists each filament with its colour and grams; a job waits for a free printer and starts only when you tap **Plate clear – start**, which opens the start dialog to pick the filament slot for each tool and bed levelling, time-lapse and build plate; the job then shows **Printing** until the print is over, and **Done**, **Error** or **Stopped** after it; a job has a priority, **Urgent**, **High**, **Normal** or **Low**, set when you add it or under **Details**, which puts it ahead of or behind the others and shows as a badge on it (Normal shows none). Give a job a **Due** date instead and Spooler sets the priority itself from the time left once the print time is taken off: under a day Urgent, under three days High, over two weeks Low, otherwise Normal, kept up to date as the date comes closer; the job shows when it is due, and **Late** in red once it has passed; a job can carry a short note ("start after the flow test"), a project ("Calibration") and a reference number (an order number, say), written when you add it or later with **Details**, also once it has printed, by whoever added it or may manage the queue; each project gets its own colour, and tapping one shows only its jobs. When a queued job prints, its reference number becomes the print's **Reference number** in the history, and its project and note go along too; changing any of them on the job later changes the history entry as well. With Spoolman on, a job still waiting gets a yellow warning when the spool in its printer (a linked Canvas slot, or the spool whose Spoolman location is the printer) is another material or has too little left for it, by the slicer's figure plus 5 %; with several possible printers it warns only when none of them has it. Above the list, each printer with jobs shows how many, their total print time and when it should be done, and each job shows its own **Done ~14:30** (on which printer, when any of several could take it), counting from the print on now and the jobs ahead of it, with no time between prints for clearing the plate. A job that is printing shows a progress bar with its percentage, the same figure as the printer card, kept moving as the printer reports. A finished job shows the picture taken when its print ended (tap it for the full size), **✓ OK** and **✗ Failed** for your own verdict on how it came out, which goes into the print's history entry too (tap again to clear it), and **Print again**, which queues the same file once more with its project, reference number and note. **Board** above the list shows the same jobs as a kanban board on this device: **Waiting** (the job ready on a printer first, then the queue in order), **Printing** (one lane per printer), **Check it** (printed, no verdict yet) and **Finished**. Drag a waiting job to another place, or onto a printer to start it there: the usual start dialog opens (filament slot, levelling, time-lapse, build plate) and nothing starts until you press its button; a busy printer takes it next instead (**Any printer** on the job undoes that). Drag a print from Check it to Finished to mark it OK; on a phone, hold the card a moment before dragging. Every move has a button too
- **Upload from slicer** (off by default) – send files from OrcaSlicer, Elegoo Slicer, PrusaSlicer, Bambu Studio or Cura straight into the queue: add Spooler in the slicer as a physical printer with Host Type **Octo/Klipper** (OctoPrint), the URL `http://<spooler>:8080/octoprint`, and an API key with the scope **Upload to the queue** from Settings → API access. **Upload** puts the file in the queue's **Inbox** (a column of its own on the board, a section at the top of the list), where it waits, without a printer, until you set what it needs and press **To queue** or drag it to Waiting; **Upload and print** puts it straight in the queue. The printer type comes from the printer model the slicer wrote in the file, and a folder in the name (`Garmin/stand.gcode`) becomes the project
- **Print requests** (off by default) – family or friends with the **Family** role ask for a print with a link (Printables, Thingiverse …), model files or pictures, colour and how many; you get a notification and handle requests on a board (New, Approved, In queue, Printing, Done, Declined), approve or decline with a short reply, and add the g-code to the queue from the card. The card then follows the queue job by itself, and the person who asked sees where their request is and can choose to be told when it moves along
- **Canvas / AMS multi-material** – shows filament slots; link each slot to a Spoolman spool for per-tray deduction
- **Filament tracking** – live mm/g per print; deducts from the correct spool on tray changes. A printer that reports no extrusion (the CC1 on newer firmware) is booked with the slicer's estimate from the file, scaled to the layers printed if it stopped early, and the history marks it as an estimate
- **Stats & history** – statistics per period and printer, every past print with the picture taken when it ended, its details and a reference number you can put on it; CSV export
- **Notifications** – browser push, ntfy, Telegram, Discord or any webhook, for print started/complete/cancelled/paused/error, filament runout, printer offline/online, hot nozzle, nozzle or bed cooled down, layer checkpoint and low spool, optionally with a camera picture. Each user picks their own events and gets push only on their own devices
- **Service logbook** – note what you have done to each printer (lubrication, nozzle, belt …) and get a reminder after a set number of print hours or days. Click a printer to see its parts counting down, its past print errors with codes, and (for supported printers) a full reference list of known error codes with what each one means; the total print hours of a printer can be edited.
- **Spaghetti detection** (optional) – watches running prints through the camera with an [Obico](https://github.com/TheSpaghettiDetective/obico-server) detector that you run yourself, and notifies you with a picture if a print looks like it is failing ([docs/spaghetti-detection.md](docs/spaghetti-detection.md))
- **New version notice** (optional, off by default) – once a day Spooler asks GitHub whether a newer release exists and shows a small notice in the footer, with a Skip button. Nothing about you or your printers is sent, and nothing updates itself. Turn it on under Settings → Features.
- **Picture collection** (optional, off by default) – saves camera pictures during prints to a folder you choose, with Looks OK / Failing now buttons to label them, for building your own failure-detection data. Nothing is sent anywhere.
- **Automatic light** – per printer (Centauri Carbon): light on when a print starts, off when it ends
- **External API** – let other programs (for example a CRM) read the print history and pictures and set reference numbers, using API keys ([docs/external-api.md](docs/external-api.md))
- **Controls** – pause, resume, stop, light toggle
- **Advanced control** (optional, off by default, Centauri Carbon 2) – set nozzle and bed temperature and fan speeds, move and home the axes, run auto leveling, PID calibration and the resonance test, with an idle guard that switches forgotten heating off and a log of who did what
- **Auto-discovery** – finds printers on the local network automatically
- **Persistence** – printers, history and spool data saved between restarts
- **Authentication** – password-protected login; first-time setup via the web UI, no terminal needed
- **Users and roles** – several logins, each with a role (Admin, Operator, Viewer or one you make) that decides what they may do and which printers they see, and a **Me** page per user with their own prints, milestones and devices
- **Spoolman integration** – filament spool inventory with auto-deduction after each print
- **MQTT integration** (optional, off by default) – publishes your printers to your own MQTT broker for home automation: status, temperatures, progress, filament and camera snapshots, with optional Home Assistant auto-discovery, and notifications as an MQTT topic. Plain `mqtt://` (port 1883) and TLS `mqtts://` (port 8883) are both supported; for mqtts the broker's certificate is verified with the system CAs or a CA bundle file you configure. The camera takes a picture on every status change and refreshes at a configurable cadence while a print runs; between prints it rests
- **Filament catalogue import** – import a brand's filament types (Elegoo and others) from SpoolmanDB
- **Feature switches** – turn camera, notifications, backups, Spoolman, upload, statistics and more on or off under Settings → Features
- **PWA** – installable as a home screen app on Android and iOS
- **HTTPS** – self-signed cert on port 8443; works with Tailscale serve out of the box

> Some of this is new and still in testing on real hardware — notably the notification channels, Centauri Carbon 2 file upload, the status details for the Centauri Carbon 1, and the print pictures. If something misbehaves, use **Report bug** in the footer.

---

## Installation

### Option A – Docker (recommended)

No git clone needed. Just download the compose file and start:

```bash
curl -fsSL https://raw.githubusercontent.com/tharje/spooler-v2/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

Open **`http://<server-ip>:8080`**.

**Hardware:** a 64-bit OS (amd64 or arm64), about 1 GB RAM (2 GB is comfortable) and 2 GB free disk. Idle with one printer, Spooler uses about 40 MB RAM and Spoolman about 105 MB (measured on x86; both well under 1 % of one CPU core). A Raspberry Pi 4 or 5 with a 64-bit OS should work, but it has not been tested on one yet. Camera streaming and picture collection add load while printing.

Both Spooler and Spoolman start automatically. Data is stored in Docker volumes (`spooler_data`, `spoolman_data`) and survives restarts and rebuilds.

**Useful commands:**

```bash
docker compose pull && docker compose up -d   # update to latest version
docker compose logs -f                        # live logs
docker compose down                           # stop (data preserved)
```

### Option B – Python (no Docker)

```bash
git clone https://github.com/tharje/spooler-v2.git
cd spooler-v2
./setup.sh
```

Spoolman needs to run separately — see [Spoolman docs](https://github.com/Donkie/Spoolman).

---

## Install as PWA

**Android** (Chrome): open the URL → tap ⋮ → **Add to Home Screen**  
**iOS** (Safari): open the URL → tap Share → **Add to Home Screen**

For a proper standalone app (no browser chrome), use HTTPS:

- `https://<server-ip>:8443` — self-signed cert (download and install it from that URL)
- [Tailscale serve](https://tailscale.com/kb/1312/serve) — valid cert automatically

---

## Authentication

On first visit, Spooler shows a **Create account** page. Choose a username and password — done. No terminal or config file needed.

### Disable authentication

For trusted local networks where you don't want a password, create a `.env` file next to `docker-compose.yml`:

```env
AUTH_ENABLED=false
```

Then restart: `docker compose up -d`

### Advanced: credentials via environment variable

If you prefer to manage credentials outside the data volume (e.g. Docker secrets):

```bash
# Generate a bcrypt hash
docker compose exec spooler python3 server.py --hash-password
```

Add to `.env`:

```env
SPOOLER_PW_HASH=$2b$12$...
SPOOLER_USERNAME=admin
```

See [`.env.example`](.env.example) for all options.

---

## Users and roles

Settings → **Users and roles** (for users allowed to manage users). Add a user, give them a role, and if you like limit which printers they see. A user who can't see a printer can't print to it or control it either.

Built-in roles:

- **Admin** – everything; can't be changed or removed
- **Operator** – print, start prints and control the printer (pause, resume, stop, light, speed)
- **Viewer** – look only
- **Family** – look, and ask for prints (with *Print requests* switched on)

You can edit Operator, Viewer and Family or make your own roles by ticking permissions, for example who may add, rename and remove printers or change their address, who may change settings, who may change the order of the print queue (*Change the order of the print queue*, for a shift lead), and who may set up their own notification channels.

Tap your own name at the bottom of the side menu for your **Me** page: your role and what you may do, your prints with records and milestones (counted for prints started from Spooler, from 2.3.5 on), the devices that get push notifications for you, your queue jobs and recent commands, and your account (password, light/dark, sign out on other devices).

## Adding printers

- Click **Discover** to auto-find printers on the network
- Click **Add Printer** to enter an IP address manually

For **CC2 (Centauri Carbon 2)**, you also need the MQTT password shown on the printer under **Settings → Network**.

For **Prusa printers (PrusaLink)**, select *Prusa – PrusaLink HTTP API* and enter the API key from your printer's PrusaLink settings. *(Still experimental — basic control and file browser work, some features may be limited.)*

For **Klipper printers (Moonraker)**, select *Klipper – Moonraker HTTP API* and enter the IP address of your Moonraker host (default port 7125). API key is optional — only needed if your Moonraker is configured with authentication. *(Still experimental — basic control and file browser work, some features may be limited.)*

Printer configs are saved and reconnect automatically on restart.

---

## Filament tracking

- Live filament usage (mm and grams) shown on each printer card while printing
- All completed, cancelled and failed prints are logged and shown under **Stats → Prints**
- **Single-material printers** – assign a Spoolman spool to the printer (pick the material first, then the spool); used grams are deducted automatically after each print
- **Multi-material (Canvas/AMS)** – link each filament slot to a Spoolman spool; filament is tracked per tray and deducted from the correct spool when the active tray changes

---

## Backup & restore

Settings → **Backup** lets you download a zip of what Spooler keeps, and restore from one later: printers, history, spool-tray links, users and roles, feature switches and integration settings, notification settings and channels, webhook buttons, the print queue's jobs (with their projects, notes, priorities, due dates and reference numbers), print requests, the service log and the Spoolman retry ledger.

- **Include files** adds the large content too: the queue's g-code files and previews, the files sent with print requests, and the pictures of finished prints. Off by default; automatic backups leave them out.
- Printer access codes (CC2 MQTT password, Moonraker/PrusaLink API key) are left out of the download by default — check **Include secrets** if you want them included.
- Restoring overwrites current data with the backup's contents. A safety copy of whatever was there before is taken automatically first, in case you need to undo it.
- Spooler **restarts immediately** after a successful restore to apply it everywhere — your browser will reconnect on its own after a few seconds.
- Automatic backups are taken daily and before version upgrades, kept in `DATA_DIR/backups/` (last 7 by default — see `.env.example` for `SPOOLER_AUTO_BACKUP_DAILY` / `SPOOLER_BACKUP_KEEP`), and listed in the same Settings page for download.

---

## File upload

Open a printer's file browser and use **Upload** (or drop a `.gcode`/`.gco`/`.bgcode` file on the box) to send a file to the printer, optionally starting the print right away. Supported on Elegoo CC1 and CC2, Moonraker and PrusaLink printers (CC2 upload follows the same method Elegoo's own slicer uses — chunked `PUT /upload` on port 80 — and is verified on a real CC2; Moonraker/PrusaLink are not yet verified on real printers). Files are streamed through `DATA_DIR/uploads/` (never held in memory) and deleted once sent; leftovers older than 24 h are removed at startup. The size limit is `SPOOLER_MAX_UPLOAD_MB` (default 500). Can be switched off under Settings → Features (`file_upload`).

## Stats & history

The **Stats** button in the side menu opens two tabs:

- **Overview** – prints, success rate, print time and filament for the last 7 days, 30 days, 12 months, all time or a custom period (for all printers or one), a chart per day/week/month (with a table view), filament by material and printer, results and why prints stopped.
- **Prints** – every print, newest first, searchable by file name or reference. Open one to see the picture taken when it ended, its result and cause, start/end times, filament, material, spools used and pauses, and give it a **reference number** (for example an order number).

**Export CSV** downloads the history for the chosen period (semicolon-separated, UTF-8 with a byte-order mark so it opens in Excel).

A camera picture is saved with each finished, cancelled or failed print (about 50–150 KB each) and removed together with its history entry; switch pictures off under Settings → Features (`print_snapshot`).

## Notifications

Settings → **Notifications**. Under **Notification channels** switch on the places to send to and fill in their details; each has a **Send test** button:

- **Browser push** – on this device, also when the app is closed
- **ntfy** – ntfy.sh or your own server (topic, optional access token)
- **Telegram** – your own bot (bot token and chat ID, optionally a topic number for groups with topics)
- **Discord** – a channel webhook
- **Webhook** – every notification as JSON (`POST`) to an address you choose

Then choose which events to be told about; started, paused, error, filament runout and complete can include a camera picture. The same event is sent at most once per printer every 10 minutes (finished and failed prints always are). Tokens and webhook addresses are stored in `DATA_DIR/integrations.json` and never shown again in the UI.

**Telegram commands.** Switch on *Telegram commands* under Settings → Features (off by default) to ask the same bot about the printers from the chat set up above: `/status` gives every printer's state, file, progress, layer, time left and temperatures, with a camera picture; `/status CC1` gives one printer (the name or its beginning); `/picture CC1` sends a fresh camera picture (if the light is off, it is switched on for the picture and off again afterwards); `/help` lists the commands, which also show up in Telegram's command menu. Spooler fetches the messages from Telegram itself (no port has to be opened), answers only that chat (and topic, if one is set), and skips commands sent while it was off. The commands only read: nothing can control a printer from Telegram. Only one program can read a bot's messages, so don't use a bot that something else already reads from.

**Per user.** With several users, each one chooses their own events under Settings → Notifications. Browser push goes only to that user's own devices, and only about printers they can see. The shared channels above (ntfy, Telegram, Discord, webhook) are set up by someone allowed to change settings and send the events chosen there. Users with permission to set up their own channels also get **My channels**: their own ntfy topic, Telegram chat (the shared bot can be used, so only a chat ID is needed), Discord or webhook, stored in `DATA_DIR/notification_channels.json` and, like the shared ones, never shown again in the UI.

## Automatic light

Settings → **Printers** → pick a Centauri Carbon → **Options** → *Automatic light*. The light switches on when a print starts and off when it ends (after the end-of-print picture has been taken).

## Advanced control

Off by default. Turn it on under Settings → **Features** → *Advanced control*, and give the roles that should use it the *Advanced control* permission (Admin has it). Printers that support it then get an *Advanced control* button (sliders icon) on their card. For now that is the Centauri Carbon 2.

The first time, Spooler warns that you are controlling the printer directly; tick *Don't show this again* to skip it on that device. The panel shows the nozzle and bed temperature at the top, with these tabs:

- **Heat** – PLA/PETG/ABS presets, a target for the nozzle and bed, and *Turn off all heating*
- **Fans** – part cooling, auxiliary and chamber fan, with a slider, a number field and Off (the chamber fan can't be changed while printing)
- **Move** – jog X, Y and Z in 0.1, 1 or 10 mm steps and home the axes; locked while the printer is printing or paused
- **Calibrate** – auto leveling, PID calibration of the nozzle (choose a temperature from 150 to 280 °C, ideally the one you print at most) and the resonance test (input shaper; keep the bed clear). Only when the printer is not printing.
- **Log** – who sent which command, when, and whether it worked

**Idle guard.** If the nozzle or bed is left heating while the printer is not printing, Spooler switches all heating off after 30 minutes. Printing, preheating, leveling and calibration don't count, and the timer starts over after them. A countdown shows in the panel; users allowed to change settings can set the minutes in the Heat tab (0 = off).

PID and resonance results are used by the printer right away, but Spooler can't save them to the printer's configuration: that needs `SAVE_CONFIG`, which the printer's network API has no way to send. They are kept if the printer saves its configuration itself later; otherwise they are lost when it restarts.

## Picture collection

Off by default. It saves a camera picture every 30 seconds (adjustable, 10–600) while a print runs, for building your own failure-detection data. Turn it on under Settings → **Features** and choose a folder under Settings → **Services and data** → *Picture collection*; nothing is saved until a folder is chosen. In Docker the folder must be mounted from the host (for example add `- /home/you/print-dataset:/dataset` under `volumes` and enter `/dataset`), otherwise the pictures are lost when the container is rebuilt.

Each print gets its own folder with its pictures, a `pictures.jsonl` (progress and layer per picture) and a `job.json` (file name, start, end and how the print ended). While a print runs, the printer card has two buttons, *Looks OK* and *Failing now*, that take a picture on the spot and keep it with that label. Nothing is sent anywhere; whether to share any pictures is your choice.

## New version notice

Off by default (Settings → **Features** → *New version notice*). When on, Spooler asks GitHub once a day whether a newer release exists and shows a small notice in the footer, with a *Skip* button. Only a plain request is made; nothing about you or your printers is sent, and nothing updates itself.

## External API

Other programs can read the print history, pictures and statistics and change reference numbers through a small HTTP API with API keys. It is off until you switch it on under Settings → **API access**. See [docs/external-api.md](docs/external-api.md).

## Reporting problems

The **Report bug** button in the footer (next to the version number) shows a diagnostics report — Spooler version, printer types and firmware, feature states and recent log lines — with IP addresses, serial numbers, printer names, MAC addresses and access codes removed. You can read it, copy or download it, and open a prefilled GitHub issue. Nothing is sent automatically. Pick the printer, describe the problem and it opens a prefilled GitHub issue. Can be switched off under Settings → Features (`report_problem`).

## Spoolman

Spooler integrates with **[Spoolman](https://github.com/Donkie/Spoolman)**, an open-source filament spool manager.

- Runs on **port 7912** alongside Spooler (started automatically by Docker Compose)
- Open **Spoolman UI** directly from the Spools panel
- Add spools manually
- **Filament catalogue import** (Settings → Services and data) imports any brand's filament types from SpoolmanDB (Elegoo preselected)
- Spool **location** in Spoolman is set automatically to the printer's name (e.g. `CC2`) whenever a spool is linked to a slot or the printer connects — no manual setup needed

By default, Spooler proxies the Spoolman UI through itself (so one port covers everything). To redirect the browser directly to Spoolman instead — useful if you run a separate reverse proxy or need better WebSocket support — set `PROXY_SPOOLMAN=false` in your `.env` file.

If the Spoolman address is only reachable from the same network/cluster as Spooler itself (a container-internal hostname, for example), set `SPOOLMAN_EXTERNAL_URL` to the address the *browser* should use: the Spoolman button opens that, while the Spooler server keeps talking to `SPOOLMAN_URL`. The same field is in Settings → Services and data.

### Configuring the connection

Settings → **Services and data** lets you change the Spoolman URL, the proxy toggle, and an optional basic-auth username/password (for a Spoolman sitting behind a reverse proxy that requires it) — all without touching `.env` or restarting. **Test connection** checks it immediately. Values set via `.env` still work as the default if nothing's been changed in the UI; set `SPOOLER_LOCK_CONFIG=1` to make environment variables win unconditionally and the fields read-only (for someone hosting Spooler for other people).

The same page also has a **Slicer** field — paste the URL of a browser-based slicer (e.g. a self-hosted [Orca Slicer](https://github.com/linuxserver/docker-orcaslicer)) and a **Slicer** link appears in the sidebar that opens it in a new tab.

**Note:** integration values (including the optional Spoolman password) are stored unencrypted in `DATA_DIR/integrations.json`. Make sure that directory isn't readable by anyone you don't trust.

---

## Protocol

| Printer | Transport | Notes |
|---------|-----------|-------|
| CC1 (Centauri Carbon 1) | SDCP v3.0 over WebSocket (port 3030) | |
| CC2 (Centauri Carbon 2) | MQTT – printer hosts its own broker (port 1883) | Requires MQTT password from printer settings |
| Prusa (PrusaLink) | HTTP REST polling (`/api/v1`) | Requires API key from PrusaLink settings; experimental |
| Klipper (Moonraker) | HTTP REST polling (`/printer/objects/query`, port 7125) | API key optional; experimental |

See [CC2_INTEGRATION.md](CC2_INTEGRATION.md) for full CC2 protocol notes.

## Ports

| Port | Purpose |
|------|---------|
| 8080 | HTTP – web UI |
| 8443 | HTTPS – web UI (self-signed cert, needed for PWA) |
| 8765 | WebSocket – browser ↔ backend (plain, HTTP) |
| 8766 | WebSocket – browser ↔ backend (WSS, HTTPS/PWA) |
| 7912 | Spoolman – filament manager UI and API |
| 3030 | WebSocket – backend ↔ printer (CC1/SDCP) |
| 80 | HTTP – file upload to the printer (CC1, and CC2 `PUT /upload`) |
| 3000 | UDP – printer discovery broadcast (CC1) |
| 1883 | MQTT – CC2 printer broker (on the printer, not the server) |

## Development

Run the test suite locally:

```
pip install -r requirements-dev.txt
ruff check .
pytest
```

`ruff check .` lints the code with the rules in [`ruff.toml`](ruff.toml). Tests run offline against fixtures — no real printer or Spoolman instance needed. CI runs the same lint and suite on every pull request and on pushes to `dev`/`main`; the Docker image is only built and published once tests pass.

`GET /api/health` reports version, uptime, and per-printer connection status (name/type/connected, no IPs or access codes). No login required — it's what the Docker `HEALTHCHECK` and any external uptime monitoring hit.

## Tested firmware

Spooler talks to printers with reverse-engineered protocols, which can break when a manufacturer changes its firmware. The firmware versions known to work are listed in [`printers/tested_firmware.json`](printers/tested_firmware.json) (exact versions, or patterns with `*`, per printer type). A printer running anything else shows a small yellow **untested firmware** notice on its card — information only, nothing is blocked — and Spooler logs when a printer's firmware changes (you can also get a notification: Settings → Notifications → *Firmware changed*).

If you run a firmware version that works, add it to `tested_firmware.json` in the same pull request as any fix it needed (and say in the PR how you tested). If it doesn't work, please open an issue with the version.

## Stack

- **Backend** – Python 3.12, `asyncio`, `websockets`, `aiomqtt`, `bcrypt`
- **Frontend** – Vanilla HTML/CSS/JS, no build step
- **Spool manager** – [Spoolman](https://github.com/Donkie/Spoolman) (official Docker image)
- **Filament database** – [SpoolmanDB](https://github.com/Donkie/SpoolmanDB)

## Contributing

Bug reports, test results from your own printer and pull requests are welcome. Tell us what works on your printer and firmware (there is an issue template for it), or pick something small to start with. See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run the tests and open a pull request (against `dev`).

## Contributors

- [snazy2000](https://github.com/snazy2000) — modular backend refactor (auth, discovery, spoolman, printers modules), AMS/Canvas multi-material hub support
- [foobarth](https://github.com/foobarth) — ruff linting in CI and the cleanup it found, `setup.sh` installing the full requirements (CC2 and push without Docker), frontend checks in CI, a full raw MQTT capture of a CC2 print that settled how a print ends (a finished print now always wins over a passing pause or stop code), the fix for a CC2 print being charged the previous print's filament when it starts with a pre-heat (#73), normalised temperature, progress, layer and speed values in the printer status for every printer type (#70), a verified list of the CC2's status fields in [CC2_INTEGRATION.md](CC2_INTEGRATION.md) (#71), an internal event bus where printers publish events and notifications, webhooks and other channels subscribe, with that machinery checked by mypy in CI (#78), an optional browser address for the Spoolman button for cluster-internal setups (#77), the CC2 captures that would settle filament slot assignment (#76), the MQTT integration with Home Assistant discovery and camera snapshots (#79), notification channel settings that show switches and number fields by type (#84), a test that every settings field type gets a working control (#86), and test reports from Kubernetes and CC2 firmware 02.01.01.13
- [zazab](https://github.com/zazab) — a login that survives closing the app: the session cookie keeps its lifetime, so an installed PWA stays signed in (#80)

---

## Acknowledgements

CC2 support would not have been possible without these projects:

- [CentauriCarbon2](https://github.com/elegooofficial/CentauriCarbon2) by Elegoo (official, GPL-3.0) — firmware source; full MQTT method table (`method.h`), print state strings (`print_stats.cpp`), Canvas/AMS RFID filament struct (`canvas_dev.h`), sub_status codes, `gcode_move` speed/extrude factor fields
- [centauri-sentinel](https://github.com/LegalMarc/centauri-sentinel) by LegalMarc (MIT) — MQTT client details, topic structure, partial-status deep-merge, MJPEG grabber
- [elegoo-homeassistant](https://github.com/danielcherubini/elegoo-homeassistant) by danielcherubini (MIT) — CC2 MQTT transport, access-code config, sub_status constants and method 1046 file metadata
- [elegoo-link](https://github.com/ELEGOO-3D/elegoo-link) by ELEGOO-3D (Apache-2.0) — CC2 MQTT method reference (method 1045 thumbnail, method 1046 file detail)
- [CentauriCarbon](https://github.com/elegooofficial/CentauriCarbon) by Elegoo (official, GPL-3.0) — CC1 firmware source; the error codes the printer shows on its screen (the English wording of those messages in `printers/error_codes.py` is taken from the firmware's `translation.csv`)
- [sdcp-centauri-carbon](https://github.com/WalkerFrederick/sdcp-centauri-carbon) by WalkerFrederick — SDCP v3.0 protocol documentation (CC1)
- [pycentauri](https://github.com/tholterhus/pycentauri) by tholterhus — notes on Centauri Carbon firmware behaviour (connection slots, quirks)
- centauri-carbon-dashboard (open source) — CC1 print speed control reference (SDCP Cmd 403 / PrintSpeedPct)
- [Spoolman](https://github.com/Donkie/Spoolman) by Donkie — open-source filament spool manager
- [SpoolmanDB](https://github.com/Donkie/SpoolmanDB) by Donkie — filament database for catalogue import
