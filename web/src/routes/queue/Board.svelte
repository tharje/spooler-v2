<script lang="ts">
	// The queue as a board, like _boardHtml() in the previous interface: Inbox →
	// Waiting (the job ready on a printer first, then the queue in order) →
	// Printing (a lane per printer) → Check it (printed, no verdict yet) →
	// Finished. A waiting card can be dragged to another place, or onto a
	// printer to start it there; a card dragged from Check it to Finished is
	// marked OK. Every move also has a button on the card.
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from '#lib/spooler/live.svelte.js';
	import JobCard from '#lib/spooler/JobCard.svelte';
	import RequestCard from '#lib/spooler/RequestCard.svelte';
	import { boardDrag, type Drop } from '#lib/spooler/drag.js';
	import { patchJob, startOn } from '#lib/spooler/queue-api.js';
	import { FINISHED, boardColumns, canEditLabels, printerName, type Schedule } from '#lib/spooler/queue.js';
	import type { PrintRequest, QueueJob } from '#lib/spooler/types.js';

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
	const writable = (j: QueueJob) => canEditLabels(j, live.user, live.perms, !j.assigned_printer_id || !!live.printers[j.assigned_printer_id]);
	const off = (id: string) => live.printers[id]?.connected === false || live.printers[id]?.state === 'offline';
	const printingOn = (id: string) => jobs.filter((j) => j.status === 'printing' && j.assigned_printer_id === id);
	const inboxCount = $derived(cols.inbox.length + reqs.length);
	// The Inbox is a strip above the board, newest first: files from a slicer and requests together.
	type InboxItem = { at: number; job?: QueueJob; req?: PrintRequest };
	const time = (s?: string) => new Date(s ?? '').getTime() || 0;
	// The strip shows a short line per item; tapping it opens the whole card.
	let peek = $state<string | null>(null);
	const when = (at: number) => (at ? new Date(at).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');
	const inboxItems = $derived<InboxItem[]>(
		[...cols.inbox.map((job) => ({ at: time(job.added_at), job })), ...reqs.map((req) => ({ at: time(req.created_at), req }))].sort((a, b) => b.at - a.at)
	);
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
			const ready = await startOn(job, printer);
			if (ready) onstart(ready);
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

<div class="grid gap-3" use:boardDrag={drop}>
{#if inboxCount}
	<section class="bg-muted/40 rounded-xl border p-2.5" data-drop="inbox" aria-label="Inbox">
		<header class="mb-2 flex items-baseline gap-2 px-1 text-sm font-semibold">
			Inbox <Badge variant="secondary">{inboxCount}</Badge>
			<span class="text-muted-foreground truncate text-xs font-normal">{hint}</span>
		</header>
		<div class="flex gap-1.5 overflow-x-auto pb-1">
			{#each inboxItems as it (it.job?.id ?? it.req?.id)}
				{@const id = it.job?.id ?? it.req?.id ?? ''}
				<div
					role="button"
					tabindex="0"
					class="bg-card hover:bg-accent flex max-w-72 shrink-0 cursor-pointer items-center gap-1.5 rounded-full border py-1 pr-3 pl-1.5 text-xs"
					data-drag={it.job && writable(it.job) ? '' : undefined}
					data-job={it.job?.id}
					title="Show more"
					onclick={() => (peek = id)}
					onkeydown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), (peek = id))}
				>
					{#if it.job}
						<Badge class="bg-primary/15 text-primary">New</Badge>
						<span class="truncate font-medium">{it.job.filename}</span>
					{:else if it.req}
						<Badge class={it.req.stage === 'new' ? 'bg-warning/15 text-warning' : 'bg-success/15 text-success'}>{it.req.stage === 'new' ? 'Request' : 'Approved'}</Badge>
						<span class="truncate font-medium">{it.req.title}</span>
					{/if}
					<span class="text-muted-foreground shrink-0">{when(it.at)}</span>
				</div>
			{/each}
		</div>
	</section>
{/if}
<div class="grid auto-cols-[minmax(17rem,1fr)] grid-flow-col gap-3 overflow-x-auto pb-2">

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
</div>

{#each inboxItems as it (it.job?.id ?? it.req?.id)}
	{@const id = it.job?.id ?? it.req?.id ?? ''}
	<Dialog.Root open={peek === id} onOpenChange={(o) => !o && (peek = null)}>
		<Dialog.Content class="sm:max-w-lg">
			<Dialog.Header><Dialog.Title>Inbox</Dialog.Title></Dialog.Header>
			{#if it.job}
				<JobCard job={it.job} {plan} onstart={(j) => ((peek = null), onstart(j))} {onproject} />
			{:else if it.req}
				<RequestCard r={it.req} jobs={linkable} onchange={onrequests} />
			{/if}
		</Dialog.Content>
	</Dialog.Root>
{/each}
