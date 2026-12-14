<script lang="ts">
	import './layout.css';
	import { asset } from '$app/paths';
	import { onMount } from 'svelte';
	import { registration } from '#lib/spooler/push.js';
	import { page } from '$app/state';
	import { Toaster } from '#lib/components/ui/sonner/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import ConfirmHost from '#lib/spooler/ConfirmHost.svelte';
	import ImageViewer from '#lib/spooler/ImageViewer.svelte';
	import NavContent from '#lib/spooler/NavContent.svelte';
	import Footer from '#lib/spooler/Footer.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { navItems } from '#lib/spooler/nav.svelte.js';
	import { requests } from '#lib/spooler/requests.svelte.js';
	import { Menu, WifiOff } from '@lucide/svelte';
	import type { LayoutProps } from './$types';

	let { children }: LayoutProps = $props();

	// The sign-in page stands alone: no menu, and no connection to Spooler until signed in.
	const signIn = $derived(/\/login\/?$/.test(page.url.pathname));

	// One connection to Spooler for every page.
	onMount(() => {
		if (!signIn) live.start();
		// Chrome installs the app only with a service worker; it also shows push notifications.
		registration();
	});

	// The menu counts new print requests for whoever handles them.
	$effect(() => {
		if (requests.allowed) requests.load();
	});

	const tabs = $derived(navItems().filter((n) => n.tab));
	let menuOpen = $state(false);
</script>

<Toaster position="bottom-center" richColors />
<ConfirmHost />
<ImageViewer />

{#if signIn}
	{@render children()}
{:else}
<div class="flex min-h-dvh">
	<!-- Tablets: a 72 px icon rail. Wide screens: the full sidebar with labels. -->
	<aside class="bg-sidebar sticky top-0 hidden h-dvh w-[72px] shrink-0 flex-col overflow-y-auto border-r px-2 py-4 md:flex lg:w-60 lg:px-3">
		<NavContent rail />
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
			{#if !live.connected}<WifiOff class="size-4 text-warning" aria-label="Reconnecting" />{/if}
		</div>

		<main class="flex flex-1 flex-col p-4 pb-24 md:p-6 md:pb-6">
			{@render children()}
			<Footer />
		</main>

		<nav class="bg-background/95 fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t pb-[env(safe-area-inset-bottom)] backdrop-blur md:hidden" aria-label="Main">
			{#each tabs as n (n.label)}
				<a href={n.href} aria-current={n.active ? 'page' : undefined}
					class="relative flex flex-col items-center gap-1 py-2 text-2xs {n.active ? 'text-primary' : 'text-muted-foreground'}">
					<n.icon class="size-5" />{n.label}
					{#if n.count}<Badge class="absolute left-1/2 top-1 ml-2 h-4 min-w-4 justify-center px-1 py-0 text-3xs leading-none">{n.count}</Badge>{/if}
				</a>
			{/each}
		</nav>
	</div>
</div>
{/if}
