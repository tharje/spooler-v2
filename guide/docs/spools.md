---
sidebar_position: 4
---

# Spools

Spooler keeps track of your filament with [Spoolman](https://github.com/Donkie/Spoolman), an open-source spool inventory. You link each spool to the slot or printer it's in. Spooler then deducts what every print really used from the right spool, and warns you before a print runs short or starts on the wrong material.

## Spoolman

The Docker install starts Spoolman next to Spooler, on port 7912, and connects them. Nothing more to set up. If you run Spoolman yourself, enter its address under **Settings → Services and data** (see [Integrations](integrations.md#spoolman-connection)).

You can switch the whole integration off under **Settings → Features → Spoolman integration**.

## The Spools page

**Spools** in the side menu shows your filament in Spoolman: what is left on each spool, and which printer it's on.

- Spools are **stacked** by brand, material and colour, with the total that's left.
- **Search** by brand, colour or printer, and filter by material. **Low / empty** shows only spools with under 10 % left or none at all.
- **Add spool** adds one: brand, material, colour and colour name, weight, density and diameter. A barcode (EAN) can be scanned with the phone's camera or typed in, and fills in what it knows.
- The **Spoolman** button opens Spoolman's own interface for everything else.

**Filament catalogue import** (under **Settings → Services and data**) imports a brand's filament types from SpoolmanDB, so you don't have to type them. Elegoo is preselected.

![The Spools page: spools stacked by brand, material and colour, with search, filters and where each spool is](/img/spools.png)

## Linking spools

Spooler needs to know which spool is where:

- **A printer with a Canvas or AMS**: link a spool to each slot from the slot on the printer card (**Link spool**).
- **A printer with a single spool**: assign a spool to the printer itself (**Assign spool**). Pick the material first, then the spool.

When you link a spool, Spooler sets its **location** in Spoolman to the printer's name (for example `CC2`), so Spoolman shows where it is too.

### Linking during a print

If you change a slot's link while a print is running in that slot, Spooler asks **What happened to the spool?**

- **I changed the spool**: you swapped spools mid-print. What was used so far stays on the old spool, and only the rest of the print goes to the new one.
- **The old link was wrong**: the slot held this spool all along. The whole print is charged to the new spool. A part already deducted from the wrong spool gets a note in the ledger, so you can correct it in Spoolman (see [The ledger](#the-ledger)).

## Canvas auto-link *(off)* {#canvas-auto-link}

On a CC2, a Canvas slot's record changes when you scan a spool's RFID tag or set the slot on the printer's screen. With **Canvas auto-link** switched on (under **Settings → Features**), Spooler uses that moment to link the spool for you:

- One spool in Spoolman has that material and a close colour: Spooler links it, and unlinks it from any other slot.
- Several match: nothing is linked, and the slot on the card asks you which one it is.
- None match: nothing is linked. Use **Link spool** yourself.

A link the printer contradicts is cleared, whether or not auto-link is on, so the next print isn't charged to a spool that's gone. That happens when the slot's record shows another material or a clearly different colour, when the spool is archived in Spoolman, or when the slot reported empty in the meantime.

## How filament is deducted

While a print runs, the card shows the grams used so far, per slot on a Canvas printer. The figure comes from the printer's own extrusion counter. A printer that doesn't report extrusion (the CC1 on newer firmware) is charged the slicer's estimate instead.

Spooler deducts filament from Spoolman:

- **during the print**, every 10 g by default, so Spoolman stays close to the truth on a long print;
- **when a spool stops feeding**, for example at a colour change on a Canvas, what that spool used is deducted from it straight away;
- **at the end of the print**, the rest. Cancelled and failed prints count too, because that filament was extruded.

Change the step under **Settings → Services and data**, in the Spoolman section: **Deduct during a print every N grams**. 0 deducts only when a spool stops feeding and at the end.

### The ledger

Every deduction goes through a **ledger** before it reaches Spoolman, kept on Spooler's disk. That way nothing is lost when Spoolman is down or Spooler restarts:

- an entry Spoolman didn't take is retried by itself, with longer waits each time;
- if Spooler stopped while sending, the entry waits for you instead of being sent twice, because Spoolman may already have it.

The **ledger card** on the Spools page lists the entries that need you, grouped per print:

- **Try again now** sends a waiting entry at once.
- **Discard** drops an entry without telling Spoolman. Spooler asks first, because that filament then never comes off the spool.
- **Done in Spoolman** clears a note on an entry Spoolman already has. For example: grams went to the wrong spool before its link was corrected, and you've fixed it in Spoolman by hand.

## Filament checks

With Spoolman on, Spooler checks the filament at three moments:

- **When a queue job waits** for a printer: a yellow warning if the spool in that printer is another material, or has too little left (the slicer's figure plus 5 %).
- **When you start a print**: the same check in the start dialog. With the wrong material loaded, it asks **Start anyway?** (see [Printing](printing.md#warnings-before-you-start)).
- **While the print runs**: the spools are weighed again every 5 % of the print or 10 g used. A spool that won't last the rest of the print gets a notice on the card and a **Too little filament** notification, once per print. A spool at or under your "almost empty" amount gets a **Spool almost empty** notification.

Set the "almost empty" amount, 100 g by default, under **Settings → Notifications → Spool almost empty**.
