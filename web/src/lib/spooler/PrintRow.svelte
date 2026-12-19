<script lang="ts">
	// One print in the Stats page's list: its picture, name, reference and
	// project, when and where, and how it ended. The whole row opens the print.
	import { resolve } from '$app/paths';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { duration } from './view';
	import ProjectChip from './ProjectChip.svelte';
	import ResultBadge from './ResultBadge.svelte';
	import { endStateOf, layerText, num, type HistoryEntry } from './stats';

	let { e, pictures }: { e: HistoryEntry; pictures: boolean } = $props();

	const meta = $derived(
		[
			(e.timestamp || '').replace('T', ' ').slice(0, 16),
			e.printer_name || 'Printer',
			e.owner,
			e.via ? `via ${e.via}` : null,
			duration(e.print_time_s),
			`${num(e.filament_g, 1)} g`,
			layerText(e) && `${layerText(e)} layers`
		].filter(Boolean).join(' · ')
	);
</script>

<a href="{resolve('/stats/print')}?id={encodeURIComponent(e.id)}"
	class="bg-card hover:bg-accent focus-visible:ring-ring/50 flex items-center gap-3 rounded-xl border p-3 outline-none focus-visible:ring-3">
	{#if pictures && e.snapshot}
		<img src="/api/snapshot/{encodeURIComponent(e.id)}" alt="" loading="lazy" class="size-13 shrink-0 rounded-lg border object-cover" />
	{:else}
		<span class="text-muted-foreground grid size-13 shrink-0 place-items-center rounded-lg border" aria-hidden="true">—</span>
	{/if}
	<span class="min-w-0 flex-1">
		<span class="flex flex-wrap items-center gap-1.5 font-semibold">
			<span class="min-w-0 truncate">{e.filename || 'Unnamed print'}</span>
			{#if e.reference}<Badge variant="outline" class="text-muted-foreground">#{e.reference}</Badge>{/if}
			{#if e.project}<ProjectChip name={e.project} />{/if}
		</span>
		<span class="text-muted-foreground block text-xs">{meta}</span>
	</span>
	<span class="sm:hidden"><ResultBadge state={endStateOf(e)} compact /></span>
	<span class="hidden sm:inline-flex"><ResultBadge state={endStateOf(e)} /></span>
</a>
