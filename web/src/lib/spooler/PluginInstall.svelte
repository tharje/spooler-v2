<script lang="ts">
	// Install or upgrade a plugin from a .zip (#324). The server stages and
	// checks the archive first; the dialog shows the manifest, requirements,
	// UI additions, permissions and the trusted-code warning before confirming.
	import { toast } from 'svelte-sonner';
	import { FileArchive, TriangleAlert, Upload } from '@lucide/svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { live } from './live.svelte';
	import { installAction, installHeading, parseInstallPreview, permissionText, uiEntryText, type InstallPreview } from './plugin-install';

	let { oninstalled, enabled = true }: { oninstalled?: () => void; enabled?: boolean } = $props();

	let fileInput = $state<HTMLInputElement | undefined>();
	let uploading = $state(false);
	let confirming = $state(false);
	let preview = $state<InstallPreview | null>(null);
	let error = $state<string | null>(null);

	async function uploadFile(file: File) {
		uploading = true;
		error = null;
		try {
			const form = new FormData();
			form.append('file', file, file.name);
			const r = await fetch('/api/plugins/install', { method: 'POST', body: form }).catch(() => null);
			const data = await r?.json().catch(() => null);
			if (!r) throw new Error('No answer from Spooler');
			if (!r.ok) throw new Error(String(data?.error ?? `Spooler answered ${r.status}`));
			const p = parseInstallPreview(data);
			if (!p) throw new Error('Spooler answered with an unexpected preview.');
			preview = p;
		} catch (e) {
			error = (e as Error).message;
			toast.error(error);
		} finally {
			uploading = false;
		}
	}

	function choose(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (file) void uploadFile(file);
	}

	async function discardToken(token: string) {
		await fetch(`/api/plugins/install/${encodeURIComponent(token)}`, { method: 'DELETE' }).catch(() => null);
	}

	async function cancel() {
		const p = preview;
		preview = null;
		if (p) await discardToken(p.token);
	}

	async function confirm() {
		const p = preview;
		if (!p) return;
		confirming = true;
		error = null;
		try {
			const r = await fetch(`/api/plugins/install/${encodeURIComponent(p.token)}`, { method: 'POST' }).catch(() => null);
			const data = await r?.json().catch(() => null);
			if (!r?.ok || data?.ok === false) throw new Error(String(data?.error ?? (r ? `Spooler answered ${r.status}` : 'No answer from Spooler')));
			preview = null;
			const past = p.reinstall ? 'reinstalled' : p.upgrade_from ? 'upgraded' : 'installed';
			toast.success(`${p.manifest.name} ${p.manifest.version} ${past}`);
			oninstalled?.();
		} catch (e) {
			preview = null;
			error = (e as Error).message;
			toast.error(error);
			oninstalled?.();
		} finally {
			confirming = false;
		}
	}

	const printerName = (id: string) => live.printers[id]?.name ?? id;
</script>

<Card.Root>
	<Card.Content class="flex flex-wrap items-center gap-3">
		<div class="min-w-0 flex-1">
			<div class="font-medium">Install from .zip</div>
			{#if enabled}
				<p class="text-muted-foreground text-xs">Upload a plugin’s .zip to see its name, version and what it asks for before installing. No restart needed.</p>
				{#if error}<p class="text-danger mt-1 text-xs break-words" role="alert">{error}</p>{/if}
			{:else}
				<p class="text-muted-foreground text-xs">Plugin uploads are turned off on this server. Set <code>SPOOLER_PLUGIN_UPLOAD=1</code> with login on to install or upgrade plugins from here.</p>
			{/if}
		</div>
		{#if enabled}
			<input bind:this={fileInput} class="sr-only" type="file" accept=".zip,application/zip" aria-label="Plugin .zip file" onchange={choose} />
			<Button variant="secondary" disabled={uploading} onclick={() => fileInput?.click()}>
				<Upload />{uploading ? 'Checking…' : 'Choose .zip'}
			</Button>
		{/if}
	</Card.Content>
</Card.Root>

<Dialog.Root open={!!preview} onOpenChange={(open) => !open && !confirming && void cancel()}>
	<Dialog.Content class="sm:max-w-lg">
		{#if preview}
			<Dialog.Header>
				<Dialog.Title>{installHeading(preview)}</Dialog.Title>
				<Dialog.Description>
					<span class="break-all">{preview.manifest.id}</span> · version {preview.manifest.version} · API {preview.manifest.api_version}
				</Dialog.Description>
			</Dialog.Header>

			<div class="max-h-[60vh] space-y-4 overflow-y-auto text-sm">
				<div class="border-destructive/40 bg-destructive/10 text-destructive flex items-start gap-2 rounded-md border p-3 text-xs">
					<TriangleAlert class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
					<p>This plugin runs Python code on the server with the same access as Spooler. Only install plugins you trust.</p>
				</div>
				{#if preview.downgrade}
					<p class="text-warning border-warning/40 bg-warning/10 rounded-md border p-2.5 text-xs">You are installing an older version than {preview.upgrade_from}. Its data may not work with the older code.</p>
				{:else if preview.reinstall}
					<p class="text-warning border-warning/40 bg-warning/10 rounded-md border p-2.5 text-xs">Version {preview.manifest.version} is already installed; this replaces it with the uploaded copy.</p>
				{/if}

				{#if preview.asks.capabilities.length}
					<section class="space-y-1.5">
						<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Capabilities it needs</h3>
						<ul class="space-y-1">
							{#each preview.asks.capabilities as cap (cap)}
								<li><code class="bg-muted rounded px-1 py-0.5 text-xs">{cap}</code></li>
							{/each}
						</ul>
						{#if preview.asks.activation.unsupported.length}
							<ul class="text-warning space-y-0.5 text-xs">
								{#each preview.asks.activation.unsupported as u (u.printer_id)}
									<li>{printerName(u.printer_id)} lacks {u.missing.join(', ')}; the plugin won’t run fully on that printer.</li>
								{/each}
							</ul>
						{:else if preview.asks.activation.none}
							<p class="text-muted-foreground text-xs">No printer is known to support this capability yet.</p>
						{/if}
					</section>
				{/if}

				{#if preview.asks.plugin_requires.length}
					<section class="space-y-1.5">
						<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Plugins it requires</h3>
						<p>{preview.asks.plugin_requires.join(', ')}</p>
					</section>
				{/if}

				<section class="space-y-1.5">
					<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">What it adds</h3>
					{#if preview.asks.ui.length}
						<ul class="list-disc space-y-1 pl-4">
							{#each preview.asks.ui as entry, i (i)}
								<li>{uiEntryText(entry)}</li>
							{/each}
						</ul>
					{/if}
					<p class="text-muted-foreground text-xs">While it runs, it can also add live items to printer cards and print pages.</p>
				</section>

				{#if preview.asks.permissions.length}
					<section class="space-y-1.5">
						<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Permissions it asks for</h3>
						<ul class="list-disc space-y-1 pl-4">
							{#each preview.asks.permissions as permission, i (permission)}
								<li>{permissionText(permission)}</li>
							{/each}
						</ul>
					</section>
				{/if}
			</div>

			<Dialog.Footer>
				<Button variant="secondary" disabled={confirming} onclick={cancel}>Cancel</Button>
				<Button disabled={confirming} onclick={confirm}>
					<FileArchive />{confirming ? 'Installing…' : installAction(preview)}
				</Button>
			</Dialog.Footer>
		{/if}
	</Dialog.Content>
</Dialog.Root>
