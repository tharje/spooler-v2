<script lang="ts">
	// A card of labelled horizontal bars, each the share of the largest value:
	// filament by material, or by printer. The value is always written out too.
	import * as Card from '#lib/components/ui/card/index.js';
	import type { BarRow } from './stats';

	let { title, rows }: { title: string; rows: BarRow[] } = $props();

	const max = $derived(Math.max(1, ...rows.map((r) => r.value)));
</script>

<Card.Root class="gap-3">
	<Card.Header><Card.Title>{title}</Card.Title></Card.Header>
	<Card.Content>
		{#if rows.length}
			<ul class="grid gap-3">
				{#each rows as r (r.label)}
					<li>
						<div class="flex justify-between gap-2 text-sm"><span class="min-w-0 truncate">{r.label}</span><strong class="tabular-nums">{r.text}</strong></div>
						<div class="bg-muted mt-1 h-2 overflow-hidden rounded-full" aria-hidden="true">
							<div class="bar-fill bg-primary h-full rounded-full" style:--fill="{Math.max(2, (r.value / max) * 100)}%"></div>
						</div>
						{#if r.sub}<div class="text-muted-foreground mt-0.5 text-xs">{r.sub}</div>{/if}
					</li>
				{/each}
			</ul>
		{:else}
			<p class="text-muted-foreground text-sm">Nothing yet</p>
		{/if}
	</Card.Content>
</Card.Root>
