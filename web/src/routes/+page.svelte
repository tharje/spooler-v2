<script lang="ts">
	import { Button } from '$lib/components/ui/button/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import * as Card from '$lib/components/ui/card/index.js';
	import PrinterCard from '$lib/spooler/PrinterCard.svelte';
	import { LayoutGrid, ChartColumn, Disc3, Wrench, ListOrdered, Heart, Settings, Search, Plus, CircleUser, Printer, Package, Inbox } from '@lucide/svelte';

	const nav = [
		{ icon: LayoutGrid, label: 'Printers', active: true },
		{ icon: ListOrdered, label: 'Queue', count: 5 },
		{ icon: Heart, label: 'Requests', count: 2 },
		{ icon: Disc3, label: 'Spools' },
		{ icon: ChartColumn, label: 'Stats' },
		{ icon: Wrench, label: 'Service' },
		{ icon: Settings, label: 'Settings' }
	];

	const printers = [
		{ name: 'CC1', meta: 'Centauri Carbon · fw V1.4.49', cam: '/cc1.jpg', file: 'drill-guide-hinge-v2.gcode', pct: 41, layer: '98 / 238', elapsed: '22:34', remaining: '32:05', done: '10:31', filament: '10.6 / 25.6 g', pause: 'Pause at layer 181 · ~18:47',
		  slots: [{ n: 1, material: 'PETG', grams: 650, pct: 65, color: '#3f3f46', name: 'Elegoo PETG Rapid Black', active: true }],
		  temps: [{ label: 'Nozzle', now: 240, target: '240°C', tone: 'text-primary' }, { label: 'Bed', now: 70, target: '70°C', tone: 'text-amber-300' }, { label: 'Chamber', now: 34, target: '—', tone: 'text-sky-300' }] },
		{ name: 'CC2', meta: 'Centauri Carbon 2 · fw V1.1.25', cam: '/cc2.jpg', file: 'spice-drawer-1-1.gcode', pct: 62, layer: '112 / 180', elapsed: '42:47', remaining: '25:57', done: '10:25', filament: '22.5 / 36.2 g',
		  slots: [
			{ n: 1, material: 'PETG', grams: 580, pct: 58, color: '#52525b', name: 'Elegoo PETG Rapid Black', active: true },
			{ n: 2, material: 'PLA', grams: 820, pct: 82, color: '#f4f4f5', name: 'Elegoo PLA White' },
			{ n: 3, material: 'PLA', grams: 390, pct: 39, color: '#ef4444', name: 'Elegoo PLA Red' },
			{ n: 4, material: 'PLA', grams: 910, pct: 91, color: '#a1a1aa', name: 'eSun PLA+ Grey' } ],
		  temps: [{ label: 'Nozzle', now: 245, target: '245°C', tone: 'text-primary' }, { label: 'Bed', now: 70, target: '70°C', tone: 'text-amber-300' }, { label: 'Chamber', now: 34, target: '—', tone: 'text-sky-300' }] }
	];

	const stats = [
		{ icon: Printer, label: 'Printing', value: '2 of 2' },
		{ icon: ListOrdered, label: 'In the queue', value: '5 jobs · ~6 h' },
		{ icon: Inbox, label: 'Inbox', value: '2 requests' },
		{ icon: Package, label: 'Filament today', value: '142 g' }
	];
</script>

<div class="flex min-h-screen">
	<aside class="bg-sidebar flex w-60 shrink-0 flex-col border-r px-3 py-4">
		<div class="mb-6 flex items-center gap-2 px-2 text-lg font-semibold">
			<img src="/icon.svg" alt="Spooler" class="size-8" />
			Spooler
		</div>
		<nav class="space-y-1">
			{#each nav as n}
				<a href="#top" class="flex items-center gap-3 rounded-md px-3 py-2 text-sm {n.active ? 'bg-primary/15 text-primary font-medium' : 'text-muted-foreground hover:bg-accent hover:text-foreground'}">
					<n.icon class="size-4" /><span class="flex-1">{n.label}</span>
					{#if n.count}<Badge class="h-5 min-w-5 justify-center px-1.5">{n.count}</Badge>{/if}
				</a>
			{/each}
		</nav>
		<div class="text-muted-foreground mt-auto flex items-center gap-2 px-3 text-sm"><CircleUser class="size-4" />Polly</div>
	</aside>

	<main class="flex-1 p-6">
		<header class="mb-6 flex items-center gap-3">
			<div>
				<h1 class="text-2xl font-semibold tracking-tight">Printers</h1>
				<p class="text-muted-foreground text-sm">Monday 7 December · all printers online</p>
			</div>
			<div class="flex-1"></div>
			<Button variant="outline"><Search />Discover</Button>
			<Button><Plus />Add printer</Button>
		</header>

		<div class="mb-6 grid grid-cols-4 gap-4">
			{#each stats as s}
				<Card.Root size="sm" class="py-4">
					<Card.Content class="flex flex-row items-center justify-start gap-3 text-left">
						<div class="bg-muted grid size-9 place-items-center rounded-lg"><s.icon class="text-muted-foreground size-4" /></div>
						<div><div class="text-muted-foreground text-xs">{s.label}</div><div class="font-semibold">{s.value}</div></div>
					</Card.Content>
				</Card.Root>
			{/each}
		</div>

		<div class="grid grid-cols-2 gap-6">
			{#each printers as p (p.name)}<PrinterCard {p} />{/each}
		</div>
	</main>
</div>
