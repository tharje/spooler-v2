<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { Pause, Play, Square, Lightbulb, Power, Timer, SlidersHorizontal } from '@lucide/svelte';
	import { live } from './live.svelte';
	import type { Printer } from './types';
	import { SPEED_MODES, isPaused, isPrinting, speed } from './view';

	let { p }: { p: Printer } = $props();

	const printing = $derived(isPrinting(p));
	const paused = $derived(isPaused(p));
	const lightOn = $derived(live.lightOn(p));
	const pct = $derived(speed(p));
	// The slider has one stop per mode; a speed set elsewhere lands on the nearest one.
	const realSpeed = $derived(typeof p.status?.PrintSpeed === 'number' ? Math.round(p.status.PrintSpeed) : null);
	const speedIndex = $derived(
		SPEED_MODES.reduce((best, [value], i) => (Math.abs(value - pct) < Math.abs(SPEED_MODES[best][0] - pct) ? i : best), 0)
	);
	const webhooks = $derived(
		live.enabled('webhook_buttons') ? live.buttons.filter((b) => (b.kind ?? 'webhook') !== 'power' && b.placement === p.id) : []
	);
	// The power button stays usable while the printer is offline: switching it on is the point.
	const power = $derived(live.enabled('webhook_buttons') ? live.buttons.find((b) => b.kind === 'power' && b.placement === p.id) : undefined);
	const powerState = $derived(power ? (live.buttonStates[power.id] ?? 'unknown') : 'unknown');
	const autoOff = $derived(power ? live.autoOffStates[power.id] : undefined);
	const powerHint = $derived(
		[
			powerState === 'unknown' ? 'state unknown' : powerState,
			autoOff === 'armed' ? 'will switch off once the nozzle has cooled'
				: autoOff === 'cooling' ? 'switching off after the cooldown'
				: autoOff === 'switching_off' ? 'switching off now' : ''
		].filter(Boolean).join(' · ')
	);
	// bits-ui's Action button doesn't close the dialog by itself.
	let confirmStop = $state(false);
</script>

<div class="flex flex-wrap items-center gap-2">
	{#if power}
		<Button
			variant="outline"
			size="icon"
			class="relative size-8 rounded-lg {powerState === 'on' ? 'border-success/60 bg-success/10' : ''} {autoOff ? 'animate-pulse border-warning/70' : ''}"
			aria-label={power.label || 'Power'}
			aria-pressed={powerState === 'on' ? true : powerState === 'off' ? false : 'mixed'}
			title="{power.label || 'Power'}: {powerHint}"
			onclick={() => live.runButton(power.id, p.id)}
		>
			<Power class="size-4 {powerState === 'on' ? 'text-success' : powerState === 'off' ? 'text-muted-foreground' : ''}" />
			{#if autoOff}<Timer class="absolute -right-1.5 -top-1.5 size-3.5 rounded-full bg-warning p-0.5 text-background" />{/if}
		</Button>
	{/if}

	{#if printing}
		<Button variant="secondary" size="sm" class="rounded-lg" onclick={() => live.action(p.id, 'pause')}><Pause />Pause</Button>
	{:else if paused}
		<Button size="sm" class="rounded-lg" onclick={() => live.action(p.id, 'resume')}><Play />Resume</Button>
	{/if}

	{#if printing || paused}
		<AlertDialog.Root bind:open={confirmStop}>
			<AlertDialog.Trigger class={buttonVariants({ variant: 'destructive', size: 'sm', class: 'rounded-lg' })}><Square />Stop</AlertDialog.Trigger>
			<AlertDialog.Content>
				<AlertDialog.Header>
					<AlertDialog.Title>Stop the print on {p.name}?</AlertDialog.Title>
					<AlertDialog.Description>{p.filename || 'The current print'} is stopped. This cannot be undone.</AlertDialog.Description>
				</AlertDialog.Header>
				<AlertDialog.Footer>
					<AlertDialog.Cancel>Keep printing</AlertDialog.Cancel>
					<AlertDialog.Action class={buttonVariants({ variant: 'destructive' })} onclick={() => {
						live.action(p.id, 'stop');
						confirmStop = false;
					}}>Stop print</AlertDialog.Action>
				</AlertDialog.Footer>
			</AlertDialog.Content>
		</AlertDialog.Root>
	{/if}

	<div class="flex-1"></div>

	{#if p.supports_light !== false}
		<Button
			variant="ghost"
			size="icon"
			class="size-8 rounded-lg {lightOn ? 'bg-warning/15' : ''}"
			disabled={!p.connected}
			aria-pressed={lightOn}
			aria-label={lightOn ? 'Light on' : 'Light off'}
			title={lightOn ? 'Light on' : 'Light off'}
			onclick={() => live.action(p.id, lightOn ? 'light_off' : 'light_on')}
		>
			<Lightbulb class="size-4 {lightOn ? 'text-warning' : 'text-muted-foreground'}" />
		</Button>
	{/if}

	{#if live.controlAvailable(p)}
		<Button variant="ghost" size="icon" class="size-8 rounded-lg" disabled={!p.connected} title="Advanced control" aria-label="Advanced control" onclick={() => (live.controlFor = p.id)}>
			<SlidersHorizontal class="size-4" />
		</Button>
	{/if}
</div>

{#if webhooks.length}
	<div class="mt-2 flex flex-wrap gap-1.5">
		{#each webhooks as b (b.id)}
			<Button variant="secondary" size="sm" class="rounded-lg" title={b.confirm ? 'Asks for confirmation' : undefined} onclick={() => live.runButton(b.id, p.id)}>{b.label}</Button>
		{/each}
	</div>
{/if}

{#if printing || paused}
	<div class="mt-3">
		<div class="mb-2 flex items-baseline justify-between gap-2">
			<span class="text-muted-foreground text-xs">Speed</span>
			<span class="flex items-baseline gap-1.5 text-xs font-medium tabular-nums">
				<span>{SPEED_MODES[speedIndex][1]}</span><span class="text-muted-foreground">·</span><span>{pct}%</span>
				{#if realSpeed != null}<span class="text-muted-foreground">·</span><span>{realSpeed} mm/s</span>{/if}
			</span>
		</div>
		<Slider
			type="single"
			min={0}
			max={SPEED_MODES.length - 1}
			step={1}
			value={speedIndex}
			disabled={!p.connected}
			aria-label="Print speed"
			onValueCommit={(v: number) => live.setSpeed(p.id, SPEED_MODES[v]?.[0] ?? pct)}
		/>
		<div class="text-muted-foreground mt-1.5 flex justify-between text-3xs">
			{#each SPEED_MODES as [, label]}<span>{label}</span>{/each}
		</div>
	</div>
{/if}
