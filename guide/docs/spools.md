---
sidebar_position: 4
---

# Spools

Spoolman, linking spools to slots and trays, and the checks that keep the right filament in the printer.

:::note[Being written]
This page is an outline. Each point below becomes a section with how it works and where to find it.
:::

- **Spoolman integration:** spool inventory on the Spools page. Filament is deducted after each print through a ledger that survives Spoolman being down; Retry and Discard live on the ledger card.
- **Tray links:** link a Spoolman spool to each Canvas slot or AMS tray. "Swap" and "correct" change a running print's accounting the right way.
- **Canvas auto-link (off, CC2):** scanning a tag or setting a slot on the printer links the matching spool; when it's unclear, the slot asks.
- **Filament checks:**
  - at queue pickup and start: wrong material, or too little left;
  - during a print: a spool running short.
- **Deduct during a print:** on a spool change and every N grams, not only at the end.
