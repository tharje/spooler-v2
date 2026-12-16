<script lang="ts">
	// A plugin's own page (nav.page, #182): its menu entry and what it shows now.
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import PluginItem from '#lib/spooler/PluginItem.svelte';
	import { pluginUi } from '#lib/spooler/plugin-ui.svelte.js';
	import { pluginOfPage } from '#lib/spooler/plugin-slots.js';

	const id = $derived(pluginOfPage(page.url) ?? '');
	const item = $derived(pluginUi.of('nav.page').find((p) => p.plugin_id === id));
</script>

<svelte:head><title>{item?.label ?? 'Plugin'} – Spooler</title></svelte:head>

{#if !pluginUi.loaded}
	<!-- the plugin items are on their way -->
{:else if item}
	<header class="mb-4 md:mb-6">
		<h1 class="text-xl font-semibold tracking-tight md:text-2xl">{item.label ?? item.plugin_id}</h1>
	</header>
	<Card.Root class="max-w-3xl">
		<Card.Content>
			{#if item.components.length}
				<PluginItem {item} />
			{:else}
				<p class="text-muted-foreground text-sm">Nothing to show yet.</p>
			{/if}
		</Card.Content>
	</Card.Root>
{:else}
	<div class="mx-auto max-w-md space-y-3 py-16 text-center" role="status">
		<h1 class="text-lg font-semibold">This plugin page isn't available</h1>
		<p class="text-muted-foreground text-sm">The plugin is not running, or you don't have access to it.</p>
		<a href={resolve('/')} class="text-sm underline underline-offset-4">Back to the printers</a>
	</div>
{/if}
