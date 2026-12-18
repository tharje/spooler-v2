<script lang="ts">
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { Pause, Play, Square, Lightbulb, Power, Timer, SlidersHorizontal, Ellipsis } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { pluginIcon } from './plugin-icons';
	import type { UIComponent, UIItem } from './plugin-ui';
	import type { Printer } from './types';
	import { SPEED_MODES, effectiveSpeed, isPaused, isPrinting, speed, speedPicked } from './view';

	type CardAction = { item: UIItem; data: Extract<UIComponent, { component: 'button' }>['data'] };

	let { p }: { p: Printer } = $props();

	const pluginActions = $derived(
		pluginUi.of('printer.card.actions', p.id).flatMap((item) =>
			item.components
				.filter((c): c is Extract<UIComponent, { component: 'button' }> => c.component === 'button')
				.map((c) => ({ item, data: c.data }))
		)
	);

	const printing = $derived(isPrinting(p));
	const paused = $derived(isPaused(p));
	const lightOn = $derived(live.lightOn(p));
	const pct = $derived(speed(p));
	// The slider has one stop per mode; a speed set elsewhere lands on the nearest one and
	// keeps showing as a number, so the card never calls a 75 % speed "Balanced".
	const exact = $derived(SPEED_MODES.some(([value]) => value === pct));
	const speedIndex = $derived(
		SPEED_MODES.reduce((best, [value], i) => (Math.abs(value - pct) < Math.abs(SPEED_MODES[best][0] - pct) ? i : best), 0)
	);
	// The slider's own stop while the user moves it; the printer's reported speed wins after.
	let picked = $state<number | null>(null);
	$effect(() => {
		pct;
		picked = null;
	});
	const shownText = $derived.by(() => {
		if (picked !== null) return `${SPEED_MODES[picked][1]}, ${SPEED_MODES[picked][0]}%`;
		return exact ? `${SPEED_MODES[speedIndex][1]}, ${pct}%` : `${pct}%`;
	});
	// PrintSpeed is the last move's feed in mm/s before the speed factor; the factor scales it.
	const realSpeed = $derived(effectiveSpeed(p));
	// bits-ui touches the value on pointer-down and commits on pointer-up, so a click that does
	// not move the thumb would become a printer command. Only a stop the user actually moved to
	// is sent; a keyboard step (no pointer-down) counts as a move.
	let speedStart = $state<number | null>(null);
	let speedMoved = $state(false);
	const speedDown = () => {
		speedStart = picked ?? speedIndex;
		speedMoved = false;
	};
	const speedChange = (v: number) => {
		// A click on the thumb reports the stop it already showed: not a pick.
		if (v !== speedIndex) picked = v;
		if (speedPicked(speedStart, v)) speedMoved = true;
	};
	const pickSpeed = (v: number) => {
		const moved = speedMoved;
		speedStart = null;
		speedMoved = false;
		if (moved) live.setSpeed(p.id, SPEED_MODES[v]?.[0] ?? pct);
	};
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

{#snippet actionButton(a: CardAction)}
	{@const Icon = pluginIcon(a.data.icon)}
	{@const id = `${a.item.plugin_id}/${a.data.action}/${a.item.key}`}
	<Button variant="secondary" size="sm" class="rounded-sm" disabled={pluginUi.busy[id]}
		onclick={() => pluginUi.press(a.item, a.data.action, a.data.label, a.data.confirm)}>
		{#if Icon}<Icon aria-hidden="true" />{/if}{a.data.label}
	</Button>
{/snippet}

<div class="flex flex-wrap items-center gap-2">
	{#if power}
		<Button
			variant="outline"
			size="icon"
			class="relative size-8 rounded-sm {powerState === 'on' ? 'border-success/60 bg-success/10' : ''} {autoOff ? 'animate-pulse border-warning/70' : ''}"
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
		<Button variant="secondary" size="sm" class="rounded-sm" onclick={() => live.action(p.id, 'pause')}><Pause />Pause</Button>
	{:else if paused}
		<Button size="sm" class="rounded-sm" onclick={() => live.action(p.id, 'resume')}><Play />Resume</Button>
	{/if}

	{#if printing || paused}
		<AlertDialog.Root bind:open={confirmStop}>
			<AlertDialog.Trigger class={buttonVariants({ variant: 'destructive', size: 'sm', class: 'rounded-sm' })}><Square />Stop</AlertDialog.Trigger>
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
			class="size-8 rounded-sm {lightOn ? 'bg-warning/15' : ''}"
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
		<Button variant="ghost" size="icon" class="size-8 rounded-sm" disabled={!p.connected} title="Advanced control" aria-label="Advanced control" onclick={() => (live.controlFor = p.id)}>
			<SlidersHorizontal class="size-4" />
		</Button>
	{/if}
</div>

{#if pluginActions.length}
	<div class="mt-2">
		<div class="plugin-actions-wide flex flex-wrap items-center gap-1.5">
			{#each pluginActions as a (a.item.plugin_id + '/' + a.data.action)}
				{@render actionButton(a)}
			{/each}
		</div>
		<div class="plugin-actions-compact">
			{@render actionButton(pluginActions[0])}
			{#if pluginActions.length > 1}
				<DropdownMenu.Root>
					<DropdownMenu.Trigger>
						{#snippet child({ props })}
							<Button {...props} variant="ghost" size="icon" class="size-8 rounded-sm" aria-label="More actions" title="More actions"><Ellipsis class="size-4" /></Button>
						{/snippet}
					</DropdownMenu.Trigger>
					<DropdownMenu.Content align="end">
						{#each pluginActions.slice(1) as a (a.item.plugin_id + '/' + a.data.action)}
							{@const Icon = pluginIcon(a.data.icon)}
							{@const id = `${a.item.plugin_id}/${a.data.action}/${a.item.key}`}
							<DropdownMenu.Item disabled={pluginUi.busy[id]} onSelect={() => pluginUi.press(a.item, a.data.action, a.data.label, a.data.confirm)}>
								{#if Icon}<Icon aria-hidden="true" />{/if}{a.data.label}
							</DropdownMenu.Item>
						{/each}
					</DropdownMenu.Content>
				</DropdownMenu.Root>
			{/if}
		</div>
	</div>
{/if}

{#if webhooks.length}
	<div class="mt-2 flex flex-wrap gap-1.5">
		{#each webhooks as b (b.id)}
			<Button variant="secondary" size="sm" class="rounded-sm" title={b.confirm ? 'Asks for confirmation' : undefined} onclick={() => live.runButton(b.id, p.id)}>{b.label}</Button>
		{/each}
	</div>
{/if}

{#if printing || paused}
	<div class="mt-3">
		<div class="mb-2 flex items-baseline justify-between gap-2">
			<span class="text-muted-foreground text-xs">Speed</span>
			<span class="flex items-baseline gap-1.5 text-xs font-medium tabular-nums">
				{#if exact}<span>{SPEED_MODES[speedIndex][1]}</span><span class="text-muted-foreground">·</span>{/if}<span>{pct}%</span>
				{#if realSpeed != null}<span class="text-muted-foreground">·</span><span title="The last move's speed times the speed factor">{realSpeed} mm/s</span>{/if}
			</span>
		</div>
		<Slider
			type="single"
			min={0}
			max={SPEED_MODES.length - 1}
			step={1}
			value={speedIndex}
			disabled={!p.connected}
			label="Print speed"
			valueText={shownText}
			onpointerdown={speedDown}
			onValueChange={speedChange}
			onValueCommit={pickSpeed}
		/>
		<div class="text-muted-foreground mt-1.5 flex justify-between text-3xs">
			{#each SPEED_MODES as [, label]}<span>{label}</span>{/each}
		</div>
	</div>
{/if}

<style>
	.plugin-actions-compact {
		display: none;
		align-items: center;
		gap: 0.375rem;
	}

	/* On a phone card, one plugin action stays out and the rest sit in the "⋯" menu. */
	@container (max-width: 419px) {
		.plugin-actions-wide {
			display: none;
		}

		.plugin-actions-compact {
			display: flex;
		}
	}
</style>
