<script lang="ts">
	import * as Card from '$lib/components/ui/card/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { Progress } from '$lib/components/ui/progress/index.js';
	import { Separator } from '$lib/components/ui/separator/index.js';
	import Reel from './Reel.svelte';
	import Controls from './Controls.svelte';
	import { Clock, Layers, Timer, VideoOff, FolderOpen } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button/index.js';
	import type { Printer, Spool } from './types';
	import { live } from './live.svelte';
	import { cameraSrc, doneAt, duration, filament, isActive, model, singleSpool, slots, stateOf } from './view';

	let { p, spools }: { p: Printer; spools: Spool[] } = $props();

	const st = $derived(stateOf(p));
	const active = $derived(isActive(p));
	const cam = $derived(cameraSrc(p));
	const canvas = $derived(slots(p));
	const single = $derived(canvas.length ? null : singleSpool(p, spools));
	const used = $derived(filament(p));
	const spoolman = $derived(live.enabled('spoolman'));
	const openPicker = (trayId: number | null) => (live.picker = { printerId: p.id, trayId });
	const done = $derived(doneAt(p));
	const pct = $derived(Math.round(p.progress ?? 0));
	const nextPause = $derived(p.gcode_pauses?.find((x) => x.layer > p.layer));
	const temps = $derived([
		{ label: 'Nozzle', now: p.nozzle_temp, target: p.nozzle_target, tone: 'text-primary' },
		{ label: 'Bed', now: p.bed_temp, target: p.bed_target, tone: 'text-amber-300' },
		{ label: 'Chamber', now: p.chamber_temp, target: p.chamber_target, tone: 'text-sky-300' }
	]);
</script>

<Card.Root class="gap-0 py-0">
	<Card.Header class="flex flex-row items-center gap-3 py-4">
		<span class="relative flex size-2.5">
			{#if st.live}<span class="absolute inline-flex size-full animate-ping rounded-full bg-sky-400 opacity-60"></span>{/if}
			<span class="relative inline-flex size-2.5 rounded-full {p.connected ? 'bg-sky-400' : 'bg-zinc-600'}"></span>
		</span>
		<div class="min-w-0 flex-1">
			<Card.Title class="text-base">{p.name}</Card.Title>
			<Card.Description class="truncate text-xs">{model(p)}</Card.Description>
		</div>
		<Badge variant="secondary" class={st.tone}>{st.label}</Badge>
		<Button variant="ghost" size="icon" class="size-8" disabled={!p.connected} title="Files" aria-label="Files" onclick={() => live.openFiles(p.id)}><FolderOpen class="size-4" /></Button>
	</Card.Header>

	<div class="relative aspect-video overflow-hidden bg-black">
		{#if cam}
			<img src={cam} alt="Camera of {p.name}" class="size-full object-cover" />
			<Badge class="absolute left-3 top-3 bg-black/60 text-white backdrop-blur">● Live</Badge>
		{:else}
			<div class="text-muted-foreground grid size-full place-items-center text-sm">
				<div class="flex flex-col items-center gap-2">
					<VideoOff class="size-6" />
					{p.connected ? 'No camera feed' : 'Printer offline'}
				</div>
			</div>
		{/if}
	</div>

	{#if active || (p.filename && ['complete', 'cancelled', 'error'].includes(p.state))}
		<Card.Content class="space-y-3 py-4">
			<div class="flex items-baseline justify-between gap-3">
				<span class="truncate font-medium">{p.filename || 'Print'}</span>
				<span class="text-primary text-lg font-semibold tabular-nums">{pct}%</span>
			</div>
			<Progress value={pct} class="h-2" />
			<div class="text-muted-foreground grid grid-cols-3 gap-2 text-xs">
				<span class="flex items-center gap-1.5"><Timer class="size-3.5" />{duration(p.time_elapsed)}</span>
				<span class="flex items-center justify-center gap-1.5"><Layers class="size-3.5" />{p.layer} / {p.total_layer}</span>
				<span class="flex items-center justify-end gap-1.5"><Clock class="size-3.5" />{active ? duration(p.time_remaining) : '—'}</span>
			</div>
			{#if done || used || nextPause}
				<div class="flex flex-wrap gap-2 text-xs">
					{#if done}<Badge variant="outline">Done ~{done}</Badge>{/if}
					{#if used}<Badge variant="outline">{used}</Badge>{/if}
					{#if nextPause}<Badge variant="outline" class="border-amber-500/40 text-amber-300">Pause at layer {nextPause.layer}</Badge>{/if}
				</div>
			{/if}
		</Card.Content>
		<Separator />
	{/if}

	{#if canvas.length || single || spoolman}
		<Card.Content class="py-4">
			<div class="text-muted-foreground mb-2 text-[11px] font-medium uppercase tracking-wider">
				{canvas.length ? `Canvas · ${canvas.length} slots` : 'Spool'}
			</div>
			{#if canvas.length}
				<div class="grid gap-2" style="grid-template-columns: repeat({Math.min(canvas.length, 4)}, minmax(0, 1fr))">
					{#each canvas as s (s.n)}
						<button
							class="hover:bg-accent flex flex-col items-center gap-1.5 rounded-lg border p-3 text-center disabled:pointer-events-none {s.active ? 'border-primary/60 bg-primary/10' : ''} {s.empty ? 'opacity-50' : ''}"
							disabled={!spoolman}
							title="Link a spool to slot {s.n}"
							onclick={() => openPicker(s.n - 1)}
						>
							<Reel pct={s.pct} color={s.color} label={String(s.n)} size={48} />
							<div class="text-xs font-semibold">{s.material || '—'}{s.grams != null ? ` · ${s.grams} g` : ''}</div>
							<div class="text-muted-foreground w-full truncate text-[11px]">{s.name}</div>
						</button>
					{/each}
				</div>
			{:else if single}
				<button class="border-primary/60 bg-primary/10 hover:bg-primary/15 flex w-full items-center gap-2.5 rounded-lg border p-2.5 text-left disabled:pointer-events-none" disabled={!spoolman} title="Change the spool" onclick={() => openPicker(null)}>
					<Reel pct={single.pct} color={single.color} label="1" />
					<div class="min-w-0 text-xs leading-tight">
						<div class="font-semibold">{single.material} · {single.grams} g</div>
						<div class="text-muted-foreground truncate">{single.name}</div>
					</div>
				</button>
			{:else}
				<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center justify-center rounded-lg border border-dashed p-3 text-sm" onclick={() => openPicker(null)}>
					No spool assigned · Assign
				</button>
			{/if}
		</Card.Content>
		<Separator />
	{/if}

	<div class="grid grid-cols-3 divide-x">
		{#each temps as t}
			<div class="px-5 py-3">
				<div class="text-muted-foreground text-[11px] font-medium uppercase tracking-wider">{t.label}</div>
				<div class="text-2xl font-semibold tabular-nums {p.connected ? t.tone : 'text-muted-foreground'}">
					{p.connected ? Math.round(t.now) : '—'}<span class="text-sm">°C</span>
				</div>
				<div class="text-muted-foreground text-xs">Target {t.target ? `${Math.round(t.target)}°C` : '—'}</div>
			</div>
		{/each}
	</div>

	<Separator />

	<div class="px-6 py-3"><Controls {p} /></div>
</Card.Root>
