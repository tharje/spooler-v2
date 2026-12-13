<script lang="ts">
	import { asset } from '$app/paths';
	import { goto } from '$app/navigation';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { CircleUser, Zap, LogOut, ChevronsUpDown } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { meItem, navItems } from './nav.svelte';
	import { signOut } from './account';

	let { onnavigate, rail = false }: { onnavigate?: () => void; rail?: boolean } = $props();
	const nav = $derived(navItems());
	const menuButtons = $derived(live.enabled('webhook_buttons') ? live.buttons.filter((b) => b.placement == null) : []);
	// The rail hides every label below lg; screen readers still hear them, and the title is the tooltip.
	const labelClass = $derived(rail ? 'sr-only lg:not-sr-only' : '');
	const itemClass = $derived(rail ? 'justify-center px-0 lg:justify-start lg:px-3' : 'px-3');
	const title = (text: string) => (rail ? text : undefined);
</script>

<div class="mb-6 flex items-center gap-2 text-lg font-semibold {rail ? 'justify-center px-0 lg:justify-start lg:px-2' : 'px-2'}">
	<img src={asset('icon.svg')} alt="" class="size-8" />
	<span class={labelClass}>Spooler</span>
</div>
<nav class="space-y-1">
	{#each nav as n (n.label)}
		<a href={n.href} onclick={onnavigate} aria-current={n.active ? 'page' : undefined}
			title={title(n.label)}
			class="flex items-center gap-3 rounded-md py-2.5 text-sm {itemClass} {n.active ? 'bg-primary/15 text-primary font-medium' : 'text-muted-foreground hover:bg-accent hover:text-foreground'}">
			<n.icon class="size-4" /><span class="flex-1 {labelClass}">{n.label}</span>
			{#if n.count}<Badge class="h-5 min-w-5 justify-center px-1.5 {rail ? 'hidden lg:inline-flex' : ''}">{n.count}</Badge>{/if}
		</a>
	{/each}
</nav>
{#if menuButtons.length}
	<div class="mt-4 space-y-1 border-t pt-4">
		{#each menuButtons as b (b.id)}
			<button class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center gap-3 rounded-md py-2.5 text-left text-sm {itemClass}" title={title(b.label)} onclick={() => live.runButton(b.id)}>
				<Zap class="size-4" /><span class="flex-1 {labelClass}">{b.label}</span>
			</button>
		{/each}
	</div>
{/if}
<div class="mt-auto pt-6">
	<DropdownMenu.Root>
		<DropdownMenu.Trigger class="text-muted-foreground hover:bg-accent hover:text-foreground flex w-full items-center gap-2 rounded-md py-2.5 text-left text-sm {itemClass}" aria-label="Account" title={title('Account')}>
			<CircleUser class="size-4" /><span class="flex-1 truncate {labelClass}">{live.user ?? '…'}</span><ChevronsUpDown class="size-3.5 opacity-60 {rail ? 'hidden lg:block' : ''}" />
		</DropdownMenu.Trigger>
		<DropdownMenu.Content side="top" align="start" class="w-52">
			<DropdownMenu.Label>Signed in as {live.user ?? '…'}</DropdownMenu.Label>
			<DropdownMenu.Separator />
			<DropdownMenu.Item onSelect={() => { onnavigate?.(); goto(meItem().href); }}><CircleUser />My page</DropdownMenu.Item>
			<DropdownMenu.Item onSelect={signOut}><LogOut />Sign out</DropdownMenu.Item>
		</DropdownMenu.Content>
	</DropdownMenu.Root>
</div>
