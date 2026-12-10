<script lang="ts">
	// Spools of one kind as one stack, like the groups in renderSpoolPanel()
	// (the previous interface): colour, brand and name, material, how many reels,
	// which printers, what is left; it opens to the reels, each removable.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { ChevronRight } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { colourHex, groupRank, groupTotals, pct, remaining, spoolSlot, spoolTag, total, type SpoolGroup } from './spools';

	let { group: g, open = $bindable(false), onremove }: { group: SpoolGroup; open?: boolean; onremove: (id: number) => void } = $props();

	const first = $derived(g.spools[0]);
	const t = $derived(groupTotals(g));
	const rank = $derived(groupRank(g));
	const where = (s: (typeof g.spools)[number]) => spoolSlot(s, live.trayMap, live.printers);
	const printers = $derived([...new Set(g.spools.map(where).filter(Boolean).map((w) => w!.split(' · ')[0]))]);
	// The bar in the theme's roles: low is a warning, empty is wrong.
	const BAR: Record<string, string> = { empty: '[&>[data-slot=progress-indicator]]:bg-danger', low: '[&>[data-slot=progress-indicator]]:bg-warning' };
	const groupBar = $derived(rank === 0 ? BAR.empty : rank === 1 ? BAR.low : '');
</script>

<Collapsible.Root bind:open>
	<Card.Root size="sm" class="gap-0 overflow-hidden py-0">
		<Collapsible.Trigger class="grid w-full grid-cols-[2rem_1fr_auto_1rem] items-center gap-3 px-4 pt-3 pb-2.5 text-left" aria-label="{g.label}, {g.spools.length} reels">
			<span class="swatch size-7" style:--swatch={colourHex(first)}></span>
			<span class="min-w-0">
				<span class="block truncate font-semibold">{first.filament?.vendor?.name || 'Unknown brand'} <span class="text-muted-foreground font-normal">·</span> {first.filament?.name || '—'}</span>
				<span class="mt-1 flex flex-wrap items-center gap-1.5 text-xs">
					<Badge variant="outline">{first.filament?.material || '?'}</Badge>
					<span class="text-muted-foreground">{g.spools.length} {g.spools.length === 1 ? 'reel' : 'reels'}</span>
					{#each printers as p (p)}<Badge class="bg-info/15 text-info">{p}</Badge>{/each}
				</span>
			</span>
			<span class="text-right font-semibold tabular-nums">
				{t.remaining} g
				{#if rank === 0}<Badge class="bg-danger/15 text-danger ml-1">Empty</Badge>
				{:else if rank === 1}<Badge class="bg-warning/15 text-warning ml-1">Low</Badge>
				{:else}<span class="text-muted-foreground block text-xs font-normal">{t.pct}% left</span>{/if}
			</span>
			<ChevronRight class="text-muted-foreground size-4 transition-transform {open ? 'rotate-90' : ''}" />
		</Collapsible.Trigger>
		<Progress value={t.pct} max={100} class="mx-4 mb-3 h-1 w-auto {groupBar}" aria-label="{t.pct}% left" />
		<Collapsible.Content>
			<div class="bg-muted/30 border-t">
				{#each g.spools as s (s.id)}
					{@const tag = spoolTag(s)}
					{@const at = where(s)}
					<div class="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 border-b px-4 py-2.5 last:border-b-0 sm:pl-15">
						<div class="flex flex-wrap items-center gap-2 text-sm">
							<span class="text-muted-foreground">#{s.id}</span>
							<b class="tabular-nums">{remaining(s)} g</b><span class="text-muted-foreground text-xs">/ {total(s)} g</span>
							{#if tag === 'empty'}<Badge class="bg-danger/15 text-danger">Empty</Badge>{:else if tag === 'low'}<Badge class="bg-warning/15 text-warning">Low</Badge>{/if}
							{#if at}<Badge class="bg-info/15 text-info">{at}</Badge>{:else}<span class="text-muted-foreground text-xs">In stock</span>{/if}
						</div>
						<Button size="sm" variant="ghost" onclick={() => onremove(s.id)}>Remove</Button>
						<Progress value={pct(s)} max={100} class="col-span-2 h-1 {tag ? BAR[tag] : ''}" aria-label="{pct(s)}% left" />
					</div>
				{/each}
			</div>
		</Collapsible.Content>
	</Card.Root>
</Collapsible.Root>
