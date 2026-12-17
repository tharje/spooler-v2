---
sidebar_position: 1
---

# Getting started

Install Spooler, log in for the first time and add your printers.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Install:** Docker (`docker compose`, amd64 and arm64), or a Raspberry Pi with `setup.sh`.
- **First login:** the login set at install (or the old single login) becomes the first admin. Change the password under Settings → Password.
- **Adding a printer:** Settings → Printers. Elegoo printers on the network are found by UDP discovery; others are added by address.
- **Features:** Settings → Features turns each optional feature on or off.
- **New version notice (off):** checks GitHub once a day and shows a notice in the footer. Nothing about you is sent.
- **Report problem:** a footer button that builds a redacted diagnostics report and opens a prefilled GitHub issue. Nothing is sent by itself.
