<script lang="ts">
	// The queue as a board, like _boardHtml() in public/app-queue.js: Inbox →
	// Waiting (the job ready on a printer first, then the queue in order) →
	// Printing (a lane per printer) → Check it (printed, no verdict yet) →
	// Finished. A waiting card can be dragged to another place, or onto a
	// printer to start it there; a card dragged from Check it to Finished is
	// marked OK. Every move also has a button on the card.
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from '$lib/spooler/live.svelte';
	import JobCard from '$lib/spooler/JobCard.svelte';
	import RequestCard from '$lib/spooler/RequestCard.svelte';
	import { boardDrag, type Drop } from '$lib/spooler/drag';
	import { patchJob, queueCall } from '$lib/spooler/queue-api';
	import { FINISHED, boardColumns, canWriteNote, printerName, type Schedule } from '$lib/spooler/queue';
	import type { PrintRequest, QueueJob } from '$lib/spooler/types';

	let {
		jobs,
		plan,
		reqs,
		linkable,
		onstart,
		onproject,
		onrequests
	}: {
		jobs: QueueJob[];
		plan: Schedule;
		reqs: PrintRequest[];
		linkable: QueueJob[];
		onstart: (j: QueueJob) => void;
		onproject: (name: string) => void;
		onrequests: () => void;
	} = $props();

	const cols = $derived(boardColumns(jobs));
	const canMove = $derived(live.perms.includes('queue.manage'));
	const canStart = $derived(live.perms.includes('print.start'));
	const writable = (j: QueueJob) => canWriteNote(j, live.user, live.perms);
	const off = (id: string) => live.printers[id]?.connected === false || live.printers[id]?.state === 'offline';
	const printingOn = (id: string) => jobs.filter((j) => j.status === 'printing' && j.assigned_printer_id === id);
	const inboxCount = $derived(cols.inbox.length + reqs.length);
	const hint = $derived(
		cols.inbox.length && !reqs.length ? 'Sent from a slicer: set what it needs, then drag it to Waiting or press To queue'
			: reqs.length && !cols.inbox.length ? 'Requests: approve or decline, then add the g-code'
				: 'Requests to decide on, and files from a slicer to sort'
	);

	// Like _boardDrop(): what a drop means depends on where the card came from.
	async function drop({ job: id, zone, before, printer }: Drop) {
		const job = live.queue.find((j) => j.id === id);
		if (!job) return;
		const waiting = job.status === 'queued' || job.status === 'assigned';
		if (zone === 'waiting' && job.inbox) return patchJob(id, { inbox: false });
		if (zone === 'waiting' && waiting) {
			// The place in the whole queue as the server counts it: ready jobs first, then the waiting ones.
			const order = [...live.queue.filter((j) => j.status === 'assigned'), ...live.queue.filter((j) => j.status === 'queued' && !j.inbox)].filter((j) => j.id !== id);
			const at = before ? order.findIndex((j) => j.id === before) : order.length;
			return patchJob(id, { move_to: Math.max(0, at) });
		}
		if (zone === 'printer' && printer && waiting) {
			if (off(printer)) return toast.error(`${printerName(printer, live.printers)} is offline`);
			try {
				if (job.inbox) await queueCall('PATCH', `/api/queue/${encodeURIComponent(id)}`, { inbox: false }); // sorted by being dropped there
				let ready = job;
				if (!(job.status === 'assigned' && job.assigned_printer_id === printer)) {
					// Tie it to that printer and put it first, so the printer takes it if it is free.
					await queueCall('PATCH', `/api/queue/${encodeURIComponent(id)}`, { printer_id: printer });
					ready = (await queueCall<{ job?: QueueJob }>('PATCH', `/api/queue/${encodeURIComponent(id)}`, { move_to: 0 })).job ?? job;
				}
				await live.loadQueue();
				if (ready.status === 'assigned' && ready.assigned_printer_id === printer) onstart(ready); // nothing starts until Print in it
				else toast(`${printerName(printer, live.printers)} is busy: ${job.filename} prints there next`);
			} catch (e) {
				toast.error((e as Error).message);
				live.loadQueue();
			}
			return;
		}
		if (zone === 'finished' && FINISHED.includes(job.status) && !job.result && job.status !== 'cancelled') return patchJob(id, { result: 'ok' });
	}
</script>

{#snippet column(key: string, title: string, count: number, note: string, body: import('svelte').Snippet)}
	<section class="bg-muted/40 flex min-h-72 flex-col gap-2 rounded-xl border p-2.5" data-drop={key}>
		<header class="flex items-center justify-between px-1 text-sm font-semibold">{title}<Badge variant="secondary">{count}</Badge></header>
		{#if note}<p class="text-muted-foreground px-1 text-xs">{note}</p>{/if}
		{@render body()}
	</section>
{/snippet}

{#snippet empty(text: string)}<p class="text-muted-foreground py-4 text-center text-sm">{text}</p>{/snippet}

<div class="grid auto-cols-[minmax(17rem,1fr)] grid-flow-col gap-3 overflow-x-auto pb-2" use:boardDrag={drop}>
	{#if inboxCount}
		{#snippet inboxBody()}
			{#each reqs as r (r.id)}<RequestCard {r} jobs={linkable} onchange={onrequests} />{/each}
			{#each cols.inbox as j (j.id)}<div data-drag={writable(j) ? '' : undefined} data-job={j.id}><JobCard job={j} {plan} compact {onstart} {onproject} /></div>{/each}
		{/snippet}
		{@render column('inbox', 'Inbox', inboxCount, hint, inboxBody)}
	{/if}

	{#snippet waitingBody()}
		{#each cols.waiting as j, i (j.id)}
			<div data-drag={canMove || (j.status === 'assigned' && canStart) ? '' : undefined} data-job={j.id}>
				<JobCard job={j} {plan} compact place={i} count={cols.waiting.length} {onstart} {onproject} />
			</div>
		{:else}{@render empty('Nothing waiting.')}{/each}
	{/snippet}
	{@render column('waiting', 'Waiting', cols.waiting.length, '', waitingBody)}

	{#snippet printersBody()}
		{#each Object.values(live.printers) as p (p.id)}
			{@const here = printingOn(p.id)}
			<div class="grid gap-1.5 rounded-lg border border-dashed p-2 {off(p.id) ? 'opacity-55' : ''}" data-drop="printer" data-printer={p.id}>
				<div class="flex justify-between text-xs font-semibold">{p.name}<span class="text-muted-foreground font-normal">{off(p.id) ? 'offline' : p.state}</span></div>
				{#each here as j (j.id)}<JobCard job={j} {plan} compact {onstart} {onproject} />{:else}{@render empty(canStart && !off(p.id) ? 'Drop a job here to start it' : 'Nothing printing')}{/each}
			</div>
		{/each}
	{/snippet}
	{@render column('printers', 'Printing', jobs.filter((j) => j.status === 'printing').length, '', printersBody)}

	{#snippet checkBody()}
		{#each cols.check as j (j.id)}<div data-drag={writable(j) ? '' : undefined} data-job={j.id}><JobCard job={j} {plan} compact {onstart} {onproject} /></div>{:else}{@render empty('Nothing to check.')}{/each}
	{/snippet}
	{@render column('check', 'Check it', cols.check.length, cols.check.length ? 'Take it off the plate and say how it came out' : '', checkBody)}

	{#snippet finishedBody()}
		{#each cols.finished.slice(0, 20) as j (j.id)}<JobCard job={j} {plan} compact {onstart} {onproject} />{:else}{@render empty('—')}{/each}
	{/snippet}
	{@render column('finished', 'Finished', cols.finished.length, '', finishedBody)}
</div>
