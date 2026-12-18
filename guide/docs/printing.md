---
sidebar_position: 3
---

# Printing and the queue

Start a print now or later, line up jobs in the print queue, and let family and friends ask for prints.

## Starting a print

Open a printer's files from its card, pick a file and press start. Or press **Plate clear – start** on a job in the [print queue](#the-print-queue). Either way, the start dialog opens with the file's preview, its print time and filament, and these choices:

- **Canvas slots** (CC2 with a Canvas): which slot feeds each colour of the file. **Auto** picks the slot whose filament matches best, by material first and then by colour. You can choose another one yourself.
- **Heated bed leveling**: level the bed before printing.
- **Time-lapse**: let the printer record a time-lapse.
- **Build plate**: **Textured (Side A)** or **Smooth (Side B)** (CC2).
- **When**: **Now**, **Start at** a time, or **Finish by** a time (see [Planned starts](#planned-starts)).

**Send print task** starts the print.

### Warnings before you start

The dialog warns when something looks wrong, before anything starts:

- two colours of the file would come from the same slot;
- a slot holds another **material** than the file asks for;
- a slot holds a clearly different **colour** than the file asks for (for example red asked for, blue loaded);
- with Spoolman on: the linked spool is another material, or has too little left for this print. Spooler uses the slicer's figure plus 5 %.

You can still start: with the wrong material loaded, Spooler asks **Start anyway?** first.

## Planned starts

Under **When**, a print can start later instead of now:

- **Start at** a time you choose.
- **Finish by** a time you choose. Spooler works out when to start from the file's print time, how far this printer usually runs over the slicer's estimate, and its learned warm-up time (see [Time left](printers.md#time-left)).

Clear the plate when you plan the start. Nobody needs to be at the printer when the time comes. The card shows **Starts 14:30 · done ~18:10** with the file name, and a **Cancel** button for whoever may start prints.

A plan starts the print as if you had pressed start at that moment: your permission and the printer's filament are checked again then. A plan is **called off**, with a notification, instead of starting when:

- the printer was used in the meantime (a print started, or a file was sent);
- the printer is offline or reports an error;
- the time was missed by more than 5 minutes. A plan never starts late;
- Spooler restarted before the time. While Spooler is down, it can't know whether someone used the printer.

Each printer has at most one plan, at most a week ahead.

## The print queue *(off)* {#the-print-queue}

The queue holds g-code files waiting for a printer, and starts each one when you say the plate is clear. Switch it on under **Settings → Features → Print queue**, then open **Queue** in the side menu.

### Adding jobs

Add a file in one of these ways:

- pick or drop g-code files on the Queue page;
- send them from your slicer (see [Slicers](slicers.md));
- queue a file that's already on a printer, from the printer's files.

A job is for **one printer**, or for **a printer type** (any free printer of that type). It shows the slicer's preview and what the file says: print time, grams and metres of filament, filament type and colour, layers and layer height. A multicolour print lists each filament with its colour and grams. Set **how many** copies you want.

### Order and priority

The next job is at the top; **▲** and **▼** move a job. A job's priority, **Urgent**, **High**, **Normal** or **Low**, puts it ahead of or behind the others and shows as a badge (Normal shows none). Set it when you add the job, or later under **Details**.

Instead of a priority, give a job a **Due** date. Spooler then sets the priority from the time left once the print time is taken off: under a day is Urgent, under three days High, over two weeks Low, otherwise Normal. It updates as the date comes closer. Once the date has passed, the job shows **Late** in red.

Changing the order is a permission of its own (**Change the order of the print queue**), so you can give it to someone who plans the work.

### Not before and finish by

Two times hold a job back until the right moment:

- **Not before**: the queue won't hand the job to a printer before this time.
- **Finish by**: the queue waits until the latest start that still finishes by this time, counting the print time, the printer's usual overrun and its warm-up. A finish-by time the job can't meet any more is refused when you set it.

With both, the later of the two counts. Clear either one at any time while the job waits.

### Notes, projects and reference numbers

A job can carry:

- a short **note** ("start after the flow test");
- a **project** ("Calibration"). Each project gets its own colour, and tapping a project shows only its jobs;
- a **reference number**, such as an order number.

Write them when you add the job, or later under **Details**, also after it has printed. When the job prints, all three go into the print's history entry (see [Statistics and history](history.md)), and changing them on the job later changes the history too.

### When it will be done

Above the list, each printer with jobs shows how many, their total print time and when they should be done. Each job shows its own **Done ~14:30**, and on which printer when several could take it. Spooler counts from the print running now and the jobs ahead, without time for clearing the plate in between.

### Starting a job

A job waits for a free printer that fits it. It **never starts on its own**: tap **Plate clear – start** when the plate is empty. That opens the [start dialog](#starting-a-print), where you choose slots, levelling, time-lapse and plate. The job then shows **Printing**, with a progress bar that follows the printer card, and afterwards **Done**, **Error** or **Stopped**.

With Spoolman on, a waiting job gets a yellow warning when the spool in its printer is another material or has too little left. With several possible printers, it warns only when none of them has the right filament.

### After the print

A finished job shows the picture taken when the print ended; tap it for the full size. Then:

- **✓ OK** or **✗ Failed** is your verdict on how it came out. It goes into the print's history too. **Clear verdict** moves the print back to Check it.
- **Print again** queues the same file once more, with its project, reference number and note.

### The board

**Board** above the list shows the same jobs as columns on this device:

![The queue board: Inbox, Waiting with projects and priorities, one lane per printing printer, prints to check and finished prints](/img/queue-board.png)

- **Inbox**: files from the slicer and print requests, not queued yet;
- **Waiting**: the job ready on a printer first, then the queue in order;
- **Printing**: one lane per printer;
- **Check it**: printed, no verdict yet;
- **Finished**.

Drag a waiting job to another place, or onto a printer to start it there: the start dialog opens, and nothing starts until you press its button. A busy printer takes the job next instead; **Any printer** on the job undoes that. Drag a print from **Check it** to **Finished** to mark it OK. On a phone, hold a card for a moment before you drag. Every move also has a button.

## Print requests *(off)* {#print-requests}

Family and friends ask for a print, and follow it until it's done. Switch it on under **Settings → Features → Print requests** (it needs logins to be on).

A request has a link to the model (Printables, MakerWorld, Thingiverse …), model files or pictures, the colour and material, how many, and when it's needed by.

### Who can ask

- **With a login.** Give them a user with the **Family** role. They ask under **Requests** in the side menu, and see where each of their requests is.
- **Without a login.** Share the request page at `/ask` (for example `http://<spooler>:8080/ask`). Create an API key with the scope **Ask for prints** under **Settings → API access**. Spooler then shows a link with the key in it to share, or lets you download the page with the key filled in, to put on another web server. Whoever asks gets a link to follow their request.


- **From a web shop.** The same key works with the [API](api.md#print-requests).

![The request page for people without a login: what they'd like, a link to the model, colour, how many and when they need it](/img/ask.png)

### Handling requests

![The Requests page: each request with who asked, its link, colour and how many, and where it is from New to Done](/img/requests.png)

New requests land in the queue's **Inbox**, and you get a notification. Approve or decline each one with a short reply. Then add the g-code, or link a queue job that's already there. From then on the request follows the job by itself, through **In queue**, **Printing** and **Done**, with the planned start and end. The person who asked can choose to be told when it moves along.
