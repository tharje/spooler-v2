<script lang="ts">
	// Filament deductions Spoolman hasn't taken (yet), like renderLedger() in
	// the previous interface: Spooler writes every deduction to a ledger before
	// sending it, and this lets you retry or discard what is stuck. What
	// Spoolman already has is done and isn't listed, unless a corrected link
	// asks you to check it there (#142).
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import { discardWarns, ledgerShown, ledgerStatusText, spoolName, type LedgerItem } from './spools';

	const groups = $derived(ledgerShown(live.ledger));
	const shown = $derived(groups.flatMap((g) => g.items));
	const unsent = $derived(shown.filter((e) => ['pending', 'sending', 'failed'].includes(e.status)));
	const checks = $derived(shown.filter((e) => e.check).length);
	const grams = (e: LedgerItem) => (e.grams ?? 0).toFixed(1);
	const spoolText = (e: LedgerItem) => {
		if (e.spool_id == null) return 'unknown spool';
		const s = live.spools.find((x) => x.id === e.spool_id);
		return s ? spoolName(s) : `spool #${e.spool_id}`;
	};
	const when = (e: LedgerItem) => (e.created_at ? new Date(e.created_at * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }) : '');

	async function act(e: LedgerItem, action: 'retry' | 'discard') {
		if (action === 'discard' && discardWarns(e)) {
			const ok = await ask({ title: `Discard ${grams(e)} g?`, description: `From ${spoolText(e)}. Spoolman will NOT be told about this filament.`, action: 'Discard', destructive: true });
			if (!ok) return;
		}
		const r = await fetch(`/api/spoolman-ledger/${encodeURIComponent(e.id ?? '')}${action === 'retry' ? '/retry' : ''}`, { method: action === 'retry' ? 'POST' : 'DELETE' }).catch(() => null);
		if (!r?.ok) toast.error(((await r?.json().catch(() => ({})))?.error as string) || 'Could not do that');
		else toast(action === 'retry' ? 'Trying again' : e.check && e.status === 'sent' ? 'Check cleared' : 'Done');
		live.loadLedger();
	}
</script>

{#snippet row(e: LedgerItem, title: string)}
	<div class="mt-2.5 flex flex-wrap items-start gap-3 border-t pt-2.5">
		<div class="grid min-w-52 flex-1 gap-0.5 text-sm">
			<span>{title}</span>
			<span class="text-muted-foreground text-xs">{[e.printer_name || 'Printer', e.filename, when(e)].filter(Boolean).join(' · ')}</span>
			<span class="text-xs">{ledgerStatusText(e, live.serverNow())}</span>
			{#if e.status === 'failed' && e.last_error}<span class="text-danger text-xs">{e.last_error}</span>{/if}
			{#if e.check}<span class="text-warning text-xs">{e.check}</span>{/if}
			{#if e.note}<span class="text-muted-foreground text-xs">{e.note}</span>{/if}
		</div>
		<div class="flex gap-1.5">
			{#if e.status === 'pending' || e.status === 'failed'}
				<Button size="sm" variant="secondary" onclick={() => act(e, 'retry')}>Try again now</Button>
				<Button size="sm" variant="outline" onclick={() => act(e, 'discard')}>Discard</Button>
			{:else if e.status === 'discarded'}
				<Button size="sm" variant="secondary" onclick={() => act(e, 'discard')}>Dismiss</Button>
			{:else if e.check}
				<Button size="sm" variant="secondary" onclick={() => act(e, 'discard')}>Done in Spoolman</Button>
			{/if}
		</div>
	</div>
{/snippet}

{#if shown.length}
	<Card.Root size="sm" class="border-warning/40 bg-warning/5 mb-4 gap-0 px-4 py-3">
		<strong class="text-sm">
			{unsent.length
				? `${unsent.length} filament deduction${unsent.length === 1 ? '' : 's'} not yet in Spoolman`
				: checks
					? `${checks} deduction${checks === 1 ? '' : 's'} to check in Spoolman`
					: 'Recent filament that was not deducted'}
		</strong>
		{#each groups as g (g.key)}
			{#if g.items.length === 1}
				{@render row(g.items[0], `${grams(g.items[0])} g from ${spoolText(g.items[0])}`)}
			{:else}
				<Collapsible.Root class="mt-2.5 border-t pt-2.5 text-sm">
					<Collapsible.Trigger class="w-full cursor-pointer text-left">
						{g.grams.toFixed(1)} g from {spoolText(g.items[0])}
						<span class="text-muted-foreground text-xs">· in {g.items.length} parts, deducted while it printed</span>
					</Collapsible.Trigger>
					<Collapsible.Content>
						{#each g.items as e (e.id)}
							{@render row(e, `${e.part ? `Part ${e.part}` : 'The rest at the end'}: ${grams(e)} g`)}
						{/each}
					</Collapsible.Content>
				</Collapsible.Root>
			{/if}
		{/each}
	</Card.Root>
{/if}
