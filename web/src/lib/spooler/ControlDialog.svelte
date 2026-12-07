<script lang="ts">
	// Advanced control: temperatures, fans, axes and calibration. The server
	// decides what is allowed (control.py); this only lays it out, like
	// public/app-control.js.
	import * as Dialog from '$lib/components/ui/dialog/index.js';
	import * as Tabs from '$lib/components/ui/tabs/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Input } from '$lib/components/ui/input/index.js';
	import { Checkbox } from '$lib/components/ui/checkbox/index.js';
	import { Label } from '$lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import { SlidersHorizontal, House, TriangleAlert } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import { stateOf } from './view';

	const UNLOCK_MS = 10 * 60 * 1000;
	// One column per heater the printer has (one to three); whole class names, so Tailwind sees them.
	const COLS: Record<number, string> = { 1: 'grid-cols-1', 2: 'grid-cols-2', 3: 'grid-cols-3' };
	const WARN_KEY = 'spooler.ctlWarnOff'; // shared with the current frontend
	const PRESETS = [
		{ name: 'PLA', nozzle: 210, bed: 60 },
		{ name: 'PETG', nozzle: 240, bed: 80 },
		{ name: 'ABS', nozzle: 260, bed: 100 }
	];
	const unlocked: Record<string, number> = {};

	const p = $derived(live.controlFor ? live.printers[live.controlFor] : undefined);
	const caps = $derived(p?.capabilities ?? []);
	const has = (c: string) => caps.includes(c);
	const busy = $derived(!!p && ['printing', 'pausing', 'paused', 'preparing', 'stopping'].includes(p.state));

	let warned = $state(false);
	let skipWarn = $state(false);
	let tab = $state('heat');
	let step = $state(1);
	let pidOpen = $state(false);
	let pidTarget = $state(220);
	let inputs = $state<Record<string, string>>({});
	let fanDraft = $state<Record<string, number | null>>({});

	// The warning comes first, unless turned off in this browser or the panel
	// was used for this printer in the last ten minutes.
	$effect(() => {
		const id = live.controlFor;
		if (!id) return;
		let off = false;
		try {
			off = localStorage.getItem(WARN_KEY) === '1';
		} catch {}
		warned = off || (unlocked[id] != null && Date.now() - unlocked[id] < UNLOCK_MS);
		pidOpen = false;
		inputs = {};
		fanDraft = {};
	});

	const heaters = $derived(
		(
			[
				['nozzle', 'Nozzle', 'temp_nozzle', p?.nozzle_temp, p?.nozzle_target],
				['bed', 'Bed', 'temp_bed', p?.bed_temp, p?.bed_target],
				['chamber', 'Chamber', 'temp_chamber', p?.chamber_temp, p?.chamber_target]
			] as const
		).filter(([, , c]) => has(c))
	);
	const fans = $derived(
		(
			[
				['part', 'Part cooling', 'fan_part'],
				['aux', 'Auxiliary', 'fan_aux'],
				['chamber', 'Chamber', 'fan_chamber']
			] as const
		).filter(([, , c]) => has(c))
	);
	const motionOk = $derived(has('move') || has('home'));
	const calib = $derived(has('level') || has('pid') || has('shaper'));
	const tabs = $derived(
		(
			[
				['heat', 'Heat', heaters.length > 0],
				['fans', 'Fans', fans.length > 0],
				['move', 'Move', motionOk],
				['calib', 'Calibrate', calib],
				['log', 'Log', true]
			] as const
		).filter((t) => t[2])
	);
	// A tab this printer doesn't have falls back to the first one. Only while the
	// dialog is open: with no printer, only Log exists, and the last tab used
	// should stay selected for next time.
	$effect(() => {
		if (p && !tabs.some((t) => t[0] === tab)) tab = tabs[0][0];
	});

	function send(action: string, extra: object = {}) {
		if (!p) return;
		unlocked[p.id] = Date.now();
		live.send({ action, printer_id: p.id, ...extra });
	}
	function accept() {
		if (skipWarn)
			try {
				localStorage.setItem(WARN_KEY, '1');
			} catch {}
		if (p) unlocked[p.id] = Date.now();
		warned = true;
	}
	function setTemp(heater: string) {
		const v = parseFloat(inputs[heater] ?? '');
		if (!Number.isNaN(v)) send('set_temperature', { heater, target: v });
	}
	function preset(i: number) {
		const pr = PRESETS[i];
		if (has('temp_nozzle')) send('set_temperature', { heater: 'nozzle', target: pr.nozzle });
		if (has('temp_bed')) send('set_temperature', { heater: 'bed', target: pr.bed });
	}
	function setFan(fan: string, pct: number | string) {
		const v = Math.round(Math.max(0, Math.min(100, Number(pct))));
		if (pct === '' || !Number.isFinite(v)) return;
		send('set_fan', { fan, percent: v });
		fanDraft[fan] = null;
	}
	const fanNow = (f: string) => Math.round(Number(p?.status?.FanSpeed?.[f] ?? 0)) || 0;
	async function level() {
		if (await ask({ title: 'Start auto leveling?', description: 'The printer heats up and probes the bed.', action: 'Start' })) send('auto_level');
	}
	async function shaper() {
		if (await ask({ title: 'Run the resonance test?', description: 'Input shaper: the printer homes and shakes the toolhead and bed for a few minutes. Keep the bed clear.', action: 'Start' }))
			send('shaper_calibrate');
	}
	function pid() {
		const t = Math.round(Number(pidTarget));
		if (!Number.isFinite(t) || t < 150 || t > 280) return toast.error('PID target must be 150–280 °C');
		send('pid_calibrate', { target: t });
		pidOpen = false;
	}

	// Idle guard: heating left on without a print turns off after N minutes.
	type Idle = { minutes: number; can_edit: boolean; printers?: Record<string, number>; at: number };
	let idle = $state<Idle | null>(null);
	let idleMin = $state('');
	let now = $state(Date.now());
	async function loadIdle() {
		const r = await fetch('/api/control/idle-guard').catch(() => null);
		if (!r?.ok) return;
		idle = { ...(await r.json()), at: Date.now() };
		idleMin = String(idle!.minutes);
	}
	async function saveIdle() {
		const min = Number(idleMin);
		if (!Number.isInteger(min) || min < 0 || min > 1440) return toast.error('Enter whole minutes, 0–1440 (0 = off)');
		const r = await fetch('/api/integrations', {
			method: 'PATCH',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ values: { 'control.idle_heater_min': min } })
		}).catch(() => null);
		const data = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(data?.error || 'Could not save');
		toast(min ? `Idle guard: heating turns off after ${min} min` : 'Idle guard turned off');
		loadIdle();
	}
	$effect(() => {
		if (!p || !warned) return;
		loadIdle();
		const t = setInterval(() => {
			now = Date.now();
			if (idle && now - idle.at > 15000) loadIdle();
		}, 1000);
		return () => clearInterval(t);
	});
	const idleLeft = $derived.by(() => {
		const left = p && idle?.minutes ? idle.printers?.[p.id] : undefined;
		if (left == null) return null;
		const s = Math.max(0, left - Math.floor((now - idle!.at) / 1000));
		return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
	});

	// Who did what from this panel, newest first.
	type LogEntry = { time: number; user?: string; action: string; params?: Record<string, unknown>; result: string };
	const LABEL: Record<string, string> = {
		set_temperature: 'Temperature', set_fan: 'Fan', move_axis: 'Move', home: 'Home', auto_level: 'Auto leveling',
		heaters_off: 'All heating off', pid_calibrate: 'PID calibration', shaper_calibrate: 'Resonance test'
	};
	let log = $state<LogEntry[] | string>('Loading…');
	async function loadLog() {
		if (!p) return;
		const r = await fetch(`/api/control/log?printer=${encodeURIComponent(p.id)}`).catch(() => null);
		if (!r?.ok) return (log = r?.status === 403 ? "You don't have access to the log." : 'Could not load the log.');
		const entries: LogEntry[] = await r.json();
		log = entries.length ? entries : 'Nothing yet.';
	}
	$effect(() => {
		if (tab === 'log' && p && warned) loadLog();
	});
	function paramText(e: LogEntry) {
		const q = (e.params ?? {}) as Record<string, string | number>;
		if (e.action === 'set_temperature') return `${q.heater ?? ''} → ${q.target ?? ''} °C`;
		if (e.action === 'set_fan') return `${q.fan ?? ''} → ${q.percent ?? ''} %`;
		if (e.action === 'move_axis') return `${q.axis ?? ''} ${Number(q.distance) > 0 ? '+' : ''}${q.distance ?? ''} mm`;
		if (e.action === 'home') return String(q.axes ?? '');
		if (e.action === 'pid_calibrate') return `${q.target ?? ''} °C`;
		if (e.action === 'heaters_off' && q.idle_min) return `after ${q.idle_min} min idle`;
		return '';
	}
</script>

<Dialog.Root open={!!p} onOpenChange={(o) => !o && (live.controlFor = null)}>
	<Dialog.Content class="max-h-[90vh] overflow-y-auto sm:max-w-xl">
		{#if p && !warned}
			<Dialog.Header>
				<Dialog.Title class="flex items-center gap-2"><SlidersHorizontal class="size-5" />Advanced control</Dialog.Title>
				<Dialog.Description class="space-y-2 pt-2">
					<span class="block">You are about to control <strong class="text-foreground">{p.name}</strong> directly. Temperatures, fans, movement and calibration are sent to the printer right away, without the checks a print job has.</span>
					<span class="block">Make sure the printer is free to move and that nobody is working on it.</span>
				</Dialog.Description>
			</Dialog.Header>
			<div class="flex items-center gap-2"><Checkbox id="ctl-skip" bind:checked={skipWarn} /><Label for="ctl-skip">Don't show this again</Label></div>
			<Dialog.Footer>
				<Button variant="secondary" onclick={() => (live.controlFor = null)}>Cancel</Button>
				<Button onclick={accept}>Continue</Button>
			</Dialog.Footer>
		{:else if p}
			<Dialog.Header>
				<Dialog.Title class="flex items-center gap-2">
					<SlidersHorizontal class="size-5" />{p.name}
					<Badge variant="secondary" class={stateOf(p).tone}>{stateOf(p).label}</Badge>
				</Dialog.Title>
				<Dialog.Description>Changes happen immediately.</Dialog.Description>
			</Dialog.Header>

			{#if !p.controls_verified}
				<div class="flex gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
					<TriangleAlert class="size-4 shrink-0" />Not yet tested on this printer model. Commands are sent to the printer, so stay with it and check that each one does what it should.
				</div>
			{/if}

			{#if heaters.length}
				<div class="grid gap-2 {COLS[heaters.length] ?? 'grid-cols-3'}">
					{#each heaters as [h, label, , cur, tgt] (h)}
						<div class="rounded-lg border p-3 {tgt ? 'border-primary/50 bg-primary/10' : ''}">
							<div class="text-muted-foreground text-[11px] uppercase tracking-wider">{label}</div>
							<div class="text-2xl font-semibold tabular-nums">{Math.round(cur ?? 0)}°</div>
							<div class="text-muted-foreground text-xs">target {tgt ? `${Math.round(tgt)}°` : 'off'}</div>
						</div>
					{/each}
				</div>
			{/if}
			{#if idleLeft}<p class="text-xs text-amber-300">Not printing · heating turns off in {idleLeft}</p>{/if}

			<Tabs.Root bind:value={tab}>
				<Tabs.List class="w-full">
					{#each tabs as [k, label] (k)}<Tabs.Trigger value={k}>{label}</Tabs.Trigger>{/each}
				</Tabs.List>

				<Tabs.Content value="heat" class="space-y-4 pt-3">
					<div class="flex flex-wrap items-center gap-2">
						<span class="text-muted-foreground text-xs">Presets</span>
						{#each PRESETS as pr, i (pr.name)}
							<Button size="sm" variant="secondary" onclick={() => preset(i)}>{pr.name} <span class="text-muted-foreground text-xs">{pr.nozzle}/{pr.bed}</span></Button>
						{/each}
					</div>
					{#each heaters as [h, label, , , tgt] (h)}
						{@const max = p.limits?.[h]?.max ?? 300}
						<div class="flex items-center gap-2">
							<span class="w-20 text-sm">{label}</span>
							<Input type="number" min="0" max={max} step="5" class="w-28" placeholder={tgt ? String(Math.round(tgt)) : 'off'} title="0–{max} °C"
								aria-label="{label} target, 0–{max} °C" bind:value={inputs[h]} onkeydown={(e) => e.key === 'Enter' && setTemp(h)} />
							<span class="text-muted-foreground text-sm">°C</span>
							<Button size="sm" onclick={() => setTemp(h)}>Set</Button>
							<Button size="sm" variant="secondary" onclick={() => send('set_temperature', { heater: h, target: 0 })}>Off</Button>
						</div>
					{/each}
					<Button variant="destructive" class="w-full" onclick={() => send('heaters_off')}>Turn off all heating</Button>
					<div class="flex items-center gap-3 rounded-lg border p-3">
						<div class="flex-1 text-sm"><div class="font-medium">Idle guard</div><div class="text-muted-foreground text-xs">Turns heating off when the printer has been idle this long (0 = off).</div></div>
						{#if idle?.can_edit}
							<Input type="number" min="0" max="1440" step="5" class="w-20" aria-label="Idle guard minutes" bind:value={idleMin} onkeydown={(e) => e.key === 'Enter' && saveIdle()} />
							<span class="text-muted-foreground text-sm">min</span>
							<Button size="sm" variant="secondary" onclick={saveIdle}>Save</Button>
						{:else if idle}
							<span class="text-sm">{idle.minutes ? `${idle.minutes} min` : 'Off'}</span>
						{/if}
					</div>
				</Tabs.Content>

				<Tabs.Content value="fans" class="space-y-4 pt-3">
					{#each fans as [f, label] (f)}
						{@const v = fanDraft[f] ?? fanNow(f)}
						<div class="space-y-2">
							<div class="flex justify-between text-sm"><span>{label}</span><span class="text-muted-foreground tabular-nums">{fanNow(f)}%</span></div>
							<div class="flex items-center gap-2">
								<input type="range" min="0" max="100" step="1" value={v} class="accent-primary flex-1" aria-label="{label} speed"
									oninput={(e) => (fanDraft[f] = +e.currentTarget.value)} onchange={(e) => setFan(f, e.currentTarget.value)} />
								<Input type="number" min="0" max="100" class="w-20" value={v} aria-label="{label} percent"
									onchange={(e) => setFan(f, e.currentTarget.value)} />
								<Button size="sm" variant="secondary" onclick={() => setFan(f, 0)}>Off</Button>
							</div>
						</div>
					{/each}
				</Tabs.Content>

				<Tabs.Content value="move" class="space-y-4 pt-3">
					{#if busy}<p class="text-sm text-amber-300">Axes are locked while the printer is printing or paused.</p>{/if}
					<div class="flex flex-wrap items-center justify-center gap-8 {busy ? 'pointer-events-none opacity-40' : ''}">
						{#if has('move')}
							<div class="grid grid-cols-3 gap-2">
								<span></span><Button variant="secondary" onclick={() => send('move_axis', { axis: 'Y', distance: step })}>Y+</Button><span></span>
								<Button variant="secondary" onclick={() => send('move_axis', { axis: 'X', distance: -step })}>X−</Button>
								{#if has('home_axes')}<Button variant="outline" aria-label="Home XY" title="Home XY" onclick={() => send('home', { axes: 'XY' })}><House /></Button>{:else}<span></span>{/if}
								<Button variant="secondary" onclick={() => send('move_axis', { axis: 'X', distance: step })}>X+</Button>
								<span></span><Button variant="secondary" onclick={() => send('move_axis', { axis: 'Y', distance: -step })}>Y−</Button><span></span>
							</div>
							<div class="grid gap-2">
								<Button variant="secondary" onclick={() => send('move_axis', { axis: 'Z', distance: step })}>Z+</Button>
								{#if has('home_axes')}<Button variant="outline" aria-label="Home Z" title="Home Z" onclick={() => send('home', { axes: 'Z' })}><House /></Button>{/if}
								<Button variant="secondary" onclick={() => send('move_axis', { axis: 'Z', distance: -step })}>Z−</Button>
							</div>
						{/if}
					</div>
					<div class="flex flex-wrap items-center justify-center gap-2 {busy ? 'pointer-events-none opacity-40' : ''}">
						{#if has('move')}
							{#each [0.1, 1, 10] as v (v)}<Button size="sm" variant={step === v ? 'default' : 'secondary'} onclick={() => (step = v)}>{v} mm</Button>{/each}
						{/if}
						{#if has('home')}<Button size="sm" variant="outline" onclick={() => send('home', { axes: 'XYZ' })}><House />Home all</Button>{/if}
					</div>
				</Tabs.Content>

				<Tabs.Content value="calib" class="space-y-2 pt-3">
					{#if has('level')}
						<div class="flex items-center gap-3 rounded-lg border p-3"><div class="flex-1 text-sm"><div class="font-medium">Auto leveling</div><div class="text-muted-foreground text-xs">Heats up and probes the bed.</div></div><Button size="sm" variant="secondary" onclick={level}>Start</Button></div>
					{/if}
					{#if has('pid')}
						<div class="space-y-3 rounded-lg border p-3">
							<div class="flex items-center gap-3"><div class="flex-1 text-sm"><div class="font-medium">PID calibrate nozzle</div><div class="text-muted-foreground text-xs">Tunes the nozzle heater for one temperature.</div></div><Button size="sm" variant="secondary" onclick={() => (pidOpen = !pidOpen)}>Choose…</Button></div>
							{#if pidOpen}
								<p class="text-muted-foreground text-xs">Use the temperature you print at most (PLA 210–220 °C, PETG 240–255 °C). Takes a few minutes; stay with the printer.</p>
								<div class="flex items-center gap-2">
									<Input type="number" min="150" max="280" step="5" class="w-24" aria-label="PID target temperature" bind:value={pidTarget} onkeydown={(e) => e.key === 'Enter' && pid()} />
									<span class="text-muted-foreground text-sm">°C</span>
									<Button size="sm" onclick={pid}>Start</Button>
									<Button size="sm" variant="secondary" onclick={() => (pidOpen = false)}>Cancel</Button>
								</div>
							{/if}
						</div>
					{/if}
					{#if has('shaper')}
						<div class="flex items-center gap-3 rounded-lg border p-3"><div class="flex-1 text-sm"><div class="font-medium">Resonance test</div><div class="text-muted-foreground text-xs">Input shaper: shakes the toolhead and bed. Keep the bed clear.</div></div><Button size="sm" variant="secondary" onclick={shaper}>Start</Button></div>
					{/if}
				</Tabs.Content>

				<Tabs.Content value="log" class="pt-3">
					{#if typeof log === 'string'}
						<p class="text-muted-foreground text-sm">{log}</p>
					{:else}
						<div class="divide-y text-sm">
							{#each log as e, i (i)}
								<div class="grid grid-cols-[auto_auto_1fr_auto] items-baseline gap-3 py-2">
									<span class="text-muted-foreground text-xs">{new Date(e.time * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })}</span>
									<span class="text-xs">{e.user ?? ''}</span>
									<span>{LABEL[e.action] ?? e.action} <span class="text-muted-foreground text-xs">{paramText(e)}</span></span>
									<span class="text-xs {e.result === 'ok' ? 'text-emerald-300' : 'text-red-300'}">{e.result === 'ok' ? 'OK' : e.result}</span>
								</div>
							{/each}
						</div>
					{/if}
				</Tabs.Content>
			</Tabs.Root>
		{/if}
	</Dialog.Content>
</Dialog.Root>
