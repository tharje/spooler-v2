<script lang="ts">
	import { asset } from '$app/paths';
	import { onMount } from 'svelte';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import * as Card from '$lib/components/ui/card/index.js';
	import * as Sheet from '$lib/components/ui/sheet/index.js';
	import PrinterCard from '$lib/spooler/PrinterCard.svelte';
	import SpoolPicker from '$lib/spooler/SpoolPicker.svelte';
	import ControlDialog from '$lib/spooler/ControlDialog.svelte';
	import FileBrowser from '$lib/spooler/FileBrowser.svelte';
	import PrintOptions from '$lib/spooler/PrintOptions.svelte';
	import NavContent from '$lib/spooler/NavContent.svelte';
	import Footer from '$lib/spooler/Footer.svelte';
	import AddPrinterDialog from '$lib/spooler/AddPrinterDialog.svelte';
	import ErrorCodeDialog from '$lib/spooler/ErrorCodeDialog.svelte';
	import { live } from '$lib/spooler/live.svelte';
	import { navItems, queueCounts } from '$lib/spooler/nav.svelte';
	import { isActive } from '$lib/spooler/view';
	import { Search, Plus, Printer, Inbox, Wifi, WifiOff, ListOrdered, Menu } from '@lucide/svelte';

	onMount(() => live.start());

	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const online = $derived(printers.filter((p) => p.connected).length);
	const printing = $derived(printers.filter(isActive).length);
	const q = $derived(queueCounts());
	const tabs = $derived(navItems().filter((n) => n.tab));
	let menuOpen = $state(false);
	// Adding and scanning for printers needs printers.manage, like the current frontend.
	const canManage = $derived(live.perms.includes('printers.manage'));

	const stats = $derived([
		{ icon: Printer, label: 'Printing', value: `${printing} of ${printers.length}` },
		{ icon: Wifi, label: 'Online', value: `${online} of ${printers.length}` },
		{ icon: ListOrdered, label: 'In the queue', value: `${q.waiting} ${q.waiting === 1 ? 'job' : 'jobs'}` },
		{ icon: Inbox, label: 'Inbox', value: `${q.inbox} waiting` }
	]);

	// Today's date and the time, in the browser's own language and clock (24 h or 12 h).
	let now = $state(new Date());
	onMount(() => {
		const t = setInterval(() => (now = new Date()), 10_000);
		return () => clearInterval(t);
	});
	const today = $derived(now.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' }));
	const clock = $derived(now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
	const loginUrl = import.meta.env.DEV ? 'http://localhost:8080/login' : '/login';
</script>

<div class="flex min-h-dvh">
	<!-- Wide screens: the sidebar. -->
	<aside class="bg-sidebar sticky top-0 hidden h-dvh w-60 shrink-0 flex-col overflow-y-auto border-r px-3 py-4 md:flex">
		<NavContent />
	</aside>

	<div class="flex min-w-0 flex-1 flex-col">
		<!-- Phones: a top bar with the menu, and a tab bar at the bottom. -->
		<div class="bg-background/90 sticky top-0 z-30 flex items-center gap-2 border-b px-3 py-2 backdrop-blur md:hidden">
			<Sheet.Root bind:open={menuOpen}>
				<Sheet.Trigger class="hover:bg-accent grid size-10 place-items-center rounded-md" aria-label="Menu"><Menu class="size-5" /></Sheet.Trigger>
				<Sheet.Content side="left" class="bg-sidebar flex w-72 flex-col px-3 py-4">
					<Sheet.Title class="sr-only">Menu</Sheet.Title>
					<NavContent onnavigate={() => (menuOpen = false)} />
				</Sheet.Content>
			</Sheet.Root>
			<img src={asset('icon.svg')} alt="" class="size-7" />
			<span class="font-semibold">Spooler</span>
			<div class="flex-1"></div>
			{#if !live.connected}<WifiOff class="size-4 text-amber-300" aria-label="Reconnecting" />{/if}
			{#if canManage}
				<Button variant="ghost" size="icon" aria-label="Discover" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })}><Search /></Button>
				<Button size="icon" aria-label="Add printer" onclick={() => (live.addPrinter = {})}><Plus /></Button>
			{/if}
		</div>

		<main class="flex flex-1 flex-col p-4 pb-24 md:p-6 md:pb-6">
			<header class="mb-4 flex items-center gap-3 md:mb-6">
				<div class="min-w-0">
					<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Printers</h1>
					<p class="text-muted-foreground truncate text-sm first-letter:uppercase">
						{today} · <time class="tabular-nums">{clock}</time> · {printers.length ? (online === printers.length ? 'all printers online' : `${online} of ${printers.length} online`) : live.connected ? 'no printers yet' : 'connecting…'}
					</p>
				</div>
				<div class="flex-1"></div>
				<div class="hidden items-center gap-3 md:flex">
					{#if !live.connected}
						<Badge variant="outline" class="gap-1.5 border-amber-500/40 text-amber-300"><WifiOff class="size-3.5" />Reconnecting</Badge>
					{/if}
					{#if canManage}
						<Button variant="outline" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })}><Search />{live.scanning ? 'Scanning…' : 'Discover'}</Button>
						<Button onclick={() => (live.addPrinter = {})}><Plus />Add printer</Button>
					{/if}
				</div>
			</header>

			{#if live.needsLogin}
				<Card.Root class="mb-6 border-amber-500/40">
					<Card.Content class="flex items-center gap-3">
						<span class="flex-1">You're not signed in to Spooler.</span>
						<Button href={loginUrl}>Sign in</Button>
					</Card.Content>
				</Card.Root>
			{/if}

			<div class="mb-4 grid grid-cols-2 gap-3 md:mb-6 md:gap-4 lg:grid-cols-4">
				{#each stats as s (s.label)}
					<Card.Root size="sm" class="py-3 md:py-4">
						<Card.Content class="flex flex-row items-center justify-start gap-3 text-left">
							<div class="bg-muted grid size-9 shrink-0 place-items-center rounded-lg"><s.icon class="text-muted-foreground size-4" /></div>
							<div class="min-w-0"><div class="text-muted-foreground truncate text-xs">{s.label}</div><div class="truncate font-semibold">{s.value}</div></div>
						</Card.Content>
					</Card.Root>
				{/each}
			</div>

			<!-- As many columns as fit, each card at least 340 px wide: three on a common laptop screen. -->
			<div class="grid grid-cols-[repeat(auto-fill,minmax(min(100%,340px),1fr))] gap-4">
				{#each printers as p (p.id)}<PrinterCard {p} spools={live.spools} />{/each}
			</div>

			<Footer />
		</main>

		<nav class="bg-background/95 fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden" aria-label="Main">
			{#each tabs as n (n.label)}
				<a href="#top" aria-current={n.active ? 'page' : undefined} class="relative flex flex-col items-center gap-1 py-2 text-[11px] {n.active ? 'text-primary' : 'text-muted-foreground'}">
					<n.icon class="size-5" />{n.label}
					{#if n.count}<Badge class="absolute left-1/2 top-1 ml-2 h-4 min-w-4 justify-center px-1 text-[10px]">{n.count}</Badge>{/if}
				</a>
			{/each}
		</nav>
	</div>
</div>

<SpoolPicker />
<ControlDialog />
<FileBrowser />
<PrintOptions />
<AddPrinterDialog />
<ErrorCodeDialog />
