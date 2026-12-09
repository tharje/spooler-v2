<script lang="ts">
	import { asset } from '$app/paths';
	import { goto } from '$app/navigation';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { CircleUser, Zap, LogOut, ChevronsUpDown } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { meItem, navItems } from './nav.svelte';
	import { signOut } from './account';

	let { onnavigate }: { onnavigate?: () => void } = $props();
	const nav = $derived(navItems());
	const menuButtons = $derived(live.enabled('webhook_buttons') ? live.buttons.filter((b) => b.placement == null) : []);


</script>

<div class="mb-6 flex items-center gap-2 px-2 text-lg font-semibold">
	<img src={asset('icon.svg')} alt="" class="size-8" />
	Spooler
</div>
<nav class="space-y-1">
	{#each nav as n (n.label)}
		<a href={n.href} onclick={onnavigate} aria-current={n.active ? 'page' : undefined} data-sveltekit-reload={n.old ? '' : undefined}
			title={n.old ? 'Opens in the current Spooler page (not in the new one yet)' : undefined}
			class="flex items-center gap-3 rounded-md px-3 py-2.5 text-sm {n.active ? 'bg-primary/15 text-primary font-medium' : 'text-muted-foreground hover:bg-accent hover:text-foreground'}">
			<n.icon class="size-4" /><span class="flex-1">{n.label}</span>
			{#if n.count}<Badge class="h-5 min-w-5 justify-center px-1.5">{n.count}</Badge>{/if}
		</a>
	{/each}
</nav>
{#if menuButtons.length}
	<div class="mt-4 space-y-1 border-t pt-4">
		{#each menuButtons as b (b.id)}
			<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left text-sm" onclick={() => live.runButton(b.id)}>
				<Zap class="size-4" /><span class="flex-1">{b.label}</span>
			</button>
		{/each}
	</div>
{/if}
<div class="mt-auto pt-6">
	<DropdownMenu.Root>
		<DropdownMenu.Trigger class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center gap-2 rounded-md px-3 py-2.5 text-left text-sm" aria-label="Account">
			<CircleUser class="size-4" /><span class="flex-1 truncate">{live.user ?? '…'}</span><ChevronsUpDown class="size-3.5 opacity-60" />
		</DropdownMenu.Trigger>
		<DropdownMenu.Content side="top" align="start" class="w-52">
			<DropdownMenu.Label>Signed in as {live.user ?? '…'}</DropdownMenu.Label>
			<DropdownMenu.Separator />
			<DropdownMenu.Item onSelect={() => { onnavigate?.(); goto(meItem().href); }}><CircleUser />My page</DropdownMenu.Item>
			<DropdownMenu.Item onSelect={signOut}><LogOut />Sign out</DropdownMenu.Item>
		</DropdownMenu.Content>
	</DropdownMenu.Root>
</div>
