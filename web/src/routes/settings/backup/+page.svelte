<script lang="ts">
	// Backup, as the previous settings page: download
	// one, restore from a file, and the automatic backups with their interval.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { toast } from 'svelte-sonner';
	import { Download, Upload, TriangleAlert, LoaderCircle } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { ask } from '#lib/spooler/confirm.svelte.js';

	let secrets = $state(false);
	let pluginSecrets = $state(true);
	let files = $state(false);
	const downloadUrl = $derived(() => {
		const q = new URLSearchParams();
		if (secrets) q.set('include_secrets', '1');
		q.set('include_plugin_secrets', pluginSecrets ? '1' : '0');
		if (files) q.set('include_files', '1');
		return `/api/backup?${q}`;
	});

	let restoreFile = $state<File | null>(null);
	let restoring = $state(false);
	async function restore() {
		if (!restoreFile) return toast.error('Choose a backup file first');
		if (!(await ask({ title: 'Restore from this backup?', description: 'This overwrites current printers, history and settings with the contents of this backup, and restarts Spooler.', action: 'Restore', destructive: true }))) return;
		restoring = true;
		const r = await fetch('/api/restore', { method: 'POST', body: restoreFile }).catch((e) => e as Error);
		if (r instanceof Error) {
			restoring = false;
			return toast.error('Restore failed: ' + r.message);
		}
		const d = await r.json().catch(() => ({}));
		if (!r.ok) {
			restoring = false;
			return toast.error(d.error || 'Restore failed');
		}
		toast(d.message || 'Restored — reloading…');
		setTimeout(() => location.reload(), 4000);
	}

	type Auto = { name: string; modified: number; size: number };
	let autos = $state<Auto[] | null>(null);
	let autoError = $state(false);
	let interval = $state('1');
	onMount(async () => {
		const [b, i] = await Promise.all([fetch('/api/backups').catch(() => null), fetch('/api/integrations').catch(() => null)]);
		if (b?.ok) autos = await b.json();
		else autoError = true;
		if (i?.ok) {
			const f = ((await i.json()).fields as { key: string; value?: number }[]).find((x) => x.key === 'backup.interval_days');
			interval = String(f?.value ?? 1);
		}
	});
	async function saveInterval() {
		const days = parseInt(interval, 10);
		if (isNaN(days) || days < 0) return toast.error('Enter a number of days (0 or more)');
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values: { 'backup.interval_days': days } }) }).catch(() => null);
		if (!r?.ok) return toast.error((await r?.json().catch(() => ({})))?.error || 'Could not save interval');
		toast(days === 0 ? 'Automatic backups disabled' : `Interval set to ${days} day(s)`);
	}
</script>

<SettingsHeader title="Backup" description="Download, restore, and the automatic backups." />

<div class="max-w-2xl space-y-4">
	<Card.Root>
		<Card.Header>
			<Card.Title class="text-base">Download backup</Card.Title>
			<Card.Description>Printers, history, spool links, users, settings, notifications, plugin data and secrets, the print queue's jobs and print requests.</Card.Description>
		</Card.Header>
		<Card.Content class="space-y-3">
			<label class="flex items-start gap-3 text-sm"><Checkbox class="mt-0.5" bind:checked={secrets} /><span>Include secrets (printer access codes) — off by default; without them, codes must be re-entered after restoring</span></label>
			<label class="flex items-start gap-3 text-sm"><Checkbox class="mt-0.5" bind:checked={pluginSecrets} /><span>Include plugin secrets — on by default so a same-machine restore works; without them the key is left out and every plugin secret must be entered again</span></label>
			<label class="flex items-start gap-3 text-sm"><Checkbox class="mt-0.5" bind:checked={files} /><span>Include files — the queue's g-code files and previews, files sent with print requests and pictures of finished prints. Can make the backup large. Automatic backups leave them out.</span></label>
			<Button class="self-start" href={downloadUrl()} download data-sveltekit-reload><Download />Download backup</Button>
		</Card.Content>
	</Card.Root>

	<Card.Root>
		<Card.Header>
			<Card.Title class="text-base">Restore from file</Card.Title>
			<Card.Description class="flex gap-2 text-warning"><TriangleAlert class="mt-0.5 size-4 shrink-0" />This overwrites current printers, history and settings. A safety copy of the current state is taken automatically first. Spooler restarts immediately after.</Card.Description>
		</Card.Header>
		<Card.Content class="flex flex-row flex-wrap items-center justify-start gap-3">
			<Input type="file" accept=".zip" class="max-w-xs" aria-label="Backup file" onchange={(e) => (restoreFile = e.currentTarget.files?.[0] ?? null)} />
			<Button variant="destructive" disabled={!restoreFile || restoring} onclick={restore}>
				{#if restoring}<LoaderCircle class="animate-spin" />Restoring…{:else}<Upload />Restore{/if}
			</Button>
		</Card.Content>
	</Card.Root>

	<Card.Root>
		<Card.Header>
			<Card.Title class="text-base">Automatic backups</Card.Title>
			<Card.Description>Also always taken before version upgrades. Last 7 are kept.</Card.Description>
		</Card.Header>
		<Card.Content class="space-y-4">
			<div class="flex flex-wrap items-end justify-start gap-3">
				<div class="space-y-1.5"><Label for="bk-days">Interval (days, 0 to disable)</Label><Input id="bk-days" type="number" min="0" step="1" class="w-24" bind:value={interval} /></div>
				<Button variant="secondary" onclick={saveInterval}>Save interval</Button>
			</div>
			{#if autoError}
				<p class="text-muted-foreground text-sm">Could not load backups.</p>
			{:else if autos === null}
				<p class="text-muted-foreground text-sm">Loading…</p>
			{:else if !autos.length}
				<p class="text-muted-foreground text-sm">No automatic backups yet.</p>
			{:else}
				<div class="divide-y rounded-lg border">
					{#each autos as b (b.name)}
						<div class="flex items-center gap-3 px-3 py-2 text-sm">
							<span class="flex-1">{new Date(b.modified * 1000).toLocaleString()} · {(b.size / 1024).toFixed(0)} KB</span>
							<Button size="sm" variant="secondary" href={`/api/backups/${encodeURIComponent(b.name)}`} data-sveltekit-reload>Download</Button>
						</div>
					{/each}
				</div>
			{/if}
		</Card.Content>
	</Card.Root>
</div>
