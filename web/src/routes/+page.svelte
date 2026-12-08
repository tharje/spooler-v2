<script lang="ts">
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import * as Card from '$lib/components/ui/card/index.js';
	import PrinterCard from '$lib/spooler/PrinterCard.svelte';
	import SpoolPicker from '$lib/spooler/SpoolPicker.svelte';
	import ControlDialog from '$lib/spooler/ControlDialog.svelte';
	import FileBrowser from '$lib/spooler/FileBrowser.svelte';
	import PrintOptions from '$lib/spooler/PrintOptions.svelte';
	import AddPrinterDialog from '$lib/spooler/AddPrinterDialog.svelte';
	import ErrorCodeDialog from '$lib/spooler/ErrorCodeDialog.svelte';
	import { live } from '$lib/spooler/live.svelte';
	import { queueCounts } from '$lib/spooler/nav.svelte';
	import { isActive } from '$lib/spooler/view';
	import { Search, Plus, Printer, Inbox, Wifi, WifiOff, ListOrdered } from '@lucide/svelte';

	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const online = $derived(printers.filter((p) => p.connected).length);
	const printing = $derived(printers.filter(isActive).length);
	const q = $derived(queueCounts());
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
	const loginUrl = `${resolve('/login')}?next=${encodeURIComponent(resolve('/'))}`;
</script>

<header class="mb-4 flex items-center gap-3 md:mb-6">
				<div class="min-w-0">
					<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Printers</h1>
					<p class="text-muted-foreground truncate text-sm first-letter:uppercase">
						{today} · <time class="tabular-nums">{clock}</time> · {printers.length ? (online === printers.length ? 'all printers online' : `${online} of ${printers.length} online`) : live.connected ? 'no printers yet' : 'connecting…'}
					</p>
				</div>
				<div class="flex-1"></div>
				<div class="flex items-center gap-2 md:gap-3">
					{#if !live.connected}
						<Badge variant="outline" class="hidden gap-1.5 border-warning/40 text-warning md:flex"><WifiOff class="size-3.5" />Reconnecting</Badge>
					{/if}
					{#if canManage}
						<Button variant="outline" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })} aria-label="Discover"><Search /><span class="hidden sm:inline">{live.scanning ? 'Scanning…' : 'Discover'}</span></Button>
						<Button onclick={() => (live.addPrinter = {})} aria-label="Add printer"><Plus /><span class="hidden sm:inline">Add printer</span></Button>
					{/if}
				</div>
			</header>

			{#if live.needsLogin}
				<Card.Root class="mb-6 border-warning/40">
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


<SpoolPicker />
<ControlDialog />
<FileBrowser />
<PrintOptions />
<AddPrinterDialog />
<ErrorCodeDialog />
