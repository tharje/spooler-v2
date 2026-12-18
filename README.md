<!-- When you change this README (features, install, supported printers, disclaimer), also review docs/index.html, the project's web page, and update it to match. -->
# Spooler v2

**One browser tab for all your Elegoo Centauri Carbon printers (CC1 and CC2).** Watch every printer live with its camera, queue up the next prints, let family and friends ask for a print, and keep track of every gram of filament with Spoolman. Spooler runs on your own server, needs no cloud account, and installs as an app on your phone.

**[Try the demo](https://spooler-v2.github.io/spooler-v2/demo/)** in your browser: the real Spooler with made-up printers and data, nothing to install.

Experimental support for **Prusa (PrusaLink)** and **Klipper (Moonraker)** printers is also included.

![Status: printing, paused, idle, complete](https://img.shields.io/badge/CC1%20%26%20CC2-supported-brightgreen)
![Prusa](https://img.shields.io/badge/Prusa%20(PrusaLink)-experimental-orange)
![Klipper](https://img.shields.io/badge/Klipper%20(Moonraker)-experimental-orange)

> **Disclaimer.** Spooler is an independent project and is not affiliated with, endorsed by, or supported by ELEGOO, Prusa Research, or the Klipper/Moonraker projects. ELEGOO, Centauri Carbon, Prusa, PrusaLink, Klipper and Moonraker are trademarks or names of their respective owners and are used here only to say which printers Spooler works with.

![Dashboard with a CC1 and a CC2 printing: live camera, progress with the slicer's pause, temperatures, filament used and the CC2's Canvas slots linked to Spoolman spools](docs/images/dashboard.png)

## What you get

- **Every printer on one screen** – live camera, progress, layer, time left, temperatures and the filament used so far, with pause, resume, stop, speed and light
- **A print queue** – line up g-code files for a printer or a printer type, see when each will be done, and start the next one when the plate is clear. A list or a kanban board
- **Print requests** – family and friends ask for a print with a link or a model file, from inside Spooler or from a public request page, and follow it until it is printed
- **Straight from the slicer** – OrcaSlicer, Elegoo Slicer, PrusaSlicer, and Cura through its OctoPrint plugin, can send files directly into the queue
- **Filament that adds up** – Canvas slots and single spools linked to [Spoolman](https://github.com/Donkie/Spoolman), with the grams each print used deducted from the right spool, and a warning when the loaded filament doesn't match the job
- **History and statistics** – every print with the picture taken when it ended, success rate, print time and filament per day, printer and material, CSV export
- **Notifications** – browser push, ntfy, Telegram, Discord or a webhook, optionally with a camera picture
- **Service logbook** – what you did to each printer, and a reminder when the next service is due
- **Several users** – roles that decide what each person may do and which printers they see, and a Me page with their own prints and milestones
- **Fits your setup** – MQTT with Home Assistant discovery, an external API, webhook buttons, spaghetti detection with your own Obico detector, backup and restore

| Print queue (board) | Print requests |
|---|---|
| ![Queue board: Inbox with print requests, Waiting jobs with projects and priorities, one lane per printing printer, prints to check and finished prints with their end picture](docs/images/queue-board.png) | ![Print requests: each request with who asked, its link, colour and how many, and where it is from New to Done](docs/images/requests.png) |
| **The public request page** | **Filament spools (Spoolman)** |
| ![The request page for people without a login: what they would like, a link to the model, colour, how many and when they need it](docs/images/ask.png) | ![Spools stacked by brand, material and colour, with search, filters and where each spool is](docs/images/spools.png) |
| **Stats and history** | **Me page** |
| ![Stats: prints, success rate, print time and filament per day, by material and printer, results and why prints stopped](docs/images/stats.png) | ![Me page: role, own prints with records and milestones](docs/images/me.png) |
| **Advanced control (CC2)** | **Service logbook** |
| ![Advanced control panel: live temperatures, tabs for heat, fans, move, calibration and log](docs/images/advanced-control.png) | ![Service logbook: parts per printer counting down to their next service](docs/images/service.png) |

> **Branches**
> - `main` — latest stable release. This is what the Docker image (`ghcr.io/spooler-v2/spooler-v2:latest`) is built from.
> - `dev` — active development. New features and fixes land here first and are tested before being merged to `main`.
> - `v3` — the road to Spooler 3.0 (a SQLite store and a plugin system). 2.5 is the last release before it; see [the compatibility notes](docs/frontend-compatibility.md).

## Quick start

**Requires:** [Docker](https://docs.docker.com/get-docker/)

```bash
curl -fsSL https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

Open **`http://<server-ip>:8080`** in your browser. On first visit you will be prompted to create a username and password.

> **Note:** `network_mode: host` is required on Linux. On **macOS or Windows**, Docker's host networking does not work — use the [Python setup](#option-b--python-no-docker) instead.

---

## Features

### Printers

- **Live status** – idle, preparing, printing, paused, complete, cancelled, error – with what the printer is doing while it prepares (heating, homing, leveling, loading filament …) and the cause and error code when a print pauses or fails
- **Camera feed** – MJPEG stream from each printer, proxied through Spooler behind the login
- **Progress** – layer, percentage, elapsed and remaining time, and the pauses the slicer put in the file marked on the progress bar with when each comes up
- **Temperatures** – nozzle, bed and chamber with their targets
- **Controls** – pause, resume, stop, print speed (CC1 and CC2) and the light, with an optional [automatic light](#automatic-light)
- **Starting prints** – preview picture, build plate, time-lapse and bed levelling before a print starts; on a Canvas printer, pick the slot for each colour
- **Files** – list, [upload](#file-upload), start and delete files on the printer
- **Canvas / AMS multi-material** – the filament slots, each linkable to a Spoolman spool
- **Auto-discovery** – finds printers on the local network
- **[Advanced control](#advanced-control)** (optional, CC2) – temperatures, fans, moving and homing, auto leveling, PID and resonance test, with an idle guard for forgotten heating

### Queue and requests

- **[Print queue](#print-queue)** – jobs with the slicer's preview, print time and filament; priorities and due dates, projects, notes and reference numbers; when each job should be done; a list or a kanban board; nothing starts until you say the plate is clear
- **[Upload from slicer](#upload-from-slicer)** (optional) – send files from the slicer straight into the queue's Inbox
- **[Print requests](#print-requests)** (optional) – a request page for family, friends or a web shop; requests land in the queue's Inbox

### Filament

- **[Filament tracking](#filament-tracking)** – live grams per print, deducted from the right spool, also per Canvas slot. A printer that reports no extrusion (the CC1 on newer firmware) is booked with the slicer's estimate
- **[Spoolman](#spoolman)** – the spool inventory, with low spool warnings and a retry queue when Spoolman can't be reached
- **Filament catalogue import** – a brand's filament types (Elegoo and others) from SpoolmanDB

### Keeping track

- **[Stats & history](#stats--history)** – statistics per period and printer, every print with its end picture and a reference number, CSV export
- **[Notifications](#notifications)** – browser push, ntfy, Telegram, Discord or a webhook for started, complete, paused, failed, filament runout, offline, hot nozzle, low spool and more, each user with their own choice; Telegram can also answer `/status`
- **Service logbook** – what you did to each printer (lubrication, nozzle, belt …) and a reminder after a set number of print hours or days; each printer's past errors and a reference list of error codes
- **[Spaghetti detection](guide/docs/camera.md#spaghetti-detection)** (optional) – watches running prints through the camera with an [Obico](https://github.com/TheSpaghettiDetective/obico-server) detector you run yourself
- **[Picture collection](#picture-collection)** (optional) – saves camera pictures during prints, with labels, for your own failure-detection data

### Users, access and integrations

- **[Authentication](#authentication)** – password login, set up in the browser on first visit
- **[Users and roles](#users-and-roles)** – Admin, Operator, Viewer, Family or your own roles, and a Me page per user
- **[PWA](#install-as-pwa)** – installs as an app on Android and iOS; **HTTPS** with a self-signed certificate on port 8443, works with Tailscale serve
- **MQTT integration** (optional) – status, temperatures, progress, filament and camera pictures to your own MQTT broker, with Home Assistant discovery; `mqtt://` and `mqtts://`
- **[External API](#external-api)** – API keys for your own programs (print history, pictures, reference numbers, slicer upload, print requests)
- **Webhook buttons** – your own buttons that call a webhook, with an optional bearer token for authenticated APIs (for example Home Assistant's REST API). A power button can also be a **Home Assistant** or **Shelly** switch: enter its address, press **Detect**, and pick the plug.
- **[Backup & restore](#backup--restore)** – one zip with everything, automatic daily backups
- **[New version notice](#new-version-notice)** (optional) – a small notice when a newer release is out; nothing about you is sent
- **Feature switches** – turn camera, notifications, backups, Spoolman, upload, statistics and more on or off under Settings → Features

> Some of this is new and still in testing on real hardware — notably the notification channels, Centauri Carbon 2 file upload, the status details for the Centauri Carbon 1, and the print pictures. If something misbehaves, use **Report bug** in the footer.

---

## Installation

### Option A – Docker (recommended)

No git clone needed. Just download the compose file and start:

```bash
curl -fsSL https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml -o docker-compose.yml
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
git clone https://github.com/spooler-v2/spooler-v2.git
cd spooler-v2
./setup.sh
```

Check out a release (`git checkout v2.5.0`) to get its pages without Node: `setup.sh` downloads that release's ready build and checks it. Between releases it builds them with `npm` if Node is installed. With neither, Spooler starts and the page at `/` says how to build it (`cd web && npm ci && npm run build`).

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
- **Canvas auto-link** (CC2, off by default) – when you scan a tag or set a slot on the printer, Spooler links the one spool with that material and a close color; when it can't tell which spool it is, the slot asks

---

## Backup & restore

Settings → **Backup** lets you download a zip of what Spooler keeps, and restore from one later: printers, history, spool-tray links, users and roles, feature switches and integration settings, notification settings and channels, webhook buttons, the print queue's jobs (with their projects, notes, priorities, due dates and reference numbers), print requests, the service log, the Spoolman retry ledger, and plugin settings, secrets and files (`DATA_DIR/plugin-data/` plus `DATA_DIR/instance.key`). The history and ledger live in `DATA_DIR/spooler.db`, so the zip carries a consistent snapshot of it (`VACUUM INTO`); a restore also drops any print that was still running when the backup was taken. An older 2.x backup without the database restores by re-importing its `history.json`.

- **Keep `DATA_DIR` on local disk.** SQLite's write-ahead log is unsafe on an NFS/SMB share; Spooler logs a warning at startup and names the filesystem in the diagnostics report when it detects one.

- **Include files** adds the large content too: the queue's g-code files and previews, the files sent with print requests, and the pictures of finished prints. Off by default; automatic backups leave them out.
- Printer access codes (CC2 MQTT password, Moonraker/PrusaLink API key) are left out of the download by default — check **Include secrets** if you want them included.
- **Include plugin secrets** is on by default: the backup then carries `instance.key` beside the encrypted plugin secrets, so a restore on another machine still decrypts them. Unchecked, the key stays out; after restoring, every plugin secret must be entered again. Treat a backup with the key like the secrets themselves.
- Restoring overwrites current data with the backup's contents. A safety copy of whatever was there before is taken automatically first, in case you need to undo it.
- Spooler **restarts immediately** after a successful restore to apply it everywhere — your browser will reconnect on its own after a few seconds.
- Automatic backups are taken daily and before version upgrades, kept in `DATA_DIR/backups/` (last 7 by default — see `.env.example` for `SPOOLER_AUTO_BACKUP_DAILY` / `SPOOLER_BACKUP_KEEP`), and listed in the same Settings page for download.

### Downgrading to 2.x

3.0 keeps the history in `DATA_DIR/spooler.db`. Before running a 2.x image on the same data, export it as the old `history.json`:

- download `GET /api/history/export`, or in the container run `docker compose exec spooler python3 server.py --export-history history.json`;
- put the file at `DATA_DIR/history.json`, next to `spooler.db`. 2.x reads that file and ignores the database.

Prints recorded after the export exist only in the database. When 3.0 starts again after the 2.x run, it imports the prints 2.x added to `history.json` by id. It never overwrites a print it already has, so edits 2.x made to an existing print are not applied; prints 2.x deleted stay in the database. The file is left as 2.x wrote it.

The export covers history only. The Spoolman retry ledger also lives in `spooler.db` in 3.0; 2.x reads `DATA_DIR/spoolman_ledger.json`, which the 3.x one-time import leaves untouched and therefore stale. Before downgrading, reconcile that ledger by hand (or remove `spoolman_ledger.json` so 2.x starts with an empty one) so 3.x deductions are not sent to Spoolman again.

---

## File upload

Open a printer's file browser and use **Upload** (or drop a `.gcode`/`.gco`/`.bgcode` file on the box) to send a file to the printer, optionally starting the print right away. Supported on Elegoo CC1 and CC2, Moonraker and PrusaLink printers (CC2 upload follows the same method Elegoo's own slicer uses — chunked `PUT /upload` on port 80 — and is verified on a real CC2; Moonraker/PrusaLink are not yet verified on real printers). Files are streamed through `DATA_DIR/uploads/` (never held in memory) and deleted once sent; leftovers older than 24 h are removed at startup. The size limit is `SPOOLER_MAX_UPLOAD_MB` (default 500). Can be switched off under Settings → Features (`file_upload`).

## Print queue

Switch it on under Settings → **Features** → *Print queue*, then open **Queue** in the side menu. Add g-code files there (pick or drop them), [from your slicer](#upload-from-slicer), or from a file already on a printer.

- **Jobs** – queue a file for a printer type or for one printer. Each job shows the slicer's preview picture and what the file says about it: print time, grams and metres of filament, filament type and colour, layers and layer height. A multicolour print lists each filament with its colour and grams.
- **Order** – the next job is at the top; ▲▼ change the order. A job has a priority, **Urgent**, **High**, **Normal** or **Low**, set when you add it or under **Details**, which puts it ahead of or behind the others and shows as a badge (Normal shows none).
- **Due dates** – give a job a **Due** date instead and Spooler sets the priority itself from the time left once the print time is taken off: under a day Urgent, under three days High, over two weeks Low, otherwise Normal, kept up to date as the date comes closer. The job shows when it is due, and **Late** in red once it has passed.
- **Notes, projects and reference numbers** – a job can carry a short note ("start after the flow test"), a project ("Calibration") and a reference number (an order number, say), written when you add it or later with **Details**, also once it has printed, by whoever added it or may manage the queue. Each project gets its own colour, and tapping one shows only its jobs. When a queued job prints, its reference number becomes the print's **Reference number** in the history, and its project and note go along too; changing any of them on the job later changes the history entry as well.
- **When it will be done** – above the list, each printer with jobs shows how many, their total print time and when it should be done, and each job shows its own **Done ~14:30** (and on which printer, when any of several could take it), counting from the print on now and the jobs ahead of it, with no time between prints for clearing the plate.
- **Starting** – a job waits for a free printer and starts only when you tap **Plate clear – start**, which opens the start dialog: the filament slot for each tool, bed levelling, time-lapse and build plate. The job then shows **Printing**, with a progress bar that follows the printer card, until the print is over, and **Done**, **Error** or **Stopped** after it.
- **Filament check** – with Spoolman on, a job still waiting gets a yellow warning when the spool in its printer (a linked Canvas slot, or the spool whose Spoolman location is the printer) is another material or has too little left for it, by the slicer's figure plus 5 %; with several possible printers it warns only when none of them has it. Pressing Start with the wrong material loaded asks **Start anyway?** first.
- **After the print** – a finished job shows the picture taken when its print ended (tap it for the full size), **✓ OK** and **✗ Failed** for your own verdict on how it came out, which goes into the print's history entry too (**Clear verdict** moves it back to Check it), and **Print again**, which queues the same file once more with its project, reference number and note.
- **Board** – **Board** above the list shows the same jobs as a kanban board on this device: **Inbox**, **Waiting** (the job ready on a printer first, then the queue in order), **Printing** (one lane per printer), **Check it** (printed, no verdict yet) and **Finished**. Drag a waiting job to another place, or onto a printer to start it there: the usual start dialog opens and nothing starts until you press its button; a busy printer takes it next instead (**Any printer** on the job undoes that). Drag a print from Check it to Finished to mark it OK; on a phone, hold the card a moment before dragging. Every move has a button too.

## Upload from slicer

Off by default (Settings → **Features** → *Upload from slicer*). Send files from OrcaSlicer, Elegoo Slicer, PrusaSlicer, or Cura (through its OctoPrint connection plugin) straight into the queue:

1. Create an API key with the scope **Upload to the queue** under Settings → **API access**.
2. In the slicer, add Spooler as a physical printer with Host Type **Octo/Klipper** (OctoPrint), the URL `http://<spooler>:8080/octoprint` and that API key.

**Upload** puts the file in the queue's **Inbox** (a column of its own on the board, a section at the top of the list), where it waits, without a printer, until you set what it needs and press **To queue** or drag it to Waiting. **Upload and print** puts it straight in the queue. The printer type comes from the printer model the slicer wrote in the file, and a folder in the name (`Garmin/stand.gcode`) becomes the project.

### OrcaSlicer as a Moonraker printer (filament sync)

OrcaSlicer (2.3.2 or newer) can also add Spooler as a **Moonraker** printer. Orca then reads which filament is in each slot (the printer's slot report, filled in from the linked Spoolman spool) and picks the right filament profiles by itself. Orca keeps only the host and port of a Moonraker address, so the API key says which printer it is:

1. Under Settings → **API access**, create a key for one printer: **Upload to the queue** to send files into that printer's queue, or **Send to a printer and start it** to send them straight to the printer.
2. In Orca, add a physical printer with Host Type **Moonraker**, the host `<spooler>:8080` (no path) and that key.

Make one key, and one printer in Orca, per printer and per choice. With a queue key, **Upload** puts the file in the **Inbox** for that printer and **Upload and print** puts it in its queue, to start once you confirm the plate is clear. With a direct key, **Upload** sends the file to the printer and **Upload and print** also starts it, refused while the printer is busy or when a plugin's print-start check refuses it (`409` with the reason). G-code sent from the slicer to the printer is refused with every key. It works for every printer that reports its slots and can take files, whichever driver it comes from.

## Print requests

Off by default (Settings → **Features** → *Print requests*). People ask for a print with a link (Printables, MakerWorld, Thingiverse …), model files or pictures, the colour and material, how many, and when they need it by.

- **From inside Spooler** – give family and friends a login with the **Family** role. They ask under **Requests** in the side menu and see where each request is.
- **From outside, without a login** – the request page at `/ask` (for example `http://<spooler>:8080/ask`). Create an API key with the scope **Ask for prints** under Settings → **API access**; Spooler then shows a link with the key in it to share, or lets you download the page with the key filled in to put on another web server. Whoever asks gets a link to follow their request. A web shop can use the same API: `POST /api/external/v1/requests` with that key (see the [API page of the guide](guide/docs/api.md)).

New requests land in the queue's **Inbox** and you get a notification. Approve or decline them there with a short reply, then add the g-code (or link a queue job that is already there): the request follows the queue job by itself through **In queue**, **Printing** and **Done**, with the planned start and end, and the person who asked can choose to be told when it moves along.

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

Other programs can read the print history, pictures and statistics and change reference numbers through a small HTTP API with API keys. It is off until you switch it on under Settings → **API access**. See the [API page of the guide](guide/docs/api.md).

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
| 8080 | HTTP – web UI and same-origin WebSocket (`/ws`) |
| 8443 | HTTPS – web UI and WebSocket (`/ws`, self-signed cert, needed for PWA) |
| 8765 | Old WebSocket port (plain, HTTP), kept for older clients, removed in 3.1 |
| 8766 | Old WebSocket port (WSS, HTTPS/PWA), kept for older clients, removed in 3.1 |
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

The pages live in [`web/`](web/README.md): `cd web && npm ci`, then `npm run check` (types), `npm test` (Vitest) and `npm run build`. `ruff check .` lints the Python with the rules in [`ruff.toml`](ruff.toml). Tests run offline against fixtures — no real printer or Spoolman instance needed. CI runs the same lint and suite on every pull request and on pushes to `dev`/`main`; the Docker image is only built and published once tests pass.

`GET /api/health` reports version, uptime, and per-printer connection status (name/type/connected, no IPs or access codes). No login required — it's what the Docker `HEALTHCHECK` and any external uptime monitoring hit.

## Tested firmware

Spooler talks to printers with reverse-engineered protocols, which can break when a manufacturer changes its firmware. The firmware versions known to work are listed in [`printers/tested_firmware.json`](printers/tested_firmware.json) (exact versions, or patterns with `*`, per printer type). A printer running anything else shows a small yellow **untested firmware** notice on its card — information only, nothing is blocked — and Spooler logs when a printer's firmware changes (you can also get a notification: Settings → Notifications → *Firmware changed*).

If you run a firmware version that works, add it to `tested_firmware.json` in the same pull request as any fix it needed (and say in the PR how you tested). If it doesn't work, please open an issue with the version.

## Stack

- **Backend** – Python 3.12, `asyncio`, FastAPI/uvicorn/Pydantic, `websockets`, `aiomqtt`, `bcrypt`
- **Frontend** – [SvelteKit](https://svelte.dev/docs/kit) (Svelte 5) with [shadcn-svelte](https://www.shadcn-svelte.com/), built to static files in `web/`. Docker and each release ship the build, so running Spooler needs no Node
- **Spool manager** – [Spoolman](https://github.com/Donkie/Spoolman) (official Docker image)
- **Filament database** – [SpoolmanDB](https://github.com/Donkie/SpoolmanDB)

## Contributing

Bug reports, test results from your own printer and pull requests are welcome. Tell us what works on your printer and firmware (there is an issue template for it), or pick something small to start with. See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run the tests and open a pull request (against `dev`).

## Contributors

- [snazy2000](https://github.com/snazy2000) — modular backend refactor (auth, discovery, spoolman, printers modules), AMS/Canvas multi-material hub support
- [foobarth](https://github.com/foobarth) — a valuable part of the team: code, reviews and design across the backend, the printers and CI, and test reports from his own printers
- [zazab](https://github.com/zazab) — a login that survives closing the app: the session cookie keeps its lifetime, so an installed PWA stays signed in (#80)
- [jarretlavallee](https://github.com/jarretlavallee) — Canvas auto-link: Spooler links the spool a scanned or hand-set slot matches, and asks when it can't tell (#206)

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
