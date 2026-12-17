<script lang="ts">
	// Settings → Plugins (#144 §7, #182): every installed plugin with its state
	// and settings, and the plugin folders Spooler refused to load, with why.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { TriangleAlert } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import PluginInstall from '#lib/spooler/PluginInstall.svelte';
	import PluginSettings from '#lib/spooler/PluginSettings.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import type { PluginView, RefusedPlugin } from '#lib/spooler/plugin-ui.js';

	let plugins = $state<PluginView[] | null>(null);
	let refused = $state<RefusedPlugin[]>([]);
	let failed = $state(false);
	let uploadEnabled = $state(true);
	const canInstall = $derived(live.perms.includes('plugins.install') || !live.user);

	async function load() {
		const r = await fetch('/api/plugins').catch(() => null);
		const d = await r?.json().catch(() => null);
		if (!r?.ok || !d) return void (failed = true);
		failed = false;
		uploadEnabled = d.upload_enabled !== false;
		plugins = d.plugins ?? [];
		refused = d.refused ?? [];
	}

	onMount(load);

	async function removeRefused(r: RefusedPlugin) {
		if (!(await ask({
			title: `Remove the folder “${r.directory}”?`,
			description: 'It was refused and never loaded. Its folder and files will be deleted.',
			action: 'Remove folder', destructive: true
		}))) return;
		const res = await fetch(`/api/plugins/${encodeURIComponent(r.directory)}`, { method: 'DELETE' }).catch(() => null);
		const d = await res?.json().catch(() => null);
		if (!res?.ok) return void toast.error(String(d?.error ?? 'Could not remove the folder'));
		toast.success(`${r.directory} removed`);
		load();
	}
</script>

<SettingsHeader title="Plugins" description="What's installed, whether it runs, and its settings." />

<div class="max-w-2xl space-y-4">
	{#if canInstall}<PluginInstall enabled={uploadEnabled} oninstalled={load} />{/if}
	{#if failed}
		<p class="text-danger text-sm" role="alert">Could not load the plugins.</p>
	{:else if plugins === null}
		<p class="text-muted-foreground text-sm">Loading…</p>
	{:else if !plugins.length && !refused.length}
		<Card.Root><Card.Content><p class="text-muted-foreground text-sm">No plugins are installed. A plugin is a folder in the plugins directory; see <a class="underline" href="https://spooler-v2.github.io/guide/plugins/" target="_blank" rel="noopener">Writing a plugin</a> in the guide.</p></Card.Content></Card.Root>
	{:else}
		{#if plugins.length}
			<Card.Root class="gap-0 divide-y py-0">
				{#each plugins as _, i (plugins[i].id)}
					<PluginSettings bind:view={plugins[i]} onremoved={load} />
				{/each}
			</Card.Root>
		{/if}
		{#if refused.length}
			<section class="space-y-2">
				<h2 class="text-muted-foreground px-1 text-xs font-medium uppercase tracking-wider">Not loaded</h2>
				<Card.Root class="gap-0 divide-y py-0">
					{#each refused as r (r.directory)}
						<div class="flex items-start gap-3 px-4 py-3 text-sm">
							<TriangleAlert class="text-warning mt-0.5 size-4 shrink-0" aria-hidden="true" />
							<div class="min-w-0 flex-1"><div class="font-medium break-words">{r.directory}</div><div class="text-muted-foreground break-words">{r.error}</div></div>
							{#if canInstall}<Button size="sm" variant="secondary" onclick={() => removeRefused(r)}>Remove folder</Button>{/if}
						</div>
					{/each}
				</Card.Root>
			</section>
		{/if}
	{/if}
</div>
