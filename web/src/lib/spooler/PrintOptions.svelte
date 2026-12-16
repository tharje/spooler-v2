<script lang="ts">
	// "Send print task": what the file says, the build plate, time-lapse and
	// leveling (CC1/CC2), and on a CC2 with a Canvas which slot feeds each tool.
	// Like openPrintOpts() in the previous interface: for a file on the printer
	// (live.printFile), or for a queue job ready on its printer (live.printJob).
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { toast } from 'svelte-sonner';
	import { Clock, Package, Layers, TriangleAlert } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import { queueCall } from './queue-api';
	import { readySeconds, readyText, swatchInk } from './view';
	import { overrunText, planTimes, plannedText, type When } from './planned';
	import type { PrinterFile } from './types';

	const job = $derived(live.printJob);
	// A queue job reads like a file: its name, and what the slicer wrote (job_queue.print_info).
	const f = $derived<PrinterFile | null>(
		job
			? { path: job.filename ?? '', name: job.filename, print_time: job.print_info?.print_time ?? undefined, layers: job.print_info?.layers ?? undefined,
				filament_g: job.print_info?.filament_g ?? undefined,
				color_map: (job.print_info?.color_map ?? []).map((t, i) => ({ t: t.t ?? i, color: t.color, name: t.name })) }
			: live.printFile
	);
	const printerId = $derived(job ? job.assigned_printer_id : live.filesFor);
	const p = $derived(printerId ? live.printers[printerId] : undefined);
	let sending = $state(false);
	const type = $derived(p?.printer_type);
	const httpPrinter = $derived(type === 'prusa' || type === 'moonraker');
	const name = $derived(f ? f.name || f.path.split('/').pop() || f.path : '');

	let smooth = $state(false);
	let timelapse = $state(false);
	let leveling = $state(false);
	// Heating, levelling and homing before the printer's clock starts, learned per printer (#315).
	const ready = $derived(p ? readyText(p, leveling) : null);
	let thumbOk = $state(true);
	// What the file says: from the file list, then from file_info (CC2) when it arrives.
	const info = $derived(live.fileInfo && p && live.fileInfo.printer_id === p.id && live.fileInfo.filename === name ? live.fileInfo : null);
	const stats = $derived({
		time: info?.print_time || f?.print_time,
		grams: info?.filament_g ?? f?.filament_g,
		mm: f?.filament_mm,
		layers: info?.layers ?? f?.layers
	});
	// Now, or planned for later (#313): start at a clock time, or so it finishes by one.
	let when = $state<When>('now');
	let clockAt = $state('');
	const plan = $derived(
		when === 'now' || !p ? null : planTimes(when, clockAt, Date.now() / 1000, stats.time, readySeconds(p, leveling), p.warmup?.overrun_pct)
	);
	const planError = $derived(plan && 'error' in plan ? plan.error : null);
	const planOverrun = $derived(stats.time ? overrunText(p?.warmup?.overrun_pct) : null);
	const planLine = $derived(
		plan && !('error' in plan) && p ? plannedText({ ...p, planned: { ...plan, filename: '' } }) : null
	);
	// A queue job has the slicer's own preview (the largest picture in the file),
	// which shows the filament colours where they go on the print.
	const thumb = $derived(
		job ? (job.thumbnail ? `/api/queue/${encodeURIComponent(job.id)}/thumbnail` : null)
		: !p || !f || httpPrinter ? null
			: type === 'cc2' ? (info?.thumbnail_b64 ? `data:image/png;base64,${info.thumbnail_b64}` : null)
			: `/api/thumbnail/${encodeURIComponent(p.id)}/${encodeURIComponent(name.endsWith('.png') ? name : name + '.png')}`
	);

	$effect(() => {
		const file = f;
		if (!file) return;
		smooth = timelapse = leveling = false;
		when = 'now';
		clockAt = '';
		thumbOk = true;
		live.fileInfo = null;
		// A CC2 sends the thumbnail (and colours, if the list had none) as file_info.
		if (!live.printJob && live.filesFor && live.printers[live.filesFor]?.printer_type === 'cc2')
			live.send({ action: 'get_file_info', printer_id: live.filesFor, filename: file.name || file.path.split('/').pop() || file.path });
	});

	const hms = (secs?: number) => {
		if (!secs || secs < 0) return '--';
		const s = Math.round(secs);
		const pad = (n: number) => String(n).padStart(2, '0');
		return `${pad(Math.floor(s / 3600))}h${pad(Math.floor((s % 3600) / 60))}m${pad(s % 60)}s`;
	};

	// ── Canvas mapping: tool in the G-code -> Canvas slot ──
	type Tray = { canvas_id: number; tray_id: number; type: string; color: string; label: string };
	const trays = $derived.by<Tray[]>(() => {
		if (type !== 'cc2') return [];
		const out: Tray[] = [];
		for (const c of p?.status?.canvas_info?.canvas_list ?? []) {
			if (c.connected === 0) continue;
			for (const t of c.tray_list ?? []) {
				if (t.status === 0) continue; // empty slot
				out.push({ canvas_id: c.canvas_id ?? 0, tray_id: t.tray_id, type: t.filament_type || '', color: t.filament_color || '', label: [t.brand, t.filament_name].filter(Boolean).join(' ') });
			}
		}
		return out;
	});
	const rgb = (h: string) => {
		const m = /^#?([0-9a-f]{6})$/i.exec(h || '');
		if (!m) return null;
		const n = parseInt(m[1], 16);
		return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
	};
	const dist = (a: string, b: string) => {
		const x = rgb(a), y = rgb(b);
		return x && y ? Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]) : 1e6;
	};
	type Tool = { t: number; color: string; name: string };
	let tools = $state<Tool[]>([]);
	let noColours = $state(false);
	let choice = $state<string[]>([]); // "canvas:tray" or "auto", per tool
	$effect(() => {
		// Rebuilt when the dialog opens, and when file_info brings colours the list didn't have.
		const map = (f?.color_map?.length ? f.color_map : info?.color_map) ?? [];
		let list: Tool[] = map.filter((e) => e && Number.isInteger(e.t)).sort((a, b) => a.t - b.t).map((e) => ({ t: e.t, color: e.color ?? '', name: e.name ?? '' }));
		noColours = !list.length;
		// No colours for this file: still offer one choice, left on Auto, so nothing changes unless you pick a slot.
		if (noColours) list = [{ t: 0, color: '', name: '' }];
		const used = new Set<number>();
		choice = list.map((tool) => {
			if (noColours || !trays.length) return 'auto';
			const ranked = trays
				.map((tr) => ({ tr, d: dist(tool.color, tr.color) + (tool.name && tr.type && tool.name !== tr.type ? 1000 : 0) }))
				.sort((a, b) => a.d - b.d);
			const pick = (ranked.find((r) => !used.has(r.tr.tray_id)) ?? ranked[0]).tr;
			used.add(pick.tray_id);
			return `${pick.canvas_id}:${pick.tray_id}`;
		});
		tools = list;
	});
	// null unless every tool has a slot: the printer prints from slot 1 on a partial map.
	const slotMap = $derived.by(() => {
		if (!tools.length || choice.some((c) => !c || c === 'auto')) return null;
		return tools.map((tool, i) => {
			const [canvas_id, tray_id] = choice[i].split(':').map(Number);
			return { t: tool.t, canvas_id, tray_id };
		});
	});
	const warnings = $derived.by(() => {
		const msgs: string[] = [];
		const seen = new Set<number>();
		(slotMap ?? []).forEach((c, i) => {
			const tr = trays.find((x) => x.canvas_id === c.canvas_id && x.tray_id === c.tray_id);
			if (seen.has(c.tray_id)) msgs.push(`Slot ${c.tray_id + 1} is used for more than one colour.`);
			seen.add(c.tray_id);
			const want = tools[i].name;
			if (tr && want && tr.type && want !== tr.type) msgs.push(`T${c.t + 1} wants ${want}, slot ${c.tray_id + 1} holds ${tr.type}.`);
		});
		return msgs;
	});

	function close() {
		live.printFile = null;
		live.printJob = null;
	}
	// A queue job: the queue's filament check, fresh. A mismatch asks first, it
	// doesn't block (Spoolman may be the one that is wrong).
	async function startJob(opts: Record<string, unknown>) {
		if (!job || !p) return;
		sending = true;
		try {
			await live.loadQueue();
			const warn = live.queue.find((x) => x.id === job.id)?.filament_warning;
			if (warn && !(await ask({ title: 'Start anyway?', description: warn, action: 'Start anyway' }))) return;
			await queueCall('POST', `/api/queue/${encodeURIComponent(p.id)}/confirm`, { print_opts: opts, job_id: job.id });
			toast(`Starting: ${name}`);
			close();
			live.loadQueue();
		} catch (e) {
			toast.error((e as Error).message);
		} finally {
			sending = false;
		}
	}
	// Planned for later: the same choices, kept by the server until the time (planned.py).
	async function planStart(opts: Record<string, unknown>) {
		if (!f || !p || !plan || 'error' in plan) return;
		sending = true;
		try {
			if (job) {
				await live.loadQueue();
				const warn = live.queue.find((x) => x.id === job.id)?.filament_warning;
				if (warn && !(await ask({ title: 'Plan it anyway?', description: warn, action: 'Plan anyway' }))) return;
			}
			await queueCall('POST', `/api/planned/${encodeURIComponent(p.id)}`, {
				filename: job ? (job.filename ?? '') : f.path,
				job_id: job?.id ?? null,
				print_opts: opts,
				start_at: plan.start_at,
				finish_at: plan.finish_at
			});
			toast(`Planned: ${name}`, { description: planLine ?? undefined });
			close();
			live.filesFor = null;
		} catch (e) {
			toast.error((e as Error).message);
		} finally {
			sending = false;
		}
	}
	function start() {
		if (!f || !p) return;
		const opts: Record<string, unknown> = { timelapse, leveling, smooth_plate: smooth };
		if (trays.length && slotMap) opts.slot_map = slotMap;
		if (when !== 'now') return planStart(opts);
		if (job) return startJob(opts);
		live.send({ action: 'start_print', printer_id: p.id, filename: f.path, print_opts: opts });
		toast(`Starting: ${name}`);
		live.printFile = null;
		live.filesFor = null;
	}
</script>

<Dialog.Root open={!!f && !!p} onOpenChange={(o) => !o && close()}>
	<Dialog.Content class="max-h-[90vh] overflow-y-auto sm:max-w-lg">
		<Dialog.Header>
			<Dialog.Title>Send print task</Dialog.Title>
			<Dialog.Description class="break-all">{name}</Dialog.Description>
		</Dialog.Header>

		{#if thumb && thumbOk}
			<img src={thumb} alt="Preview of {name}" class="bg-muted mx-auto rounded-lg object-contain {job ? 'max-h-64 w-full' : 'max-h-40'}" onerror={() => (thumbOk = false)} />
		{/if}
		{#if job && !trays.length && !noColours && tools.length > 1}
			<!-- Several filaments and no Canvas to map: which colour is which tool, next to the picture. -->
			<div class="text-muted-foreground flex flex-wrap justify-center gap-x-4 gap-y-1 text-xs">
				{#each tools as tool (tool.t)}<span class="flex items-center gap-1.5"><span class="swatch size-3" style:--swatch={tool.color || null}></span>T{tool.t + 1} {tool.name}</span>{/each}
			</div>
		{/if}

		{#if stats.time || stats.grams != null || stats.mm != null || stats.layers != null}
			<div class="text-muted-foreground flex flex-wrap gap-x-5 gap-y-1 text-sm">
				<span class="flex items-center gap-1.5"><Clock class="size-4 shrink-0" aria-hidden="true" />{hms(stats.time)}{#if ready}<span class="text-xs">{ready}</span>{/if}</span>
				<span class="flex items-center gap-1.5"><Package class="size-4 shrink-0" aria-hidden="true" />{stats.grams != null ? `${Number(stats.grams).toFixed(2)}g` : stats.mm != null ? `${Math.round(stats.mm)}mm` : '--'}</span>
				<span class="flex items-center gap-1.5"><Layers class="size-4 shrink-0" aria-hidden="true" />{stats.layers ?? '--'}</span>
			</div>
		{/if}

		{#if trays.length}
			<div class="space-y-3">
				<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Canvas slots</div>
				{#each tools as tool, i (tool.t)}
					<div class="space-y-1.5">
						<div class="flex items-center gap-2 text-sm">
							<span class="font-medium">{noColours ? 'Filament' : `T${tool.t + 1}`}</span>
							<span class="swatch size-3" style:--swatch={tool.color || null}></span>
							<span class="text-muted-foreground">{tool.name}</span>
						</div>
						<div class="flex flex-wrap gap-1.5" role="group" aria-label="Slot for {noColours ? 'the filament' : `T${tool.t + 1}`}">
							{#each trays as tr (tr.tray_id)}
								{@const v = `${tr.canvas_id}:${tr.tray_id}`}
								{@const wrong = !!(tool.name && tr.type && tool.name !== tr.type)}
								<Button size="sm" variant={choice[i] === v ? 'default' : 'secondary'} class={wrong ? 'ring-1 ring-warning/60' : ''} aria-pressed={choice[i] === v}
									aria-label="Slot {tr.tray_id + 1}, {tr.type || 'unknown'}{tr.label ? `, ${tr.label}` : ''}{wrong ? `, not ${tool.name}` : ''}"
									title="Slot {tr.tray_id + 1} · {tr.type || '?'}{tr.label ? ' · ' + tr.label : ''}" onclick={() => (choice[i] = v)}>
									<span class="swatch swatch-ink grid size-4 place-items-center text-3xs" style:--swatch={tr.color || null} style:--swatch-ink={swatchInk(tr.color)}>{tr.tray_id + 1}</span>{tr.type || '?'}{wrong ? ' !' : ''}
								</Button>
							{/each}
							<Button size="sm" variant={choice[i] === 'auto' ? 'default' : 'secondary'} aria-pressed={choice[i] === 'auto'} title="Auto (printer decides)" onclick={() => (choice[i] = 'auto')}>Auto</Button>
						</div>
					</div>
				{/each}
				{#if warnings.length}
					<p class="flex gap-2 text-xs text-warning" role="status"><TriangleAlert class="size-4 shrink-0" aria-hidden="true" />{warnings.join(' ')}</p>
				{/if}
			</div>
		{/if}

		{#if !httpPrinter}
			<div class="space-y-2">
				<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Build plate</div>
				<div class="grid grid-cols-2 gap-2" role="group" aria-label="Build plate">
					<Button variant={!smooth ? 'default' : 'secondary'} aria-pressed={!smooth} onclick={() => (smooth = false)}>Textured (Side A)</Button>
					<Button variant={smooth ? 'default' : 'secondary'} aria-pressed={smooth} onclick={() => (smooth = true)}>Smooth (Side B)</Button>
				</div>
			</div>
			<div class="space-y-3">
				<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Options</div>
				<div class="flex items-center justify-between"><Label for="opt-timelapse">Time-lapse</Label><Switch id="opt-timelapse" bind:checked={timelapse} /></div>
				<div class="flex items-center justify-between"><Label for="opt-leveling">Heated bed leveling</Label><Switch id="opt-leveling" bind:checked={leveling} /></div>
			</div>
		{/if}

		<div class="space-y-2">
			<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider" id="opt-when">When</div>
			<div class="grid grid-cols-3 gap-2" role="group" aria-labelledby="opt-when">
				<Button variant={when === 'now' ? 'default' : 'secondary'} aria-pressed={when === 'now'} onclick={() => (when = 'now')}>Now</Button>
				<Button variant={when === 'at' ? 'default' : 'secondary'} aria-pressed={when === 'at'} onclick={() => (when = 'at')}>Start at</Button>
				<Button variant={when === 'by' ? 'default' : 'secondary'} aria-pressed={when === 'by'} onclick={() => (when = 'by')}>Finish by</Button>
			</div>
			{#if when !== 'now'}
				<div class="flex items-center gap-3">
					<Label for="opt-clock" class="shrink-0">{when === 'at' ? 'Start at' : 'Finish by'}</Label>
					<Input id="opt-clock" type="time" class="w-32" bind:value={clockAt} />
				</div>
				{#if planError && clockAt}
					<p class="text-xs text-warning" role="status">{planError}</p>
				{:else if planLine}
					<p class="text-sm" role="status">{planLine}</p>
					{#if planOverrun}<p class="text-muted-foreground text-xs">{planOverrun}</p>{/if}
				{/if}
				<p class="text-muted-foreground text-xs">Clear the plate now: nobody needs to be at the printer when it starts. If the printer is used, offline or in error by then, the plan is called off and you get a notification.</p>
			{:else if p?.planned}
				<p class="flex gap-2 text-xs text-warning" role="status"><TriangleAlert class="size-4 shrink-0" aria-hidden="true" />This printer has a planned start ({plannedText(p)}). Starting now calls it off.</p>
			{/if}
		</div>

		<Dialog.Footer>
			<Button variant="secondary" onclick={close}>Cancel</Button>
			<Button onclick={start} disabled={sending || (when !== 'now' && (!clockAt || !!planError))}>{when === 'now' ? 'Print' : 'Plan start'}</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
