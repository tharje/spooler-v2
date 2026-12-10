<script lang="ts">
	// The service book, as the previous interface: one card per printer with its
	// print hours and the parts that need service soonest. A card opens that
	// printer's parts, logbook and error codes (/service/printer?id=…).
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ChevronRight, TriangleAlert } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { service } from '#lib/spooler/service.svelte.js';
	import { dueCount, printerParts } from '#lib/spooler/service.js';
	import ServicePart from '#lib/spooler/ServicePart.svelte';

	const on = $derived(live.enabled('service_log'));
	const d = $derived(service.book);
	$effect(() => {
		if (on) service.load();
	});
	const href = (id: string) => `${resolve('/service/printer')}?id=${encodeURIComponent(id)}`;
</script>

<svelte:head><title>Service · Spooler</title></svelte:head>

<h1 class="text-xl font-semibold">Service</h1>
<p class="text-muted-foreground text-sm">Parts to look after, by print hours or days, and what was done.</p>

{#if !on}
	<Card.Root class="mt-4"><Card.Content class="text-muted-foreground text-sm">The service logbook is turned off. An admin can turn it on in Settings → Features.</Card.Content></Card.Root>
{:else if !d}
	<p class="text-muted-foreground mt-4 text-sm" role="status" aria-live="polite">{service.failed ?? 'Loading…'}</p>
	{#if service.failed}<Button variant="outline" size="sm" class="mt-2" onclick={() => service.load()}>Try again</Button>{/if}
{:else if !d.printers.length}
	<Card.Root class="mt-4"><Card.Content class="text-muted-foreground text-sm">Add a printer first.</Card.Content></Card.Root>
{:else}
	{#if service.dueTotal}
		<div class="border-warning/40 bg-warning/10 text-warning mt-4 flex items-center gap-2 rounded-xl border px-4 py-2.5 text-sm font-medium" role="status">
			<TriangleAlert class="size-4 shrink-0" aria-hidden="true" />{service.dueTotal} service {service.dueTotal === 1 ? 'reminder is' : 'reminders are'} due
		</div>
	{/if}
	<div class="mt-4 grid items-start gap-3 md:grid-cols-2">
		{#each d.printers as p (p.id)}
			{@const parts = printerParts(d, p.id)}
			{@const due = dueCount(d, p.id)}
			<a href={href(p.id)} class="group focus-visible:ring-ring/50 rounded-xl outline-none focus-visible:ring-[3px]">
				<Card.Root class="group-hover:bg-accent/50 gap-3 py-4 transition-colors">
					<Card.Header class="flex flex-wrap items-center gap-2 px-4">
						<Card.Title class="flex-1 text-base font-semibold">{p.name}</Card.Title>
						{#if due}<Badge class="bg-danger/15 text-danger border-transparent"><TriangleAlert aria-hidden="true" />{due} due</Badge>{/if}
						<Badge variant="outline" class="text-muted-foreground font-normal">{p.hours} print hours</Badge>
						<ChevronRight class="text-muted-foreground size-4" aria-hidden="true" />
					</Card.Header>
					<Card.Content class="grid gap-1.5 px-4">
						{#each parts.slice(0, 4) as t (t.id)}<ServicePart part={t} compact />{/each}
						{#if parts.length > 4}<div class="text-muted-foreground text-xs">+ {parts.length - 4} more</div>{/if}
						{#if !parts.length}<div class="text-muted-foreground text-sm">No parts tracked yet. Open it to add some.</div>{/if}
					</Card.Content>
				</Card.Root>
			</a>
		{/each}
	</div>
{/if}
