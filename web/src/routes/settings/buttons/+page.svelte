<script lang="ts">
	// Webhook and power buttons, as the current settings page. Shown with the
	// webhook_buttons feature and settings.manage; the server checks both.
	import { onDestroy, onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { ChevronRight, Plus } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import ButtonEditor from '#lib/spooler/ButtonEditor.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import type { PowerMessage } from '#lib/spooler/types.js';

	let adding = $state(false);
	let open = $state<Set<string>>(new Set());
	// Switches found by Load switches, keyed by "vendor|address". In memory only:
	// a convenience for the open editors, not state the server keeps.
	let targets = $state<Record<string, { id: string; name: string }[]>>({});
	const key = (v?: string, u?: string) => `${v ?? ''}|${(u ?? '').trim().replace(/\/+$/, '')}`;

	onMount(() => {
		live.send({ action: 'list_buttons' });
		// A save the server confirmed: the new draft goes, the saved row stays open.
		live.savedListener = (b) => {
			adding = false;
			open = new Set([...open, b.id]);
		};
	});
	// The page keeps the switch lists for every editor, whichever one asked.
	const keepTargets = (msg: PowerMessage) => {
		if (msg.type === 'power_targets') targets[key(msg.vendor, msg.base_url)] = msg.targets ?? [];
	};
	onMount(() => live.powerListeners.add(keepTargets));
	onDestroy(() => {
		live.savedListener = null;
		live.powerListeners.delete(keepTargets);
	});
	const name = (p: string | null) => (p == null ? 'global' : (live.printers[p]?.name ?? p));
</script>

<SettingsHeader title="Webhook buttons" description="Buttons that send an HTTP request or switch a plug, on a printer card or in the menu.">
	{#snippet actions()}<Button onclick={() => (adding = true)} disabled={adding}><Plus />Add button</Button>{/snippet}
</SettingsHeader>

<div class="max-w-2xl space-y-3">
	{#if adding}
		<Card.Root class="border-primary/50"><Card.Header><Card.Title class="text-base">New button</Card.Title></Card.Header>
			<Card.Content><ButtonEditor b={null} {targets} oncancel={() => (adding = false)} /></Card.Content></Card.Root>
	{/if}
	{#each live.buttons as b (b.id)}
		<Card.Root class="gap-0 py-0">
			<details class="group" open={open.has(b.id)} ontoggle={(e) => (e.currentTarget.open ? open.add(b.id) : open.delete(b.id))}>
				<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
					<div class="min-w-0 flex-1">
						<div class="font-medium">{b.label || 'New button'}</div>
						<div class="text-muted-foreground text-xs">{b.kind === 'power' ? 'power · ' : ''}{b.method || 'POST'} · {b.when === 'idle' ? 'idle only' : 'any time'} · {name(b.placement)}</div>
					</div>
					<Badge variant="secondary">{b.kind === 'power' ? 'power' : name(b.placement)}</Badge>
					<ChevronRight class="text-muted-foreground size-4 transition-transform group-open:rotate-90" />
				</summary>
				<div class="border-t px-4 py-4">{#key b.id + (b.vendor ?? '') + (b.label ?? '')}<ButtonEditor {b} {targets} />{/key}</div>
			</details>
		</Card.Root>
	{:else}
		{#if !adding}<p class="text-muted-foreground text-sm">No buttons yet.</p>{/if}
	{/each}
</div>
