<script lang="ts">
	// Filament deductions Spoolman hasn't taken (yet), like renderLedger() in
	// the previous interface: Spooler writes every deduction to a ledger before
	// sending it, and this lets you retry or discard what is stuck. What
	// Spoolman already has is done and isn't listed.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import { ledgerStatusText, spoolName, type LedgerItem } from './spools';

	const shown = $derived(live.ledger.filter((e) => e.status !== 'sent'));
	const unsent = $derived(shown.filter((e) => ['pending', 'sending', 'failed'].includes(e.status)));
	const grams = (e: LedgerItem) => (e.grams ?? 0).toFixed(1);
	const spoolText = (e: LedgerItem) => {
		if (e.spool_id == null) return 'unknown spool';
		const s = live.spools.find((x) => x.id === e.spool_id);
		return s ? spoolName(s) : `spool #${e.spool_id}`;
	};
	const when = (e: LedgerItem) => (e.created_at ? new Date(e.created_at * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }) : '');

	async function act(e: LedgerItem, action: 'retry' | 'discard') {
		if (action === 'discard' && e.status !== 'discarded') {
			const ok = await ask({ title: `Discard ${grams(e)} g?`, description: `From ${spoolText(e)}. Spoolman will NOT be told about this filament.`, action: 'Discard', destructive: true });
			if (!ok) return;
		}
		const r = await fetch(`/api/spoolman-ledger/${encodeURIComponent(e.id ?? '')}${action === 'retry' ? '/retry' : ''}`, { method: action === 'retry' ? 'POST' : 'DELETE' }).catch(() => null);
		if (!r?.ok) toast.error(((await r?.json().catch(() => ({})))?.error as string) || 'Could not do that');
		else toast(action === 'retry' ? 'Trying again' : 'Done');
		live.loadLedger();
	}
</script>

{#if shown.length}
	<Card.Root size="sm" class="border-warning/40 bg-warning/5 mb-4 gap-0 px-4 py-3">
		<strong class="text-sm">
			{unsent.length ? `${unsent.length} filament deduction${unsent.length === 1 ? '' : 's'} not yet in Spoolman` : 'Recent filament that was not deducted'}
		</strong>
		{#each shown as e (e.id)}
			<div class="mt-2.5 flex flex-wrap items-start gap-3 border-t pt-2.5">
				<div class="grid min-w-52 flex-1 gap-0.5 text-sm">
					<span>{grams(e)} g from {spoolText(e)}</span>
					<span class="text-muted-foreground text-xs">{[e.printer_name || 'Printer', e.filename, when(e)].filter(Boolean).join(' · ')}</span>
					<span class="text-xs">{ledgerStatusText(e, live.serverNow())}</span>
					{#if e.status === 'failed' && e.last_error}<span class="text-danger text-xs">{e.last_error}</span>{/if}
					{#if e.note}<span class="text-muted-foreground text-xs">{e.note}</span>{/if}
				</div>
				<div class="flex gap-1.5">
					{#if e.status === 'pending' || e.status === 'failed'}
						<Button size="sm" variant="secondary" onclick={() => act(e, 'retry')}>Try again now</Button>
						<Button size="sm" variant="outline" onclick={() => act(e, 'discard')}>Discard</Button>
					{:else if e.status === 'discarded'}
						<Button size="sm" variant="secondary" onclick={() => act(e, 'discard')}>Dismiss</Button>
					{/if}
				</div>
			</div>
		{/each}
	</Card.Root>
{/if}
