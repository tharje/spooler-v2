<script lang="ts">
	// The picture viewer (viewer.svelte.ts): a dialog over the page, like the
	// start dialog. Arrow keys or the buttons step through several pictures.
	// A queue job's picture also says what the print is, and can start it: on
	// the printer it is ready on, or on any free printer that fits, even when
	// the job isn't first in the queue. Moving it in the queue stays on the card.
	import * as Dialog from '$lib/components/ui/dialog/index.js';
	import { Button } from '$lib/components/ui/button/index.js';
	import { ChevronLeft, ChevronRight, ExternalLink } from '@lucide/svelte';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { Play } from '@lucide/svelte';
	import { viewer } from './viewer.svelte';
	import { live } from './live.svelte';
	import { startOn } from './queue-api';
	import { stateOf } from './view';
	import { STATUS_LABEL, dueText, finishAt, infoText, isWaiting, jobForPrinter, printerName, queueSchedule, requirementsText, usedTools } from './queue';

	const pic = $derived(viewer.pictures[viewer.index]);
	// The job as the queue has it now, not as it was when the picture opened.
	const job = $derived(viewer.job ? (live.queue.find((j) => j.id === viewer.job!.id) ?? viewer.job) : null);
	const tools = $derived(job ? usedTools(job) : []);
	const due = $derived(job ? dueText(job, live.now * 1000) : null);
	const eta = $derived.by(() => {
		if (!job) return '';
		const at = queueSchedule(live.queue, live.printers, live.now * 1000).jobs[job.id];
		return at?.end ? finishAt(at.end, live.now * 1000) + (job.status === 'queued' && !job.printer_id ? ` on ${printerName(at.printer, live.printers)}` : '') : '';
	});
	const canStart = $derived(live.perms.includes('print.start') || !live.user);
	const canMove = $derived(live.perms.includes('queue.manage') || !live.user);
	// Every printer the job fits on (the right type, or the one it is tied to).
	// Only a free one can start it; a busy or offline one shows why not.
	const fits = $derived(
		job && job.status === 'queued' && canStart && canMove
			? Object.values(live.printers)
					.filter((p) => jobForPrinter(job, p.id, live.printers))
					.map((p) => ({ p, why: p.connected === false || p.state === 'offline' ? 'offline' : p.state === 'idle' ? '' : stateOf(p).label.toLowerCase() }))
			: []
	);
	async function startHere(printerId: string) {
		if (!job) return;
		const ready = job.status === 'assigned' && job.assigned_printer_id === printerId ? job : await startOn(job, printerId);
		if (!ready) return;
		viewer.close();
		live.printJob = ready; // the usual start dialog; nothing starts until Print in it
	}
	const many = $derived(viewer.pictures.length > 1);
	function key(e: KeyboardEvent) {
		if (!pic || !many) return;
		if (e.key === 'ArrowLeft') viewer.step(-1);
		if (e.key === 'ArrowRight') viewer.step(1);
	}
</script>

<svelte:window onkeydown={key} />

<Dialog.Root open={!!pic} onOpenChange={(o) => !o && viewer.close()}>
	<Dialog.Content class="sm:max-w-3xl">
		{#if pic}
			<Dialog.Header>
				<Dialog.Title class="break-all">{pic.alt}</Dialog.Title>
				{#if many}<Dialog.Description>{viewer.index + 1} of {viewer.pictures.length}</Dialog.Description>{/if}
			</Dialog.Header>
			<img src={pic.src} alt={pic.alt} class="bg-muted mx-auto w-full rounded-lg object-contain {job ? 'max-h-[55vh]' : 'max-h-[70vh]'}" />
			{#if job}
				<div class="grid gap-1 text-sm">
					<div class="flex flex-wrap items-center gap-2"><Badge variant="secondary">{STATUS_LABEL[job.status] ?? job.status}</Badge>{#if job.project}<span class="text-muted-foreground">{job.project}</span>{/if}{#if job.reference}<span class="text-muted-foreground">#{job.reference}</span>{/if}</div>
					{#if infoText(job)}<div class="text-muted-foreground">{infoText(job)}</div>{/if}
					{#if tools.length > 1}
						<div class="text-muted-foreground flex flex-wrap gap-x-3 text-xs">
							{#each tools as t, i (i)}<span class="flex items-center gap-1"><span class="swatch size-2.5" style:--swatch={t.color || null}></span>T{(t.t ?? i) + 1} {[t.name, t.g != null ? `${Number(t.g).toFixed(1)} g` : ''].filter(Boolean).join(' ')}</span>{/each}
						</div>
					{/if}
					<div>{job.status === 'printing' ? `On ${printerName(job.assigned_printer_id, live.printers)}` : requirementsText(job, live.printers)}</div>
					{#if eta}<div class="text-muted-foreground text-xs">{eta}</div>{/if}
					{#if due}<div class="text-xs {due.late ? 'text-danger' : 'text-muted-foreground'}">{due.text}</div>{/if}
					{#if job.note}<div class="bg-muted rounded-md px-2 py-1.5 whitespace-pre-wrap">{job.note}</div>{/if}
				</div>
				{#if isWaiting(job) && canStart}
					<div class="flex flex-wrap items-center gap-1.5">
						{#if job.status === 'assigned' && job.assigned_printer_id}
							<Button size="sm" onclick={() => startHere(job.assigned_printer_id!)}><Play />Plate clear – start on {printerName(job.assigned_printer_id, live.printers)}</Button>
						{:else}
							{#each fits as { p, why } (p.id)}
								<Button size="sm" variant={why ? 'secondary' : 'default'} disabled={!!why} title={why ? `${p.name} is ${why}` : `Start on ${p.name}`} onclick={() => startHere(p.id)}>
									<Play />Start on {p.name}{#if why}<span class="text-muted-foreground font-normal">· {why}</span>{/if}
								</Button>
							{/each}
							{#if !fits.length}<span class="text-muted-foreground text-xs">No printer fits this job.</span>{/if}
						{/if}
					</div>
				{/if}
			{/if}
			<Dialog.Footer class="flex-row items-center justify-between sm:justify-between">
				<div class="flex gap-1.5">
					{#if many}
						<Button variant="secondary" size="icon" aria-label="Previous picture" onclick={() => viewer.step(-1)}><ChevronLeft /></Button>
						<Button variant="secondary" size="icon" aria-label="Next picture" onclick={() => viewer.step(1)}><ChevronRight /></Button>
					{/if}
				</div>
				<Button variant="ghost" size="sm" href={pic.src} target="_blank" rel="noopener"><ExternalLink />Open full size</Button>
			</Dialog.Footer>
		{/if}
	</Dialog.Content>
</Dialog.Root>
