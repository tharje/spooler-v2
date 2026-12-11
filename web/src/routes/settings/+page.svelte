<script lang="ts">
	// Settings: the menu of the current frontend's settings page. The pages move
	// over one by one; until then an item opens the current Spooler's settings.
	import * as Card from '#lib/components/ui/card/index.js';
	import { Sun, ChevronRight, KeyRound, Users, Printer, Zap, Bell, Archive, Plug, Code, ToggleLeft } from '@lucide/svelte';
	import { resolve } from '$app/paths';
	import { live } from '#lib/spooler/live.svelte.js';
	import { canOpenSettings } from '#lib/spooler/settings-access.js';
	import { theme, type ThemeMode } from '#lib/spooler/theme.svelte.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';

	const OLD = '/#settings';
	const groups = $derived([
		{ title: 'Account & access', items: [
			{ icon: KeyRound, label: 'Change password', href: resolve('/settings/password'), done: true },
			...(canOpenSettings('/settings/users', live.perms) ? [{ icon: Users, label: 'Users and roles', href: resolve('/settings/users'), done: true }] : [])
		] },
		{ title: 'Printers & alerts', items: [
			{ icon: Printer, label: 'Printers', href: resolve('/settings/printers'), done: true },
			...(live.enabled('webhook_buttons') && live.perms.includes('settings.manage') ? [{ icon: Zap, label: 'Webhook buttons', href: resolve('/settings/buttons'), done: true }] : []),
			...(live.enabled('notifications') ? [{ icon: Bell, label: 'Notifications', href: resolve('/settings/notifications'), done: true }] : [])
		] },
		{ title: 'System', items: [
			...(live.enabled('backup') && canOpenSettings('/settings/backup', live.perms) ? [{ icon: Archive, label: 'Backup', href: resolve('/settings/backup'), done: true }] : []),
			...(canOpenSettings('/settings/integrations', live.perms) ? [{ icon: Plug, label: 'Services and data', href: resolve('/settings/integrations'), done: true }] : []),
			...(canOpenSettings('/settings/api', live.perms) ? [{ icon: Code, label: 'API access', href: resolve('/settings/api'), done: true }] : []),
			{ icon: ToggleLeft, label: 'Features', href: resolve('/settings/features'), done: true }
		] }
	]);
</script>

<svelte:head><title>Settings – Spooler</title></svelte:head>

<header class="mb-4 md:mb-6">
	<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Settings</h1>
	<p class="text-muted-foreground text-sm">Pages marked “current page” still open in the current Spooler page while they move to the new one.</p>
</header>

<div class="max-w-2xl space-y-6">
	{#each groups as g (g.title)}
		<section class="space-y-2">
			<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">{g.title}</h2>
			<Card.Root class="gap-0 divide-y py-0">
				{#each g.items as it (it.label)}
					<a href={it.href} data-sveltekit-reload={"done" in it ? undefined : ""} class="hover:bg-accent flex items-center gap-3 px-4 py-3 text-sm first:rounded-t-xl last:rounded-b-xl">
						<it.icon class="text-muted-foreground size-4" /><span class="flex-1">{it.label}</span>{#if !("done" in it)}<span class="text-muted-foreground text-xs">current page</span>{/if}<ChevronRight class="text-muted-foreground size-4" />
					</a>
				{/each}
			</Card.Root>
		</section>
	{/each}
	<section class="space-y-2">
		<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">Appearance</h2>
		<Card.Root class="gap-0 py-0">
			<div class="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
				<Sun class="text-muted-foreground size-4" /><span class="flex-1">Theme</span>
				<Tabs.Root value={theme.mode} onValueChange={(v) => theme.set(v as ThemeMode)}>
					<Tabs.List aria-label="Theme">
						<Tabs.Trigger value="system">System</Tabs.Trigger>
						<Tabs.Trigger value="light">Light</Tabs.Trigger>
						<Tabs.Trigger value="dark">Dark</Tabs.Trigger>
					</Tabs.List>
				</Tabs.Root>
			</div>
		</Card.Root>
	</section>
</div>
