<script lang="ts">
	// One queue job, in the list and on the board: what the file is, what it
	// needs, where it is, and what can be done with it. Like _jobHtml() in
	// the previous interface; the actions only show to those the server lets do them.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { ChevronUp, ChevronDown, Check, X, TriangleAlert } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { patchJob, removeJob, printAgain } from './queue-api';
	import { ask } from './confirm.svelte';
	import type { QueueJob } from './types';
	import {
		FINISHED, PRIORITIES, STATUS_LABEL, addedText, canEditLabels, dueText, finishAt, timeFromInput, timeToInput,
		infoText, isWaiting, jobTimeText, labelsFollowPrint, linkedPrinterVisible, priorityLabel, priorityLevel, printerName, requirementsText, usedTools, type Schedule,
		readyPrinterFor
	} from './queue';
	import ProjectChip from './ProjectChip.svelte';
	import { viewer } from './viewer.svelte';

	let {
		job: j,
		plan,
		place,
		count,
		compact = false,
		onstart,
		onproject
	}: {
		job: QueueJob;
		plan: Schedule;
		place?: number;
		count?: number;
		compact?: boolean;
		onstart?: (j: QueueJob) => void;
		onproject?: (name: string) => void;
	} = $props();

	const perms = $derived(live.perms);
	const manage = $derived(perms.includes('queue.manage'));
	const onPrint = $derived(labelsFollowPrint(j));
	// Once the print owns the labels, its side decides (`history.edit` and a
	// visible printer — a linked job with no printer counts as unknown, #295),
	// not the queue's owner/queue.manage rule; see queue.ts.
	const writable = $derived(canEditLabels(j, live.user, perms, linkedPrinterVisible(j, live.printers)));
	const waiting = $derived(isWaiting(j));
	const finished = $derived(FINISHED.includes(j.status));
	const prio = $derived(priorityLabel(j));
	const lvl = $derived(priorityLevel(j.priority));
	const info = $derived(infoText(j));
	const tools = $derived(usedTools(j));
	const due = $derived(dueText(j, live.now * 1000));
	const times = $derived(jobTimeText(j, live.printers, live.now));
	const added = $derived(addedText(j));
	const at = $derived(plan.jobs[j.id]);
	const eta = $derived(at?.end ? finishAt(at.end, live.now * 1000) + (j.status === 'queued' && !j.printer_id ? ` on ${printerName(at.printer, live.printers)}` : '') : '');
	const printer = $derived(j.assigned_printer_id ? live.printers[j.assigned_printer_id] : undefined);
	// A waiting job further down can start on a free printer too (the start dialog gets
	// that printer; the job ready there goes back to waiting).
	const readyOn = $derived(readyPrinterFor(j, live.queue));
	const pct = $derived(j.status === 'printing' && printer ? Math.round(printer.progress ?? 0) : null);
	// Which printer may take it: any that fits, or one in particular. Set under Details,
	// where it's harder to change by mistake than a button on the card. A file on a
	// printer's own storage can only print there.
	const canTie = $derived(j.status === 'queued' && j.source !== 'printer_file' && manage);
	const tieOptions = $derived<[string, string][]>([
		['', 'Any matching printer'],
		...Object.values(live.printers)
			.filter((p) => !j.printer_type || p.printer_type === j.printer_type || p.id === j.printer_id)
			.map((p): [string, string] => [p.id, p.name])
	]);
	const endShot = $derived(j.history_id && live.enabled('print_snapshot') ? `/api/snapshot/${encodeURIComponent(j.history_id)}` : null);
	let thumbOk = $state(true);
	let shotOk = $state(true);

	// The status badge in the theme's roles: what the state means, not a colour.
	const TONE: Record<string, string> = {
		assigned: 'bg-primary/15 text-primary',
		printing: 'bg-info/15 text-info',
		done: 'bg-success/15 text-success',
		error: 'bg-danger/15 text-danger',
		stopped: 'bg-warning/15 text-warning'
	};
	const PRIO_TONE: Record<number, string> = { 2: 'bg-danger/15 text-danger', 1: 'bg-warning/15 text-warning', [-1]: 'border-border text-muted-foreground' };
	// A waiting job's priority is also a line down its left edge.
	const EDGE: Record<number, string> = { 2: 'before:bg-danger', 1: 'before:bg-warning', [-1]: 'before:bg-muted-foreground/50' };

	// Details: the note and its labels, edited in place. Kept while the queue reloads.
	let editing = $state(false);
	let note = $state('');
	let project = $state('');
	let reference = $state('');
	let dueIn = $state('');
	let notBeforeIn = $state('');
	let finishByIn = $state('');
	let priority = $state('0');
	let tie = $state('');
	let noteEl = $state<HTMLTextAreaElement | null>(null);
	$effect(() => {
		if (editing) noteEl?.focus(); // straight into the note, as before
	});
	function openEdit() {
		note = j.note ?? '';
		project = j.project ?? '';
		reference = j.reference ?? '';
		dueIn = timeToInput(j.due);
		notBeforeIn = timeToInput(j.not_before);
		finishByIn = timeToInput(j.finish_by);
		priority = String(priorityLevel(j.priority));
		tie = j.printer_id ?? '';
		editing = true;
	}
	async function save() {
		// The labels are the owner's to write; the priority is queue.manage's, so it goes on its own.
		if (!dueIn && manage && waiting && Number(priority) !== priorityLevel(j.priority)) {
			if (!(await patchJob(j.id, { priority: Number(priority) }))) return;
		}
		if (canTie && tie !== (j.printer_id ?? '')) {
			if (!(await patchJob(j.id, { printer_id: tie }))) return;
		}
		// The due date and queue times are the job's; once the print owns the
		// labels, its hidden fields are left alone and the server writes only the
		// print's fields.
		const saved = onPrint
			? await patchJob(j.id, { note, project, reference })
			: await patchJob(j.id, { note, project, reference, due: timeFromInput(dueIn),
				...(waiting ? { not_before: timeFromInput(notBeforeIn), finish_by: timeFromInput(finishByIn) } : {}) });
		if (saved) editing = false;
	}

	async function cancel() {
		if (await ask({ title: 'Cancel this job?', description: `${j.filename} leaves the queue.`, action: 'Cancel job', destructive: true })) patchJob(j.id, { status: 'cancelled' });
	}
	async function remove() {
		if (await ask({ title: 'Remove this job?', description: `${j.filename} is removed from the list.`, action: 'Remove', destructive: true })) removeJob(j.id);
	}
	// Setting a verdict is idempotent; Clear verdict moves the print back to Check it.
	const verdict = (v: 'ok' | 'failed') => patchJob(j.id, { result: v });
</script>

<Card.Root
	size="sm"
	class="relative gap-0 py-0 {waiting && lvl ? `before:absolute before:top-2.5 before:bottom-2.5 before:left-0 before:w-[3px] before:rounded-r ${EDGE[lvl]}` : ''}"
	data-job={j.id}
>
	<div class="grid gap-3 p-3 {compact ? 'grid-cols-[2.75rem_1fr]' : 'grid-cols-[3.5rem_1fr_auto]'}">
		<!-- The picture taken when the print ended, else the slicer's preview, else an empty square. -->
		{#if endShot && shotOk}
			<button type="button" class="bg-muted block aspect-square overflow-hidden rounded-lg" title="Picture taken when the print ended" aria-label="Picture taken when the print ended"
				onclick={() => viewer.open([{ src: endShot, alt: `${j.filename}: when the print ended` }], 0, j)}>
				<img src={endShot} alt="" loading="lazy" class="size-full object-cover" onerror={() => (shotOk = false)} />
			</button>
		{:else}
			<div class="bg-muted relative aspect-square overflow-hidden rounded-lg">
				{#if j.thumbnail && thumbOk}
					{@const src = `/api/queue/${encodeURIComponent(j.id)}/thumbnail`}
					<button type="button" class="size-full" title="The slicer's preview" aria-label="Show the slicer's preview" onclick={() => viewer.open([{ src, alt: j.filename ?? 'Preview' }], 0, j)}>
						<img {src} alt="" loading="lazy" class="size-full object-contain" onerror={() => (thumbOk = false)} />
					</button>
				{/if}
				{#if tools.length === 1 && tools[0].color}
					<span class="swatch ring-card absolute right-1 bottom-1 size-3 rounded-full ring-2" style:--swatch={tools[0].color}></span>
				{/if}
			</div>
		{/if}

		<div class="grid min-w-0 content-start gap-0.5">
			{#if j.project}<div><ProjectChip name={j.project} onclick={() => onproject?.(j.project!)} /></div>{/if}
			<div class="flex flex-wrap items-center gap-1.5 font-semibold [overflow-wrap:anywhere]">
				{#if j.inbox}<Badge class="bg-primary/15 text-primary">New</Badge>{/if}
				{#if prio}<Badge variant={lvl < 0 ? 'outline' : 'secondary'} class={PRIO_TONE[lvl]}>{prio}</Badge>{/if}
				<span>{j.filename}</span>
				{#if j.reference}<Badge variant="outline" class="text-muted-foreground" title="Reference number">#{j.reference}</Badge>{/if}
			</div>
			{#if info}<div class="text-muted-foreground text-xs">{info}</div>{/if}
			{#if tools.length > 1}
				<div class="text-muted-foreground flex flex-wrap gap-x-3 text-xs">
					{#each tools as t, i (i)}
						<span class="flex items-center gap-1"><span class="swatch size-2.5 rounded-full" style:--swatch={t.color || null}></span>{[t.name, t.g != null ? `${Number(t.g).toFixed(1)} g` : ''].filter(Boolean).join(' ')}</span>
					{/each}
				</div>
			{/if}
			<div class="text-xs">{j.status === 'printing' ? `On ${printerName(j.assigned_printer_id, live.printers)}` : requirementsText(j, live.printers)}</div>
			{#if j.status === 'assigned'}<div class="text-success text-xs">Ready on {printerName(j.assigned_printer_id, live.printers)}</div>{/if}
			{#if j.status === 'printing'}
				<div class="flex items-center gap-2 text-xs">
					<Progress value={pct ?? 0} max={100} class="h-1.5 flex-1" aria-label="Progress" />
					<span class="tabular-nums">{pct == null ? 'Starting…' : `${pct} %`}</span>
				</div>
			{/if}
			{#if eta}<div class="text-muted-foreground text-xs">{eta}</div>{/if}
			{#if due}<div class="text-xs {due.late ? 'text-danger' : 'text-muted-foreground'}">{due.text}</div>{/if}
			{#if times}<div class="text-xs {times.late ? 'text-danger' : 'text-muted-foreground'}">{times.text}</div>{/if}
			{#if added}<div class="text-muted-foreground text-xs">{added}</div>{/if}
			{#if j.error}<div class="text-danger text-xs">{j.error}</div>{/if}
			{#if j.filament_warning}<div class="text-warning flex items-center gap-1 text-xs"><TriangleAlert class="size-3.5" />{j.filament_warning}</div>{/if}
			{#if j.note && !editing}<div class="bg-muted mt-1 rounded-md px-2 py-1.5 text-sm whitespace-pre-wrap">{j.note}</div>{/if}
		</div>

		<Badge variant="secondary" class="self-start {compact ? 'col-start-2 justify-self-start' : ''} {TONE[j.status] ?? ''}">{STATUS_LABEL[j.status] ?? j.status}</Badge>

		{#if editing}
			<form class="grid gap-2 border-t pt-3 {compact ? 'col-span-2' : 'col-span-2 col-start-2'}" onsubmit={(e) => (e.preventDefault(), save())}>
				<div class="grid grid-cols-2 gap-2">
					<div class="grid gap-1"><Label for="p-{j.id}" class="text-xs">Project</Label><Input id="p-{j.id}" maxlength={40} list="queue-projects" placeholder="Project, e.g. Calibration" bind:value={project} /></div>
					<div class="grid gap-1"><Label for="r-{j.id}" class="text-xs">Reference no.</Label><Input id="r-{j.id}" maxlength={40} placeholder="Reference no." bind:value={reference} /></div>
				</div>
				<div class="grid grid-cols-2 gap-2">
					<div class="grid gap-1"><Label for="d-{j.id}" class="text-xs">Due</Label><Input id="d-{j.id}" type="datetime-local" bind:value={dueIn} /></div>
					{#if waiting && manage}
						<div class="grid gap-1">
							<Label class="text-xs">Priority</Label>
							{#if dueIn}
								<div class="text-muted-foreground py-2 text-xs">Set from the due date</div>
							{:else}
								<Select.Root type="single" bind:value={priority}>
									<Select.Trigger class="w-full" aria-label="Priority">{PRIORITIES.find(([v]) => String(v) === priority)?.[1]}</Select.Trigger>
									<Select.Content>{#each PRIORITIES as [v, label] (v)}<Select.Item value={String(v)}>{label}</Select.Item>{/each}</Select.Content>
								</Select.Root>
							{/if}
						</div>
					{/if}
				</div>
				{#if waiting}
					<div class="grid grid-cols-2 gap-2">
						<div class="grid gap-1"><Label for="nb-{j.id}" class="text-xs">Not before</Label><Input id="nb-{j.id}" type="datetime-local" title="The queue won't hand this job to a printer before this time" bind:value={notBeforeIn} /></div>
						<div class="grid gap-1"><Label for="fb-{j.id}" class="text-xs">Finish by</Label><Input id="fb-{j.id}" type="datetime-local" title="The queue waits until the latest start for this finish time" bind:value={finishByIn} /></div>
					</div>
				{/if}
				{#if canTie}
					<div class="grid gap-1">
						<Label class="text-xs">Printer</Label>
						<Select.Root type="single" bind:value={tie}>
							<Select.Trigger class="w-full" aria-label="Printer">{tieOptions.find(([v]) => v === tie)?.[1] ?? 'Any matching printer'}</Select.Trigger>
							<Select.Content>{#each tieOptions as [v, label] (v)}<Select.Item value={v}>{label}</Select.Item>{/each}</Select.Content>
						</Select.Root>
					</div>
				{/if}
				<div class="grid gap-1"><Label for="n-{j.id}" class="text-xs">Note</Label><Textarea id="n-{j.id}" maxlength={500} rows={3} placeholder="e.g. Support in the tunnel; start after the flow test" bind:value={note} bind:ref={noteEl} /></div>
				{#if onPrint}<p class="text-muted-foreground text-xs">These labels are saved to the print.</p>{/if}
				<div class="flex gap-2"><Button size="sm" type="submit">Save</Button><Button size="sm" variant="secondary" type="button" onclick={() => (editing = false)}>Close</Button></div>
			</form>
		{:else}
			<div class="flex flex-wrap gap-1.5 {compact ? 'col-span-2' : 'col-span-2 col-start-2'}">
				{#if count != null && count > 1 && manage && place != null}
					<Button size="icon-sm" variant="secondary" title="Move up" aria-label="Move up" disabled={place === 0} onclick={() => patchJob(j.id, { move: 'up' })}><ChevronUp /></Button>
					<Button size="icon-sm" variant="secondary" title="Move down" aria-label="Move down" disabled={place === count - 1} onclick={() => patchJob(j.id, { move: 'down' })}><ChevronDown /></Button>
				{/if}
				{#if j.status === 'assigned'}<Button size="sm" onclick={() => onstart?.(j)}>Plate clear – start</Button>{/if}
				{#if readyOn}<Button size="sm" variant="secondary" title="Start this one instead; the job ready on {printerName(readyOn, live.printers)} waits again" onclick={() => onstart?.({ ...j, assigned_printer_id: readyOn })}>Plate clear – start on {printerName(readyOn, live.printers)}</Button>{/if}
				{#if writable}<Button size="sm" variant="secondary" onclick={openEdit}>Details</Button>{/if}
				{#if j.inbox && writable}<Button size="sm" onclick={() => patchJob(j.id, { inbox: false })}>To queue</Button>{/if}
				{#if waiting}<Button size="sm" variant="outline" title="Take this job out of the queue" onclick={cancel}>Cancel job</Button>{/if}
				{#if finished && writable}
					<Button size="sm" variant="outline" class={j.result === 'ok' ? 'border-success/40 bg-success/15 text-success' : ''} aria-pressed={j.result === 'ok'} title="The print came out fine" onclick={() => verdict('ok')}><Check />OK</Button>
					<Button size="sm" variant="outline" class={j.result === 'failed' ? 'border-danger/40 bg-danger/15 text-danger' : ''} aria-pressed={j.result === 'failed'} title="The print didn't come out right" onclick={() => verdict('failed')}><X />Failed</Button>
					{#if j.result}<Button size="sm" variant="ghost" title="Move this print back to Check it" onclick={() => patchJob(j.id, { result: null })}>Clear verdict</Button>{/if}
				{/if}
				{#if finished && perms.includes('print.queue')}<Button size="sm" variant="secondary" onclick={() => printAgain(j.id)}>Print again</Button>{/if}
				{#if finished}<Button size="sm" variant="ghost" onclick={remove}>Remove</Button>{/if}
			</div>
		{/if}
	</div>
</Card.Root>
