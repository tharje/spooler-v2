<script lang="ts">
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import Reel from './Reel.svelte';
	import Controls from './Controls.svelte';
	import PluginItem from './PluginItem.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { Clock, Flag, Layers, Spool as SpoolIcon, Timer, VideoOff, FolderOpen, TriangleAlert, Wrench, Lightbulb, CalendarClock, Bug } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { Printer, Spool } from './types';
	import { live } from './live.svelte';
	import { history } from './history.svelte';
	import { service } from './service.svelte';
	import { resolve } from '$app/paths';
	import { ISSUES_URL } from './project';
	import { plannedText } from './planned';
	import { ask } from './confirm.svelte';
	import { queueCall } from './queue-api';
	import { toast } from 'svelte-sonner';
	import { ago, badgeText, cameraSrc, doneAt, duration, paceText, timeLeft, faultText, filament, fullName, isActive, isPaused, isPrinting, isStale, lastPrint, offlineText, pauses, reasonText, shortName, singleSpool, slots, stateOf } from './view';
	import { cameraFeed } from './camera-feed.svelte';

	// The card lays itself out from its own width: a wide card puts the camera beside the details,
	// a narrow one puts the camera first with the print and details below it.
	let { p, spools }: { p: Printer; spools: Spool[] } = $props();

	const st = $derived(stateOf(p));
	const active = $derived(isActive(p));
	const cam = $derived(cameraSrc(p));
	// Dropped while the tab is hidden and reopened when the page is back (#318).
	cameraFeed.start();
	const camShown = $derived(cameraFeed.srcFor(cam));
	const canvas = $derived(slots(p));
	const single = $derived(canvas.length ? null : singleSpool(p, spools));
	// A spool's grams during a print are Spooler's estimate (#148): marked ≈, said in words below.
	const estimating = $derived(canvas.some((s) => s.estimated) || !!single?.estimated);
	const used = $derived(filament(p));
	const spoolman = $derived(live.enabled('spoolman'));
	const openPicker = (trayId: number | null) => {
		live.picker = { printerId: p.id, trayId };
	};
	const done = $derived(doneAt(p));
	// While idle, the newest finished print for this printer (history is newest first).
	const last = $derived(lastPrint(history.list, p.id));
	// A print planned to start later here (#313), and whether this user may call it off.
	const planned = $derived(plannedText(p));
	const canStart = $derived(live.perms.includes('print.start') || !live.user);
	async function cancelPlan() {
		if (!(await ask({ title: 'Cancel the planned start?', description: `${p.planned?.filename.split('/').pop() ?? ''} · ${planned}`, action: 'Cancel start' }))) return;
		try {
			await queueCall('DELETE', `/api/planned/${encodeURIComponent(p.id)}`);
			toast('Planned start cancelled');
		} catch (e) {
			toast.error((e as Error).message);
		}
	}
	// The same finish time without the "Done " prefix: a flag icon says it.
	const eta = $derived(done ? done.replace(/^Done /, '') : null);
	// How the print keeps to the slicer's plan, when the finish comes from the file (#158).
	const pace = $derived(eta ? paceText(p) : null);
	const pct = $derived(Math.round(p.progress ?? 0));
	// The spools grow with the card, so a wide card's detail rail does not end in a large blank.
	const reelSize = 'clamp(36px, 8cqi, 96px)';
	const pz = $derived(pauses(p));
	const reason = $derived(p.state_reason ? reasonText(p.state_reason) : null);
	const stale = $derived(isStale(p, live.serverNow()));
	const capturing = $derived(live.forensicsActive.some((s) => s.printer_id === null || s.printer_id === p.id));
	const pluginStatus = $derived(pluginUi.of('printer.card.status', p.id));
	// The camera stream dropped: say so, with the CC2's known fix.
	let camFailed = $state(false);
	$effect(() => {
		// A new stream (another printer camera, or a reconnect) gets a fresh chance.
		if (camShown) camFailed = false;
	});
	// Only a printer that reports its light (CC2) gets the "Light off" cover on the camera.
	const lightKnown = $derived(p.status?.LightStatus != null);
	const SPAGHETTI: Record<string, [string, string]> = {
		ok: ['bg-success', 'Obico: everything looks OK'],
		suspect: ['bg-warning', 'Obico: something looks off'],
		alert: ['bg-danger', 'Obico: possible print failure'],
		unavailable: ['bg-muted-foreground', 'Obico: detector not reachable']
	};
	const temps = $derived([
		{ label: 'Nozzle', now: p.nozzle_temp, target: p.nozzle_target, tone: 'text-primary' },
		{ label: 'Bed', now: p.bed_temp, target: p.bed_target, tone: 'text-warning' },
		{ label: 'Chamber', now: p.chamber_temp, target: p.chamber_target, tone: 'text-info' }
	]);
	// The printer's error code panel on the Service page, opened at this code.
	const codeHref = (code: string | number) => `${resolve('/service/printer')}?id=${encodeURIComponent(p.id)}&code=${encodeURIComponent(String(code))}`;
</script>

{#snippet pluginStatusLine()}
	{#if pluginStatus.length}
		<div class="space-y-1.5">
			{#each pluginStatus as item (item.plugin_id)}
				<PluginItem {item} />
			{/each}
		</div>
	{/if}
{/snippet}

<!-- The running and idle cards share these three slots, so nothing jumps when a print starts
     or ends: elapsed, layer, and the time that matters then (left while printing, finished
     when idle). -->
{#snippet statsRow(elapsed: string, layers: string, End: typeof Clock, end: string)}
	<div class="text-muted-foreground grid grid-cols-3 gap-2 text-xs">
		<span class="flex items-center gap-1.5 whitespace-nowrap"><Timer class="size-3.5" />{elapsed}</span>
		<span class="flex items-center justify-center gap-1.5 whitespace-nowrap"><Layers class="size-3.5" />{layers}</span>
		<span class="flex items-center justify-end gap-1.5 whitespace-nowrap"><End class="size-3.5" />{end}</span>
	</div>
{/snippet}

<Card.Root size="sm" class="gap-0 py-0 [container-type:inline-size]">
	<Card.Header class="flex flex-row flex-wrap items-center gap-2.5 py-3">
		<span class="relative flex size-2.5">
			{#if st.live}<span class="absolute inline-flex size-full animate-ping rounded-full bg-info opacity-60"></span>{/if}
			<span class="relative inline-flex size-2.5 rounded-full {p.connected ? 'bg-info' : 'bg-muted-foreground'}"></span>
		</span>
		<div class="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 gap-y-0.5">
			<Card.Title class="text-base! font-semibold break-words">{p.name}</Card.Title>
			<span class="text-muted-foreground text-xs break-words">
				<span class="model-full">{fullName(p)}</span>
				<span class="model-short">{shortName(p)}</span>
			</span>
		</div>
		<div class="ms-auto flex min-w-0 flex-wrap items-center justify-end gap-1.5">
			{#if capturing}
				<Badge variant="secondary" class="gap-1 bg-danger/15 text-danger" role="status" title="A forensics capture is recording this printer. Stop it in Settings → Forensics."><Bug class="size-3" />Capturing</Badge>
			{/if}
			{#if live.enabled('service_log') && service.duePrinters.has(p.id)}
				<a href="{resolve('/service/printer')}?id={encodeURIComponent(p.id)}" class="inline-flex h-5 items-center gap-1 rounded-4xl bg-warning/15 px-2 text-xs font-medium whitespace-nowrap text-warning hover:bg-warning/25" title="A service reminder is due. Open this printer's service book."><Wrench class="size-3" />Service due</a>
			{/if}
			{#if p.firmware_tested === false && p.firmware_version}
				<a href={ISSUES_URL} target="_blank" rel="noopener"
					class="inline-flex h-5 items-center gap-1 rounded-4xl bg-warning/15 px-2 text-xs font-medium whitespace-nowrap text-warning hover:bg-warning/25"
					aria-label="Firmware {p.firmware_version} has not been tested with this version of Spooler. Report it on GitHub."
					title="Firmware {p.firmware_version} has not been tested with this version of Spooler. If something doesn't work as expected, it may be the firmware. Please report it on GitHub.">
					<TriangleAlert class="size-3" /><span class="hidden sm:inline">fw {p.firmware_version} untested</span><span class="sm:hidden">Untested</span>
				</a>
			{/if}
			<Badge variant="secondary" class={st.tone}>{badgeText(p)}</Badge>
			<Button variant="ghost" size="icon" class="size-8 rounded-sm" disabled={!p.connected} title="Files" aria-label="Files" onclick={() => live.openFiles(p.id)}><FolderOpen class="size-4" /></Button>
		</div>
	</Card.Header>

	{#if reason && p.state_reason}
		<div class="mx-3 mb-3 rounded-sm border p-2.5 text-xs {p.state_reason.kind === 'error' ? 'border-danger/40 bg-danger/10' : 'border-warning/40 bg-warning/10'}">
			<div><strong>{reason.title}</strong> {reason.by}{reason.detail ? ` — ${reason.detail}` : ''}</div>
			{#if p.state_reason.action}<div class="text-muted-foreground mt-1">{p.state_reason.action}</div>{/if}
			{#if p.state_reason.code}
				{#if live.enabled('service_log')}
					<a class="text-muted-foreground hover:text-foreground mt-1 block underline-offset-2 hover:underline" title="What this code means" href={codeHref(p.state_reason.code)}>Code: {p.state_reason.code} ›</a>
				{:else}<div class="text-muted-foreground mt-1">Code: {p.state_reason.code}</div>{/if}
			{/if}
		</div>
	{:else if p.standalone_fault}
		<div class="mx-3 mb-3 rounded-sm border border-danger/40 bg-danger/10 p-2.5 text-xs">
			<div><strong>Fault</strong> reported by printer — {faultText(p.standalone_fault)}</div>
			{#if p.standalone_fault.action}<div class="text-muted-foreground mt-1">{p.standalone_fault.action}</div>{/if}
			{#if p.standalone_fault.code}
				{#if live.enabled('service_log')}
					<a class="text-muted-foreground hover:text-foreground mt-1 block underline-offset-2 hover:underline" title="What this code means" href={codeHref(p.standalone_fault.code)}>Code: {p.standalone_fault.code} ›</a>
				{:else}<div class="text-muted-foreground mt-1">Code: {p.standalone_fault.code}</div>{/if}
			{/if}
		</div>
	{/if}
	{#if stale && p.last_seen}
		<div class="mx-3 mb-3 flex items-center gap-1.5 text-xs text-warning"><TriangleAlert class="size-3.5" />Last updated {ago(live.serverNow() - p.last_seen)}</div>
	{/if}

	<div class="card-body">
		<div class="camera-col">
			<div class="relative aspect-video overflow-hidden bg-black">
				{#if camShown && live.enabled('camera') && !camFailed}
					<img src={camShown} alt="Camera of {p.name}" class="absolute inset-0 size-full scale-[1.01] object-cover" onerror={() => (camFailed = true)} />
					<Badge class="absolute left-3 top-3 bg-black/60 text-white backdrop-blur">● Live</Badge>
					{#if lightKnown && !live.lightOn(p)}
						<button class="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-black/55 text-sm text-white/90 hover:bg-black/45" onclick={() => live.action(p.id, 'light_on')}>
							<Lightbulb class="size-6" />Light off<span class="text-xs text-white/60">Click to turn it on</span>
						</button>
					{/if}
				{:else}
					<div class="text-muted-foreground grid size-full place-items-center p-4 text-center text-sm">
						<div class="flex flex-col items-center gap-2">
							<VideoOff class="size-6" />
							{#if !p.connected}{offlineText(p)}
							{:else if p.camera_connected === false}Camera not connected on printer
							{:else if camFailed}No camera feed. If it stays dark, the printer's camera service may have stopped: power cycle the printer.
							{:else}No camera feed{/if}
						</div>
					</div>
				{/if}
			</div>

			{#if active || (p.filename && ['complete', 'cancelled', 'error'].includes(p.state))}
				<Card.Content class="space-y-2 py-3">
					<div class="flex items-baseline justify-between gap-3">
						<span class="min-w-0 flex-1 text-sm font-medium break-words">{p.filename || 'Print'}</span>
						<span class="text-primary text-lg font-semibold tabular-nums">{pct}<span class="text-sm">%</span></span>
					</div>
					<div class="relative">
						<Progress value={pct} class="h-1.5" />
						{#each pz.ticks as t (t.layer)}
							<span class="absolute -top-0.5 left-(--at) h-2.5 w-0.5 rounded bg-warning" style:--at="{t.at}%" title="Pause at layer {t.layer}"></span>
						{/each}
					</div>
					<div class="space-y-1.5">
						{@render statsRow(duration(p.time_elapsed), `${p.layer} / ${p.total_layer}`, Clock, active ? duration(timeLeft(p)) : '—')}
						{#if used || eta}
							<div class="text-muted-foreground flex flex-wrap items-start justify-between gap-x-2 gap-y-1 text-xs">
								{#if used}
									<span class="flex min-w-0 items-start gap-1.5"><SpoolIcon class="mt-0.5 size-3.5 shrink-0" />{used}</span>
								{:else}
									<span></span>
								{/if}
								{#if eta}
									<span class="ml-auto flex items-center justify-end gap-1.5 whitespace-nowrap">
										<span class="flex items-center gap-1.5"><Flag class="size-3.5" />{eta}</span>
										{#if pace}<span title="Measured against the slicer's own time plan for this file">· {pace}</span>{/if}
									</span>
								{:else}
									<span></span>
								{/if}
							</div>
						{/if}
					</div>
					{#if p.filament_notice}
						<div class="flex items-start gap-1.5 text-xs text-warning"><TriangleAlert class="mt-0.5 size-3.5 shrink-0" />{p.filament_notice}</div>
					{/if}
					{#if pz.next || isPaused(p)}
						<div class="flex flex-wrap gap-1.5 text-xs">
							{#if isPaused(p)}<Badge variant="outline">Paused — finish time updates when print resumes</Badge>{/if}
							{#if pz.next}
								<Badge variant="outline" class="border-warning/40 text-warning">
									Pause at layer {pz.next.layer}{pz.next.eta == null ? '' : pz.next.eta < 60 ? ' · any moment' : ` · ~${duration(pz.next.eta)}, around ${pz.next.at}`}{pz.next.z != null ? ` · z ${pz.next.z}` : ''}
								</Badge>
							{/if}
						</div>
					{/if}
					{#if isPrinting(p) && p.spaghetti}
						{@const sp = SPAGHETTI[p.spaghetti.state] ?? ['bg-muted-foreground', 'Obico']}
						<div class="flex items-center gap-2 text-xs" title="Last check {new Date(p.spaghetti.at * 1000).toLocaleTimeString()}">
							<span class="size-2 rounded-full {sp[0]}"></span>
							<span class="flex-1">{sp[1]}{p.spaghetti.state === 'suspect' && p.spaghetti.frames ? ` (${p.spaghetti.bad} of ${p.spaghetti.frames} checks)` : ''}</span>
							<span class="text-muted-foreground">{new Date(p.spaghetti.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}</span>
						</div>
					{/if}
					{#if isPrinting(p) && p.dataset}
						<div class="flex flex-wrap items-center gap-2 text-xs" title="Pictures saved for the failure-detection data">
							<span class="text-muted-foreground flex-1">Collecting pictures ({p.dataset.pictures})</span>
							<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'ok')}>Looks OK</Button>
							<Button size="xs" variant="secondary" onclick={() => live.markPicture(p.id, 'failed')}>Failing now</Button>
						</div>
					{/if}
					{@render pluginStatusLine()}
				</Card.Content>
			{:else}
				<!-- Idle: the last finished print, in the same three rows as a running one,
				     so nothing shifts when a print starts or ends. -->
				<Card.Content class="space-y-2 py-3">
					{#if last}
						<div class="flex items-baseline justify-between gap-3">
							<span class="text-muted-foreground min-w-0 flex-1 text-sm break-words">Last: {last.filename}</span>
							{#if last.result}<span class="text-muted-foreground text-xs">{last.result}</span>{/if}
						</div>
						<div class="h-1.5" aria-hidden="true"></div>
						<div class="space-y-1.5">
							{@render statsRow(last.elapsed ?? '—', last.layers ?? '—', Flag, last.when ?? '—')}
							{#if last.filament}
								<div class="text-muted-foreground grid grid-cols-3 gap-2 text-xs">
									<span class="col-span-2 flex min-w-0 items-start gap-1.5"><SpoolIcon class="mt-0.5 size-3.5 shrink-0" />{last.filament}</span>
									<span></span>
								</div>
							{/if}
						</div>
					{:else}
						<div class="flex items-baseline justify-between gap-3">
							<span class="text-muted-foreground text-sm font-medium">No active print</span>
							<span class="text-muted-foreground font-semibold tabular-nums">—</span>
						</div>
						<div class="h-1.5" aria-hidden="true"></div>
						{@render statsRow('—', '—', Clock, '—')}
					{/if}
					{@render pluginStatusLine()}
				</Card.Content>
			{/if}
			{#if planned}
				<Card.Content class="border-t py-2.5">
					<div class="flex items-center gap-2 text-sm">
						<CalendarClock class="text-info size-4 shrink-0" aria-hidden="true" />
						<span class="min-w-0 flex-1"><span class="font-medium">{planned}</span><span class="text-muted-foreground block truncate text-xs">{p.planned?.filename.split('/').pop()}</span></span>
						{#if canStart}<Button size="xs" variant="secondary" aria-label="Cancel the planned start" onclick={cancelPlan}>Cancel</Button>{/if}
					</div>
				</Card.Content>
			{/if}
		</div>

		<div class="detail-col">
			{#if canvas.length || single || spoolman}
				<Card.Content class="py-3">
					<div class="text-muted-foreground mb-1.5 text-3xs font-medium uppercase tracking-wider">
						{canvas.length ? `Canvas · ${canvas.length} slots` : 'Spool'}
					</div>
					{#if canvas.length}
						<div class="slot-grid" class:two={canvas.length === 2}>
							{#each canvas as s (s.n)}
								<button
									class="hover:bg-muted/70 flex min-w-0 flex-col items-center justify-center gap-1 rounded-sm border p-1.5 text-center disabled:pointer-events-none {s.active ? 'border-primary' : s.ask || (s.unlinked && spoolman) ? 'border-warning/40' : 'border-transparent'} {s.ask || (s.unlinked && spoolman) ? 'bg-warning/15' : ''} {s.empty ? 'opacity-50' : ''}"
									disabled={!spoolman}
									title={s.ask ? `Which spool is in slot ${s.n}? Pick it` : s.unlinked && spoolman ? `Slot ${s.n} is loaded, but no spool is linked: its filament isn't tracked` : `Link a spool to slot ${s.n}`}
									onclick={() => openPicker(s.n - 1)}
								>
									<Reel pct={s.empty ? 0 : s.grams != null ? s.pct : null} color={s.color} label={String(s.n)} size={reelSize} />
									<div class="w-full text-2xs font-semibold break-words">{s.material || '—'}{#if s.grams != null}{' '}{#if s.estimated}<span aria-hidden="true">≈</span><span class="sr-only">about </span>{/if}{s.grams}g{/if}</div>
									<div class="w-full text-3xs break-words {s.ask || (s.unlinked && spoolman) ? 'text-warning font-semibold leading-tight' : 'text-muted-foreground'}">{s.name}</div>
								</button>
							{/each}
						</div>
					{:else if single}
						<button class="border-primary hover:bg-muted/70 flex w-full items-center gap-2.5 rounded-sm border p-2 text-left disabled:pointer-events-none" disabled={!spoolman} title="Change the spool" onclick={() => openPicker(null)}>
							<Reel pct={single.pct} color={single.color} label="1" size={reelSize} />
							<div class="min-w-0 text-xs leading-tight">
								<div class="font-semibold break-words">
									{single.material} · {#if single.estimated}<span aria-hidden="true">≈ </span><span class="sr-only">about </span>{/if}{single.grams} g / {single.total} g
									{#if single.none}<Badge variant="secondary" class="ml-1 h-4 bg-danger/20 px-1.5 text-3xs text-danger">Empty</Badge>
									{:else if single.low}<Badge variant="secondary" class="ml-1 h-4 bg-warning/20 px-1.5 text-3xs text-warning">Low</Badge>{/if}
								</div>
								<div class="text-muted-foreground break-words">{single.name}</div>
							</div>
						</button>
					{:else}
						<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center justify-center rounded-sm border border-dashed p-3 text-sm" onclick={() => openPicker(null)}>
							No spool assigned · Assign
						</button>
					{/if}
					{#if estimating}
						<p class="text-muted-foreground mt-1.5 text-3xs">≈ Estimated while it prints. The real weight follows when the print ends.</p>
					{/if}
				</Card.Content>
			{/if}

			<div class="temps-row mx-4 grid grid-cols-3">
				{#each temps as t}
					<div class="px-4 py-2 text-right">
						<div class="text-muted-foreground text-3xs font-medium uppercase tracking-wider">{t.label}</div>
						<div class="text-lg font-semibold tabular-nums {p.connected ? t.tone : 'text-muted-foreground'}">
							{p.connected ? Math.round(t.now) : '—'}<span class="text-sm">°C</span>
						</div>
						<div class="text-muted-foreground text-2xs">Target {t.target ? `${Math.round(t.target)}°C` : '—'}</div>
					</div>
				{/each}
			</div>

			<div class="controls-row mx-4 py-2.5"><Controls {p} /></div>
		</div>
	</div>
</Card.Root>

<style>
	/* The card's own width decides the shape, not the screen: a wide card puts the camera beside
	   the details, a narrow one puts the camera first with the print and details below it. */
	.card-body {
		display: block;
	}

	.camera-col,
	.detail-col {
		min-width: 0;
	}

	.detail-col > .temps-row,
	.detail-col > .controls-row {
		border-top: 1px solid var(--border);
	}

	/* The model follows the card's width like everything else: the short name on a phone-sized
	   card, the vendor and full model once there is room beside the printer name. */
	.model-full {
		display: none;
	}

	@container (min-width: 420px) {
		.model-full {
			display: inline;
		}

		.model-short {
			display: none;
		}
	}

	/* Wide card: camera + print on the left, details on the right. */
	@container (min-width: 560px) {
		.card-body {
			display: grid;
			grid-template-columns: minmax(0, 1.65fr) minmax(250px, 1fr);
		}

		.detail-col {
			border-left: 1px solid var(--border);
		}

		/* The rail is a column of its own: the temperatures and controls sit at the card's
		   foot, so a tall spool block or a missing one does not leave a blank tail. */
		.detail-col {
			display: flex;
			flex-direction: column;
		}

		.detail-col > .temps-row {
			margin-top: auto;
		}
	}

	/* The CC2's physical spool order: 1 top-left, 2 bottom-left, 3 bottom-right, 4 top-right.
	   Two slots use the top row; three leave the top-right empty. */
	.slot-grid {
		display: grid;
		grid-template-columns: repeat(2, minmax(0, 1fr));
		gap: 4px;
	}

	.slot-grid > :nth-child(1) {
		grid-area: 1 / 1;
	}

	.slot-grid > :nth-child(2) {
		grid-area: 2 / 1;
	}

	.slot-grid > :nth-child(3) {
		grid-area: 2 / 2;
	}

	.slot-grid > :nth-child(4) {
		grid-area: 1 / 2;
	}

	.slot-grid.two > :nth-child(2) {
		grid-area: 1 / 2;
	}
</style>
