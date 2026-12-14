<script lang="ts">
	// The spools in Spoolman, as the previous interface: what is left of each kind,
	// which printer it is on, the deductions still waiting for Spoolman, and
	// adding or removing a spool.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Toggle } from '#lib/components/ui/toggle/index.js';
	import { toast } from 'svelte-sonner';
	import { ExternalLink, Plus, Search } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import LedgerCard from '#lib/spooler/LedgerCard.svelte';
	import SpoolGroup from '#lib/spooler/SpoolGroup.svelte';
	import AddSpoolDialog from '#lib/spooler/AddSpoolDialog.svelte';
	import { lowCount, spoolGroups, spoolMatches, spoolName } from '#lib/spooler/spools.js';
	import { spoolsUi as ui } from '#lib/spooler/spools-ui.svelte.js';

	let spoolmanUrl = $state<string | null>(null);
	let adding = $state(false);

	onMount(async () => {
		live.loadSpools();
		live.loadLedger();
		const r = await fetch('/api/auth-status').catch(() => null);
		if (r?.ok) spoolmanUrl = (await r.json()).spoolman_url ?? null;
	});

	const spools = $derived(live.spools.filter((s) => !s.archived));
	const materials = $derived([...new Set(spools.map((s) => s.filament?.material).filter(Boolean) as string[])].sort());
	const lows = $derived(lowCount(spools));
	const groups = $derived(spoolGroups(spools.filter((s) => spoolMatches(s, ui))));

	// Removing a spool also tidies up its filament, and the brand when nothing else uses it.
	async function remove(id: number) {
		const s = live.spools.find((x) => x.id === id);
		if (!(await ask({ title: 'Remove this spool?', description: s ? `#${id} ${spoolName(s)} is deleted from Spoolman.` : undefined, action: 'Remove', destructive: true }))) return;
		const api = '/api/spoolman/api/v1';
		try {
			const r = await fetch(`${api}/spool/${id}`, { method: 'DELETE' });
			if (!r.ok) throw new Error(`HTTP ${r.status}`);
			const filamentId = (s?.filament as { id?: number } | undefined)?.id;
			const vendorId = (s?.filament?.vendor as { id?: number } | undefined)?.id;
			if (filamentId) await fetch(`${api}/filament/${filamentId}`, { method: 'DELETE' }).catch(() => null); // shared: fine if it fails
			if (vendorId) {
				const left = await fetch(`${api}/filament?vendor_id=${vendorId}`).catch(() => null);
				if (left?.ok && (await left.json()).length === 0) await fetch(`${api}/vendor/${vendorId}`, { method: 'DELETE' }).catch(() => null);
			}
			toast('Spool removed');
		} catch (e) {
			toast.error(`Could not remove the spool: ${(e as Error).message}`);
		}
		live.loadSpools();
	}
</script>

<svelte:head><title>Spools – Spooler</title></svelte:head>

<header class="mb-4 flex flex-wrap items-start gap-2 md:mb-6">
	<div class="min-w-52 flex-1">
		<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Spools</h1>
		<p class="text-muted-foreground text-sm">Your filament in Spoolman: what is left, and which printer it is on.</p>
	</div>
	{#if spoolmanUrl}<Button variant="outline" href={spoolmanUrl} target="_blank" rel="noopener" title="Open Spoolman's own page">Spoolman<ExternalLink /></Button>{/if}
	{#if live.enabled('spoolman')}<Button onclick={() => (adding = true)}><Plus />Add spool</Button>{/if}
</header>

{#if !live.enabled('spoolman')}
	<Card.Root size="sm" class="text-muted-foreground px-4 py-3 text-sm">
		<p>Spoolman is turned off. An admin can turn it on under <a class="text-foreground underline-offset-2 hover:underline" href={resolve('/settings/features')}>Settings → Features</a>.</p>
	</Card.Root>
{:else}
	<LedgerCard />

	{#if spools.length >= 2}
		<div class="mb-2.5 flex flex-wrap gap-2">
			<div class="relative min-w-48 flex-1">
				<Search class="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2" />
				<Input type="search" class="pl-8" placeholder="Search brand, colour, printer…" aria-label="Search spools" bind:value={ui.q} />
			</div>
			<Select.Root type="single" bind:value={ui.material}>
				<Select.Trigger aria-label="Material">{ui.material || 'All materials'}</Select.Trigger>
				<Select.Content><Select.Item value="">All materials</Select.Item>{#each materials as m (m)}<Select.Item value={m}>{m}</Select.Item>{/each}</Select.Content>
			</Select.Root>
			<Toggle variant="outline" bind:pressed={ui.low} disabled={!lows} aria-label="Only low or empty spools">Low / empty{lows ? ` (${lows})` : ''}</Toggle>
		</div>
	{/if}

	{#if !spools.length}
		<Card.Root class="items-center px-4 py-10 text-center">
			<p class="font-medium">No spools yet</p>
			<p class="text-muted-foreground text-sm">Add your first spool, or scan its barcode.</p>
			<Button onclick={() => (adding = true)}><Plus />Add spool</Button>
		</Card.Root>
	{:else}
		<p class="text-muted-foreground mx-0.5 mb-2 text-xs">{spools.length} {spools.length === 1 ? 'spool' : 'spools'} · {groups.length} {groups.length === 1 ? 'type' : 'types'}</p>
		<!-- as wide as a printer card on the Printers page; a row opened to show its reels grows alone -->
		<div class="grid grid-cols-[repeat(auto-fill,minmax(min(100%,340px),1fr))] items-start gap-2">
			{#each groups as g (g.key)}
				<SpoolGroup group={g} bind:open={() => ui.open.has(g.key), (v) => (v ? ui.open.add(g.key) : ui.open.delete(g.key))} onremove={remove} />
			{:else}
				<Card.Root size="sm" class="text-muted-foreground py-6 text-center text-sm">No spools match.</Card.Root>
			{/each}
		</div>
	{/if}
{/if}

<AddSpoolDialog bind:open={adding} />
