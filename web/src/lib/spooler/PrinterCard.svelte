<script lang="ts">
	import * as Card from '$lib/components/ui/card/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Progress } from '$lib/components/ui/progress/index.js';
	import { Separator } from '$lib/components/ui/separator/index.js';
	import Reel from './Reel.svelte';
	import { Pause, Square, Lightbulb, SlidersHorizontal, FolderOpen, Clock, Layers, Timer } from '@lucide/svelte';

	type Slot = { n: number; material: string; grams: number; pct: number; color: string; name: string; active?: boolean };
	let { p }: { p: { name: string; meta: string; cam: string; file: string; pct: number; layer: string; elapsed: string; remaining: string; done: string; filament: string; pause?: string; slots: Slot[]; temps: { label: string; now: number; target: string; tone: string }[] } } = $props();
</script>

<Card.Root class="gap-0 py-0">
	<Card.Header class="flex flex-row items-center gap-3 py-4">
		<span class="relative flex size-2.5">
			<span class="absolute inline-flex size-full animate-ping rounded-full bg-sky-400 opacity-60"></span>
			<span class="relative inline-flex size-2.5 rounded-full bg-sky-400"></span>
		</span>
		<div class="flex-1">
			<Card.Title class="text-base">{p.name}</Card.Title>
			<Card.Description class="text-xs">{p.meta}</Card.Description>
		</div>
		<Badge variant="secondary" class="bg-sky-500/15 text-sky-300">Printing</Badge>
		<Button variant="ghost" size="icon" class="size-8"><FolderOpen class="size-4" /></Button>
	</Card.Header>

	<div class="relative aspect-video overflow-hidden bg-black">
		<img src={p.cam} alt="" class="size-full object-cover" />
		<Badge class="absolute left-3 top-3 bg-black/60 text-white backdrop-blur">● Live</Badge>
	</div>

	<Card.Content class="space-y-3 py-4">
		<div class="flex items-baseline justify-between">
			<span class="truncate font-medium">{p.file}</span>
			<span class="text-primary text-lg font-semibold tabular-nums">{p.pct}%</span>
		</div>
		<Progress value={p.pct} class="h-2" />
		<div class="text-muted-foreground grid grid-cols-3 gap-2 text-xs">
			<span class="flex items-center gap-1.5"><Timer class="size-3.5" />{p.elapsed}</span>
			<span class="flex items-center justify-center gap-1.5"><Layers class="size-3.5" />{p.layer}</span>
			<span class="flex items-center justify-end gap-1.5"><Clock class="size-3.5" />{p.remaining}</span>
		</div>
		<div class="flex flex-wrap gap-2 text-xs">
			<Badge variant="outline">Done ~{p.done}</Badge>
			<Badge variant="outline">{p.filament}</Badge>
			{#if p.pause}<Badge variant="outline" class="border-amber-500/40 text-amber-300">{p.pause}</Badge>{/if}
		</div>
	</Card.Content>

	<Separator />

	<Card.Content class="py-4">
		<div class="text-muted-foreground mb-2 text-[11px] font-medium uppercase tracking-wider">
			{p.slots.length > 1 ? `Canvas · ${p.slots.length} slots` : 'Spool'}
		</div>
		<div class="grid gap-2" style="grid-template-columns: repeat({Math.min(p.slots.length, 4)}, minmax(0, 1fr))">
			{#each p.slots as s (s.n)}
				{#if p.slots.length > 1}
					<div class="flex flex-col items-center gap-1.5 rounded-lg border p-3 text-center {s.active ? 'border-primary/60 bg-primary/10' : ''}">
						<Reel pct={s.pct} color={s.color} label={String(s.n)} size={48} />
						<div class="text-xs font-semibold">{s.material} · {s.grams} g</div>
						<div class="text-muted-foreground w-full truncate text-[11px]">{s.name}</div>
					</div>
				{:else}
				<div class="flex items-center gap-2.5 rounded-lg border p-2.5 {s.active ? 'border-primary/60 bg-primary/10' : ''}">
					<Reel pct={s.pct} color={s.color} label={String(s.n)} />
					<div class="min-w-0 text-xs leading-tight">
						<div class="font-semibold">{s.material} · {s.grams} g</div>
						<div class="text-muted-foreground truncate">{s.name}</div>
					</div>
				</div>
				{/if}
			{/each}
		</div>
	</Card.Content>

	<Separator />

	<div class="grid grid-cols-3 divide-x">
		{#each p.temps as t}
			<div class="px-5 py-3">
				<div class="text-muted-foreground text-[11px] font-medium uppercase tracking-wider">{t.label}</div>
				<div class="text-2xl font-semibold tabular-nums {t.tone}">{t.now}<span class="text-sm">°C</span></div>
				<div class="text-muted-foreground text-xs">Target {t.target}</div>
			</div>
		{/each}
	</div>

	<Separator />

	<Card.Footer class="gap-2 py-3">
		<Button variant="secondary" size="sm"><Pause />Pause</Button>
		<Button variant="destructive" size="sm"><Square />Stop</Button>
		<div class="flex-1"></div>
		<Button variant="outline" size="icon" class="size-8"><Lightbulb class="size-4 text-amber-300" /></Button>
		<Button variant="outline" size="icon" class="size-8"><SlidersHorizontal class="size-4" /></Button>
	</Card.Footer>
</Card.Root>
