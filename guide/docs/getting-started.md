---
sidebar_position: 1
---

# Getting started

Install Spooler, create your account, add your printers and choose which features you want.

## What you need

- A computer on the same network as your printers that stays on: a small home server, a NAS or a Raspberry Pi 4 or 5.
- A 64-bit operating system (amd64 or arm64), about 1 GB of RAM (2 GB is comfortable) and 2 GB of free disk.
- [Docker](https://docs.docker.com/get-docker/), or Python 3 if you'd rather not use Docker (the Docker image runs 3.12).

Idle with one printer, Spooler uses about 40 MB of RAM and Spoolman about 105 MB. Camera streaming and picture collection add load while a print runs.

## Install with Docker

This is the recommended way. You don't need to clone anything: download the compose file and start it.

```bash
curl -fsSL https://raw.githubusercontent.com/spooler-v2/spooler-v2/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

This starts two containers: Spooler and [Spoolman](https://github.com/Donkie/Spoolman), the spool inventory Spooler uses for filament. Their data lives in the Docker volumes `spooler_data` and `spoolman_data`, which survive restarts and updates.

Open `http://<server-ip>:8080` in a browser.

On a Raspberry Pi, a Synology or Unraid NAS, or in Portainer, see [Raspberry Pi, NAS and Portainer](install-platforms.md) for what's different there.

:::note[Linux only]
The compose file uses `network_mode: host`, so Spooler can find printers on your network. Docker's host networking only works on Linux. On macOS or Windows, install with Python instead.
:::

Useful commands:

```bash
docker compose logs -f     # follow the log
docker compose down        # stop (your data stays)
```

## Install with Python

```bash
git clone https://github.com/spooler-v2/spooler-v2.git
cd spooler-v2
./setup.sh
```

`setup.sh` creates a Python environment and installs what Spooler needs. For a release (`git checkout v3.0.0`), it downloads that release's ready-built pages, so you don't need Node. Between releases it builds the pages with `npm` if Node is installed.

With Python, Spoolman isn't started for you. Run it separately as its [documentation](https://github.com/Donkie/Spoolman) describes, and enter its address under **Settings → Services and data**.

## Your first login

The first time you open Spooler, it asks you to **create an account**. Choose a username and password. This first account is an **Admin** and can do everything, including adding other users later (see [Users and roles](users.md)).

Change your password at any time under **Settings → Change password**.

:::tip[A network you fully trust]
On a network where you don't want a password at all, create a `.env` file next to `docker-compose.yml` with `AUTH_ENABLED=false` and run `docker compose up -d` again. Anyone who can reach Spooler can then do everything, so only do this at home behind your router.
:::

## Add your printers

Go to **Settings → Printers** and press **Add printer**.

- **Discover on network** finds Elegoo printers on your network. Pick one, give it a name and add it.
- **Add manually** is for a printer that discovery doesn't find, or one of another make. Choose the **Printer type** and enter its IP address.

Some printers need one more thing:

| Printer | What to enter |
|---|---|
| Elegoo Centauri Carbon (CC1) | Nothing more |
| Elegoo Centauri Carbon 2 (CC2) | The MQTT password from the printer's screen, under **Settings → Network** |
| Prusa (PrusaLink) | The API key from the printer's PrusaLink settings |
| Klipper (Moonraker) | The Moonraker host's address (port 7125). An API key only if your Moonraker requires one |

Spooler saves the printers and reconnects to them by itself after a restart. See [Printers](printers.md) for what each type supports.

:::tip[A fixed address]
Give each printer a fixed IP address in your router (a DHCP reservation). If a printer's address changes, Spooler can't reach it until you correct it under **Settings → Printers**.
:::

## What you get out of the box

Without switching anything on, Spooler gives you:

- the [printer cards](printers.md#the-printer-card) with live status, camera and controls;
- the printers' files, with [upload](printers.md#files-on-the-printer) from your computer;
- [Spoolman](spools.md) and filament tracking;
- [statistics and history](history.md), with a picture of every finished print;
- [notifications](notifications.md) on every channel;
- the [service logbook](printers.md#service-logbook);
- [webhook buttons](integrations.md#webhook-buttons) and the [MQTT integration](integrations.md#mqtt-and-home-assistant);
- [backup and restore](backup.md), and the **Report bug** button.

Each of these can be switched off under **Settings → Features**.

## What you can switch on

These are off until you switch them on under **Settings → Features**:

- the [print queue](printing.md#the-print-queue), and [upload from slicer](slicers.md) on top of it;
- [print requests](printing.md#print-requests) from family, friends or a web shop;
- [Canvas auto-link](spools.md#canvas-auto-link) (CC2);
- [advanced control](printers.md#advanced-control) of heaters, fans and motors;
- [spaghetti detection](camera.md#spaghetti-detection) and [picture collection](camera.md#picture-collection);
- [Telegram commands](notifications.md#telegram-commands);
- the [new version notice](#updating);
- the [external API](api.md).

A feature that's off disappears from the menus, and Spooler refuses requests for it, so nobody can use it by accident.

## Use it on your phone

Spooler works in any browser. To get it as an app on your home screen:

- **Android (Chrome):** open Spooler, tap **⋮** → **Add to Home Screen**.
- **iPhone (Safari):** open Spooler, tap **Share** → **Add to Home Screen**.

For a full-screen app and browser push notifications, open Spooler over HTTPS:

- `https://<server-ip>:8443` uses a self-signed certificate. Download it from that address and install it on the phone first.
- [Tailscale serve](https://tailscale.com/kb/1312/serve) gives a valid certificate by itself, and reaches Spooler from outside your home too.

## Updating

```bash
docker compose pull && docker compose up -d
```

Spooler makes a backup before it starts on a new version (see [Backup, restore and updating](backup.md)). To hear when a release is out, switch on **New version notice** under **Settings → Features**. Once a day it asks GitHub whether a newer release exists and shows a small notice in the footer. Nothing about you or your printers is sent, and nothing updates by itself.

## Something doesn't work

Press **Report bug** in the footer, next to the version number. Spooler shows a diagnostics report: its version, the printer types and firmware, which features are on, and recent log lines. IP addresses, serial numbers, printer names, MAC addresses and access codes are removed. Read it, then copy or download it, or open a prefilled issue on GitHub. Nothing is sent unless you do.
