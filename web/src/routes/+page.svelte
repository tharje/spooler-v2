<script lang="ts">
	import { onMount } from 'svelte';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import * as Card from '$lib/components/ui/card/index.js';
	import PrinterCard from '$lib/spooler/PrinterCard.svelte';
	import SpoolPicker from '$lib/spooler/SpoolPicker.svelte';
	import ControlDialog from '$lib/spooler/ControlDialog.svelte';
	import FileBrowser from '$lib/spooler/FileBrowser.svelte';
	import PrintOptions from '$lib/spooler/PrintOptions.svelte';
	import { live } from '$lib/spooler/live.svelte';
	import { isActive } from '$lib/spooler/view';
	import { Zap, LayoutGrid, ChartColumn, Disc3, Wrench, ListOrdered, Heart, Settings, Search, Plus, CircleUser, Printer, Inbox, Wifi, WifiOff } from '@lucide/svelte';

	onMount(() => live.start());

	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const online = $derived(printers.filter((p) => p.connected).length);
	const printing = $derived(printers.filter(isActive).length);
	// The same split as job_queue.py: the inbox is waiting to be sorted, the rest waits for a printer.
	const waiting = $derived(live.queue.filter((j) => ['queued', 'assigned'].includes(j.status) && !j.inbox).length);
	const inbox = $derived(live.queue.filter((j) => j.status === 'queued' && j.inbox).length);

	const nav = $derived([
		{ icon: LayoutGrid, label: 'Printers', active: true },
		{ icon: ListOrdered, label: 'Queue', count: waiting + inbox },
		{ icon: Heart, label: 'Requests' },
		{ icon: Disc3, label: 'Spools' },
		{ icon: ChartColumn, label: 'Stats' },
		{ icon: Wrench, label: 'Service' },
		{ icon: Settings, label: 'Settings' }
	]);

	const stats = $derived([
		{ icon: Printer, label: 'Printing', value: `${printing} of ${printers.length}` },
		{ icon: Wifi, label: 'Online', value: `${online} of ${printers.length}` },
		{ icon: ListOrdered, label: 'In the queue', value: `${waiting} ${waiting === 1 ? 'job' : 'jobs'}` },
		{ icon: Inbox, label: 'Inbox', value: `${inbox} waiting` }
	]);

	const today = new Date().toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' });
	const loginUrl = import.meta.env.DEV ? 'http://localhost:8080/login' : '/login';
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
		{#if live.enabled('webhook_buttons')}
			{@const menuButtons = live.buttons.filter((b) => b.placement == null)}
			{#if menuButtons.length}
				<div class="mt-4 space-y-1 border-t pt-4">
					{#each menuButtons as b (b.id)}
						<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-sm" onclick={() => live.runButton(b.id)}>
							<Zap class="size-4" /><span class="flex-1">{b.label}</span>
						</button>
					{/each}
				</div>
			{/if}
		{/if}
		<div class="text-muted-foreground mt-auto flex items-center gap-2 px-3 text-sm">
			<CircleUser class="size-4" />{live.user ?? '…'}
		</div>
	</aside>

	<main class="flex-1 p-6">
		<header class="mb-6 flex items-center gap-3">
			<div>
				<h1 class="text-2xl font-semibold tracking-tight">Printers</h1>
				<p class="text-muted-foreground text-sm first-letter:uppercase">
					{today} · {printers.length ? (online === printers.length ? 'all printers online' : `${online} of ${printers.length} online`) : 'connecting…'}
				</p>
			</div>
			<div class="flex-1"></div>
			{#if !live.connected}
				<Badge variant="outline" class="gap-1.5 border-amber-500/40 text-amber-300"><WifiOff class="size-3.5" />Reconnecting</Badge>
			{/if}
			<Button variant="outline" disabled><Search />Discover</Button>
			<Button disabled><Plus />Add printer</Button>
		</header>

		{#if live.needsLogin}
			<Card.Root class="mb-6 border-amber-500/40">
				<Card.Content class="flex items-center gap-3">
					<span class="flex-1">You're not signed in to Spooler.</span>
					<Button href={loginUrl}>Sign in</Button>
				</Card.Content>
			</Card.Root>
		{/if}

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
			{#each printers as p (p.id)}<PrinterCard {p} spools={live.spools} />{/each}
		</div>
	</main>
</div>

<SpoolPicker />
<ControlDialog />
<FileBrowser />
<PrintOptions />
