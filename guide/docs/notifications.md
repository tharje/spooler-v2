---
sidebar_position: 6
---

# Notifications

Where Spooler tells you what happened, and how each person picks what they hear about.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Channels:**
  - web push
  - ntfy
  - Telegram
  - Discord
  - webhook (JSON)
  - MQTT (`spooler/notification`)

  Settings → Notifications.
- **Per user:** each user picks events and their own channels, for the printers they can see.
- **Plugins:** an admin enables a plugin's notifications and its templates under Settings → Notifications → Plugins; each template then appears as an ordinary event users can choose or ignore.
- **Telegram commands (off):** `/status` and `/picture` from the configured chat. They only read; nothing controls a printer.
