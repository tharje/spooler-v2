---
sidebar_position: 13
---

# Backup, restore and updating

Spooler keeps everything in its data folder. A backup is one zip of that folder's contents. Spooler makes them by itself every day and before every upgrade, and you can download one at any time.

Everything is under **Settings → Backup**. The whole feature can be switched off under **Settings → Features → Backup & restore**.

## What a backup holds

Printers, history, spool links, users and roles, settings and features, notifications, webhook buttons, the service logbook, plugin data, the print queue's jobs and the print requests.

Left out on purpose:

- **A print in progress.** Restored on another day, its filament count would be wrong. So would a planned start: it would start a print on a plate nobody confirmed clear.
- **Installed plugins.** Their data and settings are in the backup, but the plugin code isn't. Install the plugins again after a restore.
- **The TLS certificate** and other things Spooler makes again by itself.
- **Spoolman's own data.** Your spools live in Spoolman, which keeps its own database (the `spoolman_data` volume in the Docker install). Back that up separately.

## Download a backup

Under **Download backup**, choose what to include, then press **Download**:

| Option | Default | What it does |
|---|---|---|
| **Include secrets** | Off | Printer access codes. Without them, enter the codes again after restoring. |
| **Include plugin secrets** | On | The key that unlocks plugin secrets, so a restore on the same machine just works. Without it, every plugin secret must be entered again. |
| **Include files** | Off | The queue's g-code files and previews, files sent with print requests, and pictures of finished prints. Can make the backup large. |

Keep a backup with secrets somewhere only you can read.

## Automatic backups

Spooler makes a backup by itself:

- **every day**, or every number of days you set under **Automatic backups → Interval** (0 switches it off);
- **before an upgrade**, the first time it starts on a new version, before it changes anything in its data;
- **before a restore**, so a restore can be undone.

A failed automatic backup is tried again: the daily one at the next hourly check, the one before an upgrade at the next start.

Automatic backups include secrets and leave out the large files. The newest 7 are kept, in the `backups` folder inside the data folder. They're listed under **Automatic backups**, each with **Download**.

The interval and the number kept can also be set in `.env`:

```env
SPOOLER_BACKUP_INTERVAL_DAYS=1
SPOOLER_BACKUP_KEEP=7
```

## Restore

1. Under **Restore from file**, choose the backup zip.
2. Confirm. The restore overwrites the current printers, history and settings.
3. Spooler checks the whole backup before it changes anything. A damaged file, or a backup from a newer Spooler version, is refused, and nothing changes.
4. Spooler makes a backup of what you have now, swaps the backup in, and restarts. Reload the page after a few seconds.

If anything goes wrong while the files are swapped, Spooler puts every old file back, and you keep what you had.

The Docker install restarts Spooler by itself. Outside Docker, start it again by hand.

A backup from Spooler 2.x can be restored too. Its history and filament ledger are imported as on an upgrade.

To restore an automatic backup, download it first, then restore that file.

## Updating

With Docker:

```bash
docker compose pull && docker compose up -d
```

On the first start of the new version, Spooler makes a backup before it changes anything, named `pre-upgrade-…`. It's marked with the version it came from. So if the new version doesn't work for you, go back to the previous image and restore that backup there.

To hear when a new version is out, switch on **New version notice** under **Settings → Features** (see [Getting started](getting-started.md#updating)).
