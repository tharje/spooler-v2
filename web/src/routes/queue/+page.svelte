<script lang="ts">
	// The print queue, as the previous interface: jobs wait until a matching printer
	// is free, and nothing starts by itself. Add a file, see when each printer is
	// done with its share, filter, and act on each job.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronDown, Upload } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { queueUi } from '#lib/spooler/queue-ui.svelte.js';
	import JobCard from '#lib/spooler/JobCard.svelte';
	import ProjectChip from '#lib/spooler/ProjectChip.svelte';
	import PrintOptions from '#lib/spooler/PrintOptions.svelte';
	import RequestCard from '#lib/spooler/RequestCard.svelte';
	import * as ToggleGroup from '#lib/components/ui/toggle-group/index.js';
	import Board from './Board.svelte';
	import { inboxRequests, inboxWhat, linkableJobs } from '#lib/spooler/requests.js';
	import {
		PRIORITIES, timeFromInput, projectsByState, finishAt, jobMaterials, listSections, printerName, queueFiltered, queueLength, queueProjects, queueSchedule, timeBoundsText
	} from '#lib/spooler/queue.js';
	import type { PrintRequest, QueueJob } from '#lib/spooler/types.js';

	// Print requests waiting for a decision or their g-code, for whoever handles
	// them. New ones show up while the page is open, as in the previous interface.
	let requests = $state<PrintRequest[]>([]);
	let manage = $state(false);
	async function loadRequests() {
		if (!live.enabled('print_requests') || !['print.request', 'requests.manage'].some((p) => live.perms.includes(p))) return;
		const r = await fetch('/api/requests').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json();
		requests = d.requests ?? [];
		manage = !!d.manage;
	}
	const reloadRequests = () => (loadRequests(), live.loadQueue());

	onMount(() => {
		live.loadQueue();
		loadRequests();
		const t = setInterval(loadRequests, 20_000);
		return () => clearInterval(t);
	});
	// The permissions and features may arrive after the page opens.
	$effect(() => {
		if (live.perms.length && live.enabled('print_requests')) loadRequests();
	});

	// List or board, remembered on this device (the same key as before the new interface).
	let view = $state<'list' | 'board'>(typeof localStorage !== 'undefined' && localStorage.getItem('spooler.queueView') === 'board' ? 'board' : 'list');
	$effect(() => {
		try {
			localStorage.setItem('spooler.queueView', view);
		} catch {
			/* private mode */
		}
	});

	// ── Filters, kept while the page is open ──
	const ui = queueUi;
	const projects = $derived(queueProjects(live.queue));
	// Projects still in play get a chip; those that are all done wait under "Finished projects".
	const byState = $derived(projectsByState(live.queue));
	const materials = $derived([...new Set(live.queue.flatMap(jobMaterials))].sort());
	const printerList = $derived(Object.values(live.printers));
	$effect(() => {
		if (ui.project && !projects.includes(ui.project)) ui.project = null;
		if (ui.printerId && !live.printers[ui.printerId]) ui.printerId = '';
	});
	const shown = $derived(queueFiltered(live.queue, live.printers, ui.project, ui.material, ui.printerId));
	const filtered = $derived(!!(ui.project || ui.material || ui.printerId));
	const plan = $derived(queueSchedule(live.queue, live.printers, live.now * 1000));
	const times = $derived(Object.entries(plan.printers).filter(([, s]) => s.count));
	const s = $derived(listSections(shown));
	// A request has no file, project or printer yet, so a filter hides them.
	const reqs = $derived(filtered ? [] : inboxRequests(requests, manage));
	const linkable = $derived(linkableJobs(requests, live.queue));
	const resetFilters = () => ((ui.project = null), (ui.material = ''), (ui.printerId = ''));
	const toggleProject = (name: string) => (ui.project = ui.project === name ? null : name);

	// ── Add to queue ──

	let q = $state({ printer_type: '', printer_id: '', material: '', colour: '', quantity: '1', priority: '0', due: '', not_before: '', finish_by: '', project: '', reference: '', note: '' });
	const qTimes = $derived(timeBoundsText(timeFromInput(q.not_before), timeFromInput(q.finish_by), live.now));
	let upload = $state<{ pct: number; text: string; failed: boolean } | null>(null);
	let fileInput = $state<HTMLInputElement | null>(null);
	let dragOver = $state(false);
	const TYPES: [string, string][] = [['', 'Any'], ['cc1', 'CC1'], ['cc2', 'CC2'], ['moonraker', 'Klipper/Moonraker'], ['prusa', 'Prusa']];
	const GCODE = /\.(gcode|gco|bgcode)$/i;

	function send(file: File) {
		if (upload && !upload.failed && upload.pct < 100) return;
		if (!GCODE.test(file.name)) return toast.error('Only .gcode files can go in the queue');
		ui.addOpen = true; // show the progress while it uploads
		const params = new URLSearchParams({ name: file.name, ...q, due: String(timeFromInput(q.due) ?? ''), not_before: String(timeFromInput(q.not_before) ?? ''), finish_by: String(timeFromInput(q.finish_by) ?? '') });
		const xhr = new XMLHttpRequest();
		xhr.open('POST', `/api/queue/upload?${params}`);
		xhr.setRequestHeader('Content-Type', 'application/octet-stream');
		upload = { pct: 0, text: '0%', failed: false };
		xhr.upload.onprogress = (e) => {
			if (!e.lengthComputable || !upload) return;
			const pct = Math.round((e.loaded / e.total) * 100);
			upload = { pct, text: pct < 100 ? `${pct}%` : 'Checking file…', failed: false };
		};
		xhr.onload = () => {
			let body: { ok?: boolean; error?: string } = {};
			try {
				body = JSON.parse(xhr.responseText);
			} catch {
				/* not JSON */
			}
			if (xhr.status === 200 && body.ok) {
				upload = { pct: 100, text: 'Added to queue', failed: false };
				q.note = q.reference = q.due = q.not_before = q.finish_by = '';
				toast(`Added to queue: ${file.name}`);
				live.loadQueue();
			} else upload = { pct: 100, text: body.error || `Could not add to the queue (HTTP ${xhr.status})`, failed: true };
		};
		xhr.onerror = () => (upload = { pct: 0, text: 'Network error', failed: true });
		xhr.send(file);
	}

	// A g-code file dropped anywhere on the page goes into the queue with what the
	// form says (folded or not). Only file drags count: dragging a card doesn't.
	const isFileDrag = (e: DragEvent) => [...(e.dataTransfer?.types ?? [])].includes('Files');
	function onDragOver(e: DragEvent) {
		if (!isFileDrag(e)) return;
		e.preventDefault();
		if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
		dragOver = true;
	}
	function onDrop(e: DragEvent) {
		if (!isFileDrag(e)) return;
		e.preventDefault();
		dragOver = false;
		const f = e.dataTransfer?.files[0];
		if (f) send(f);
	}

	// The usual start dialog (filament slot, levelling, time-lapse, plate); nothing starts until Print in it.
	const start = (j: QueueJob) => (live.printJob = j);

	const label = (list: [string, string][], v: string) => list.find(([k]) => k === v)?.[1] ?? '';
	const printerOptions = $derived<[string, string][]>([['', 'Any matching'], ...printerList.map((p): [string, string] => [p.id, p.name])]);
	const prioOptions: [string, string][] = PRIORITIES.map(([v, l]) => [String(v), l]);
</script>

<svelte:head><title>Queue – Spooler</title></svelte:head>
<svelte:window ondragover={onDragOver} ondragleave={(e) => !e.relatedTarget && (dragOver = false)} ondrop={onDrop} />

<header class="mb-4 md:mb-6">
	<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Queue</h1>
	<p class="text-muted-foreground text-sm">Jobs wait here until a matching printer is free. Nothing starts by itself: you confirm the plate is clear.</p>
</header>

{#if !live.enabled('job_queue')}
	<Card.Root size="sm" class="text-muted-foreground mb-3 px-4 py-3 text-sm">
		<p>The print queue is turned off. An admin can turn it on under <a class="text-foreground underline-offset-2 hover:underline" href={resolve('/settings/features')}>Settings → Features</a>.</p>
	</Card.Root>
{:else}
<datalist id="queue-projects">{#each projects as p (p)}<option value={p}></option>{/each}</datalist>

{#if live.perms.includes('print.queue') || !live.user}
	<Collapsible.Root bind:open={ui.addOpen} class="mb-3">
		<Card.Root size="sm" class="gap-0 py-0">
			<Collapsible.Trigger class="flex w-full items-center justify-between px-4 py-3 text-left text-sm font-medium">
				Add to queue <ChevronDown class="text-muted-foreground size-4 transition-transform {ui.addOpen ? 'rotate-180' : ''}" />
			</Collapsible.Trigger>
			<Collapsible.Content class="grid gap-3 px-4 pb-4">
				<div class="text-muted-foreground rounded-lg border-[1.5px] border-dashed p-4 text-center text-sm {dragOver ? 'border-primary bg-primary/5' : 'border-input'}">
					Drop a .gcode file here, or
					<Button size="sm" variant="outline" onclick={() => fileInput?.click()}><Upload />Choose a file</Button>
					<input bind:this={fileInput} type="file" accept=".gcode,.gco,.bgcode" hidden onchange={(e) => { const f = e.currentTarget.files?.[0]; if (f) send(f); e.currentTarget.value = ''; }} />
				</div>
				<div class="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-3">
					<div class="grid gap-1">
						<Label class="text-xs">Printer type</Label>
						<Select.Root type="single" bind:value={q.printer_type}>
							<Select.Trigger class="w-full" aria-label="Printer type">{label(TYPES, q.printer_type)}</Select.Trigger>
							<Select.Content>{#each TYPES as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
						</Select.Root>
					</div>
					<div class="grid gap-1">
						<Label class="text-xs">Specific printer</Label>
						<Select.Root type="single" bind:value={q.printer_id}>
							<Select.Trigger class="w-full" aria-label="Specific printer">{label(printerOptions, q.printer_id)}</Select.Trigger>
							<Select.Content>{#each printerOptions as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
						</Select.Root>
					</div>
					<div class="grid gap-1"><Label for="q-material" class="text-xs">Material</Label><Input id="q-material" maxlength={40} placeholder="e.g. PLA" bind:value={q.material} /></div>
					<div class="grid gap-1"><Label for="q-colour" class="text-xs">Colour</Label><Input id="q-colour" maxlength={40} placeholder="e.g. Black" bind:value={q.colour} /></div>
					<div class="grid gap-1"><Label for="q-quantity" class="text-xs">Quantity</Label><Input id="q-quantity" type="number" min={1} bind:value={q.quantity} /></div>
					<div class="grid gap-1">
						<Label class="text-xs">Priority</Label>
						<Select.Root type="single" bind:value={q.priority}>
							<Select.Trigger class="w-full" aria-label="Priority">{label(prioOptions, q.priority)}</Select.Trigger>
							<Select.Content>{#each prioOptions as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
						</Select.Root>
					</div>
					<div class="grid gap-1"><Label for="q-due" class="text-xs">Due</Label><Input id="q-due" type="datetime-local" title="With a due date the priority is set from it" bind:value={q.due} /></div>
					<div class="grid gap-1"><Label for="q-not-before" class="text-xs">Not before</Label><Input id="q-not-before" type="datetime-local" title="The queue won't hand this job to a printer before this time" bind:value={q.not_before} /></div>
					<div class="grid gap-1"><Label for="q-finish-by" class="text-xs">Finish by</Label><Input id="q-finish-by" type="datetime-local" title="The queue waits until the latest start for this finish time" bind:value={q.finish_by} /></div>
					<div class="grid gap-1"><Label for="q-project" class="text-xs">Project</Label><Input id="q-project" maxlength={40} list="queue-projects" placeholder="e.g. Calibration" bind:value={q.project} /></div>
					<div class="grid gap-1"><Label for="q-reference" class="text-xs">Reference no.</Label><Input id="q-reference" maxlength={40} placeholder="Optional" bind:value={q.reference} /></div>
					<div class="col-span-full grid gap-1"><Label for="q-note" class="text-xs">Note</Label><Textarea id="q-note" maxlength={500} rows={2} placeholder="Optional, e.g. start after the flow test" bind:value={q.note} /></div>
				</div>
				{#if qTimes}<p class="text-muted-foreground text-xs">Queue time: {qTimes}</p>{/if}
				{#if upload}
					<div class="flex items-center gap-3 text-xs">
						<Progress value={upload.pct} max={100} class="h-1.5 flex-1" aria-label="Upload" />
						<span class={upload.failed ? 'text-danger' : 'text-muted-foreground'}>{upload.text}</span>
					</div>
				{/if}
			</Collapsible.Content>
		</Card.Root>
	</Collapsible.Root>
{/if}

{#if times.length}
	<Card.Root size="sm" class="mb-3 gap-0.5 px-4 py-2.5">
		{#each times as [id, t] (id)}
			<div class="grid grid-cols-[1fr_auto_auto] gap-3 text-sm">
				<span class="font-semibold">{printerName(id, live.printers)}</span>
				<span>{t.count} job{t.count === 1 ? '' : 's'} · {queueLength(t.secs)}{t.unsure ? ' +?' : ''}</span>
				<span class="text-muted-foreground">{finishAt(t.end, live.now * 1000)}{t.unsure ? ' or later' : ''}</span>
			</div>
		{/each}
	</Card.Root>
{/if}

<div class="my-3 flex flex-wrap items-center gap-2">
	<Select.Root type="single" bind:value={ui.material}>
		<Select.Trigger size="sm" aria-label="Filament">Filament: {ui.material || 'All'}</Select.Trigger>
		<Select.Content><Select.Item value="">All</Select.Item>{#each materials as m (m)}<Select.Item value={m}>{m}</Select.Item>{/each}</Select.Content>
	</Select.Root>
	<Select.Root type="single" bind:value={ui.printerId}>
		<Select.Trigger size="sm" aria-label="Printer">Printer: {ui.printerId ? printerName(ui.printerId, live.printers) : 'All'}</Select.Trigger>
		<Select.Content><Select.Item value="">All</Select.Item>{#each printerList as p (p.id)}<Select.Item value={p.id}>{p.name}</Select.Item>{/each}</Select.Content>
	</Select.Root>
	{#if filtered}<Button size="sm" variant="ghost" onclick={resetFilters}>Reset filters</Button>{/if}
	<ToggleGroup.Root type="single" variant="outline" size="sm" class="ml-auto" value={view} onValueChange={(v) => v && (view = v as 'list' | 'board')} aria-label="Queue view">
		<ToggleGroup.Item value="list">List</ToggleGroup.Item>
		<ToggleGroup.Item value="board">Board</ToggleGroup.Item>
	</ToggleGroup.Root>
</div>
{#if projects.length}
	<div class="mb-2 flex flex-wrap items-center gap-1.5">
		<button type="button" class="rounded-full border px-2 py-px text-xs font-medium {ui.project ? 'text-muted-foreground' : 'bg-muted-foreground text-background'}" aria-pressed={!ui.project} onclick={() => (ui.project = null)}>All</button>
		{#each byState.active as name (name)}<ProjectChip {name} on={ui.project === name} onclick={() => toggleProject(name)} />{/each}
		{#if ui.project && byState.done.includes(ui.project)}<ProjectChip name={ui.project} on onclick={() => toggleProject(ui.project!)} />{/if}
		{#if byState.done.length}
			<DropdownMenu.Root>
				<DropdownMenu.Trigger class="text-muted-foreground hover:text-foreground flex items-center gap-0.5 rounded-full border border-dashed px-2 py-px text-xs font-medium">
					Finished projects ({byState.done.length})<ChevronDown class="size-3" />
				</DropdownMenu.Trigger>
				<DropdownMenu.Content align="start" class="max-h-72 min-w-60 overflow-y-auto">
					<DropdownMenu.Label class="text-muted-foreground text-xs font-normal">Every job is done or cancelled</DropdownMenu.Label>
					{#each byState.done as name (name)}
						<DropdownMenu.Item onclick={() => (ui.project = name)}>
							<span class="truncate">{name}</span><span class="text-muted-foreground ml-auto shrink-0 pl-3 text-xs">{live.queue.filter((j) => j.project === name).length} jobs</span>
						</DropdownMenu.Item>
					{/each}
				</DropdownMenu.Content>
			</DropdownMenu.Root>
		{/if}
	</div>
{/if}

{#snippet section(title: string, hint: string, list: QueueJob[], ordered = false)}
	<div class="mt-5 mb-2 flex items-baseline gap-2 px-0.5">
		<h2 class="text-sm font-semibold">{title}</h2>
		{#if hint}<span class="text-muted-foreground text-xs">{hint}</span>{/if}
	</div>
	<div class="grid gap-2">
		{#each list as j, i (j.id)}
			<JobCard job={j} {plan} place={ordered ? i : undefined} count={ordered ? list.length : undefined} onstart={start} onproject={toggleProject} />
		{/each}
	</div>
{/snippet}

{#if view === 'board'}
	<Board jobs={shown} {plan} {reqs} {linkable} onstart={start} onproject={toggleProject} onrequests={reloadRequests} />
{:else}
{#if s.inbox.length || reqs.length}
	<div class="mt-5 mb-2 flex items-baseline gap-2 px-0.5">
		<h2 class="text-sm font-semibold">Inbox</h2>
		<span class="text-muted-foreground text-xs">{inboxWhat(s.inbox.length, reqs.length)}</span>
	</div>
	<div class="grid gap-2">
		{#each reqs as r (r.id)}<RequestCard {r} jobs={linkable} onchange={reloadRequests} />{/each}
		{#each s.inbox as j (j.id)}<JobCard job={j} {plan} onstart={start} onproject={toggleProject} />{/each}
	</div>
{/if}
{#if s.printing.length}{@render section('Printing', '', s.printing)}{/if}
{#if s.active.length}
	{@render section('In queue', '', s.active, true)}
{:else}
	<div class="mt-5 mb-2 px-0.5"><h2 class="text-sm font-semibold">In queue</h2></div>
	<Card.Root size="sm" class="text-muted-foreground py-5 text-center text-sm">Nothing queued.</Card.Root>
{/if}
{#if s.finished.length}{@render section('Finished', '', s.finished)}{/if}
{/if}

{/if}

<PrintOptions />
