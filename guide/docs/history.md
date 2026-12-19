---
sidebar_position: 12
---

# Statistics and history

Spooler records every print: when it ran, how long it took, the filament it used and how it ended, with a camera picture of the result. **Stats** in the side menu shows what your printers made, and every print on its own.

Switch statistics off under **Settings → Features → Statistics**.

![The Stats page: prints, success rate, print time and filament per day, by material and printer, results and why prints stopped](/img/stats.png)

## Overview

The **Overview** tab sums up a **period**: **7 days**, **30 days**, **12 months**, **All**, or **Custom** dates. Show all printers, or choose some.

- **Totals**: prints, success rate, print time and filament.
- **A chart** per day, week or month, of prints, print time (h) or filament (g). **Table** shows the same figures as numbers.
- **Filament** by material and by printer.
- **Results**: how many prints completed, were cancelled or failed.
- **Why prints stopped**: the causes of cancelled and failed prints, grouped.
- **Slicer estimate vs actual**: how far your prints ran over or under the slicer's estimate, overall and per file. A file printed several times shows the average.

## Prints

The **Prints** tab lists every print, newest first. **Search prints** finds them by file name, reference number, project or note.

Open a print to see:

- the **picture** taken when it ended (tap it to see it larger);
- its result and, for a stopped print, the **cause**;
- the printer, when it started and ended, print time, the slicer's **estimate**, filament in metres and grams, and layers;
- who started it (and, when sent through an API key, **via** that key's name), and from a queue job its **project** and **queue note**;
- the material and the **spools used**, with the grams taken from each;
- whether someone checked it: **Came out fine** or **Didn't come out right**.

### Reference numbers

Give a print a **reference number**, such as an order or customer number, on its page. A print from a queue job takes the job's reference number by itself (see [Printing and the queue](printing.md#notes-projects-and-reference-numbers)). The [API](api.md#reference-numbers) can read and set it too, for example from a CRM.

Changing a finished print's reference, project, note or verdict needs the permission **Change a finished print's reference, project, note and OK/failed** (see [Users and roles](users.md#roles)).

## Export

**Export CSV** downloads the history of the chosen period as a spreadsheet. It's separated by semicolons and saved as UTF-8 with a byte-order mark, so Excel opens it with the right characters.

## Your own prints

Your **Me** page shows the prints you started from Spooler, with records such as your longest print and the most filament in one print (see [Users and roles](users.md#the-me-page)).

## What is kept

Spooler keeps the newest 1000 prints. When a print falls off the end, its picture goes with it. A picture is about 50–150 KB.

Turn off **Print pictures** under **Settings → Features** if you'd rather not keep pictures at all (see [Camera](camera.md#print-pictures)).

The history is part of every [backup](backup.md).
