<script lang="ts">
	// One part in the service book, counting down to its next service: full on
	// the printer's page (with Reset and Remove), compact on the overview. The
	// state is in words as well as colour: "Due" with an icon, or what is left.
	import { Button } from '$lib/components/ui/button/index.js';
	import { Progress } from '$lib/components/ui/progress/index.js';
	import { Cog, Droplet, Ellipsis, Pipette, RotateCcw, Ruler, Sparkles, Trash2, TriangleAlert, Wrench } from '@lucide/svelte';
	import { everyText, kindLabel, partLeft, partStatus, partTone, urgent, type Part } from './service';

	let { part, compact = false, onreset, onremove }: { part: Part; compact?: boolean; onreset?: () => void; onremove?: () => void } = $props();

	const ICON = { lubrication: Droplet, nozzle: Pipette, belt: Cog, cleaning: Sparkles, calibration: Ruler, part_replaced: Wrench, other: Ellipsis };
	const TEXT = { success: 'text-success', warning: 'text-warning', danger: 'text-danger' };
	const FILL = { success: '*:bg-success', warning: '*:bg-warning', danger: '*:bg-danger' };

	const left = $derived(partLeft(part));
	const tone = $derived(partTone(part));
	const Icon = $derived(ICON[(part.kind ?? 'other') as keyof typeof ICON] ?? Ellipsis);
</script>

{#if compact}
	<div class="grid grid-cols-[minmax(0,1fr)_5rem_2.75rem] items-center gap-2.5 text-sm sm:grid-cols-[minmax(0,1fr)_6rem_2.75rem]">
		<span class="truncate" title={part.name}>{part.name}</span>
		<Progress value={left} class="h-1.5 {FILL[tone]}" aria-label="{part.name}: {left}% left" />
		<span class="text-right text-xs font-semibold tabular-nums {TEXT[tone]}">{part.due ? 'Due' : `${left}%`}</span>
	</div>
{:else}
	<div class="flex flex-wrap items-start gap-x-3 gap-y-2 py-3 first:pt-0 last:pb-0 sm:flex-nowrap">
		<span class="bg-muted text-muted-foreground grid size-8 shrink-0 place-items-center rounded-lg" title={kindLabel(part.kind)}>
			<Icon class="size-4" aria-hidden="true" />
		</span>
		<div class="min-w-0 flex-1 basis-[calc(100%-2.75rem)] sm:basis-auto">
			<div class="flex items-baseline justify-between gap-2">
				<span class="min-w-0 font-semibold">{part.name}</span>
				<span class="flex shrink-0 items-center gap-1 text-xs font-semibold {TEXT[tone]}">
					{#if part.due}<TriangleAlert class="size-3" aria-hidden="true" />{/if}{partStatus(part)}
				</span>
			</div>
			<Progress value={left} class="mt-1.5 h-2 {FILL[tone]}" aria-label="{part.name}: {left}% left" />
			<div class="text-muted-foreground mt-1 text-xs">{left}% left · {everyText(part)}{part.last_done ? ` · last ${part.last_done}` : ''}</div>
		</div>
		{#if onreset || onremove}
			<div class="ml-11 flex items-center gap-1 sm:ml-0">
				{#if onreset}
					<Button size="sm" variant={urgent(part) ? 'default' : 'outline'} title="Serviced: start the countdown again" onclick={onreset}><RotateCcw />Reset</Button>
				{/if}
				{#if onremove}
					<Button size="icon" variant="ghost" class="text-muted-foreground size-8" aria-label="Remove {part.name}" title="Remove this part" onclick={onremove}><Trash2 /></Button>
				{/if}
			</div>
		{/if}
	</div>
{/if}
