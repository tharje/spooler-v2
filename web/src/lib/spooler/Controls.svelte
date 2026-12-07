<script lang="ts">
	import * as AlertDialog from '$lib/components/ui/alert-dialog/index.js';
	import { Button, buttonVariants } from '$lib/components/ui/button/index.js';
	import { Pause, Play, Square, Lightbulb } from '@lucide/svelte';
	import { live } from './live.svelte';
	import type { Printer } from './types';
	import { SPEED_MODES, isPaused, isPrinting, speed } from './view';

	let { p }: { p: Printer } = $props();

	const printing = $derived(isPrinting(p));
	const paused = $derived(isPaused(p));
	const lightOn = $derived(live.lightOn(p));
	const pct = $derived(speed(p));
	// bits-ui's Action button doesn't close the dialog by itself.
	let confirmStop = $state(false);
</script>

<div class="flex flex-wrap items-center gap-2">
	{#if printing}
		<Button variant="secondary" size="sm" onclick={() => live.action(p.id, 'pause')}><Pause />Pause</Button>
	{:else if paused}
		<Button size="sm" onclick={() => live.action(p.id, 'resume')}><Play />Resume</Button>
	{/if}

	{#if printing || paused}
		<AlertDialog.Root bind:open={confirmStop}>
			<AlertDialog.Trigger class={buttonVariants({ variant: 'destructive', size: 'sm' })}><Square />Stop</AlertDialog.Trigger>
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
			variant="outline"
			size="icon"
			class="size-8 {lightOn ? 'border-amber-400/60 bg-amber-400/15' : ''}"
			disabled={!p.connected}
			aria-pressed={lightOn}
			aria-label={lightOn ? 'Light on' : 'Light off'}
			title={lightOn ? 'Light on' : 'Light off'}
			onclick={() => live.action(p.id, lightOn ? 'light_off' : 'light_on')}
		>
			<Lightbulb class="size-4 {lightOn ? 'text-amber-300' : 'text-muted-foreground'}" />
		</Button>
	{/if}
</div>

{#if printing || paused}
	<div class="mt-3 flex items-center gap-3">
		<span class="text-muted-foreground w-24 shrink-0 text-xs">Speed: {pct}%</span>
		<div class="flex flex-wrap gap-1.5">
			{#each SPEED_MODES as [value, label]}
				<Button size="sm" variant={pct === value ? 'default' : 'secondary'} onclick={() => live.setSpeed(p.id, value)}>{label}</Button>
			{/each}
		</div>
	</div>
{/if}
