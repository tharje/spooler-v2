---
sidebar_position: 3
---

# Printing and the queue

Starting prints, the print queue, planned starts and print requests.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Files on the printer:** list, details, thumbnail, delete, and start with options:
  - timelapse
  - levelling
  - smooth plate (CC2)
  - Canvas slot per colour (CC2)
- **Upload from the browser:** a file goes to CC1, CC2, Moonraker or PrusaLink, optionally starting right away.
- **Print queue (off):** jobs with requirements (printer type, material). A matching free printer picks the next one, but never starts it before you confirm the plate is clear. Queue page.
- **Queue job times:** "not before" and "finish by" per job.
- **Planned start:** "start at" a time, or "finish by" a time, from the start dialog.
- **Print requests (off):** people with the Family role ask for a print with a link or a file. Requests land in the queue's Inbox; Requests page.
- **Pause marks:** the card shows the slicer's planned pauses (M600 and similar) ahead of time.
- **Slot colour warning:** the start dialog warns when a slot's colour clearly differs from the tool's.
