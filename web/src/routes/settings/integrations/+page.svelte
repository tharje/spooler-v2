<script lang="ts">
	// Services and data, as the previous settings page:
	// MQTT, Spoolman (with the filament catalogue), the slicer, Obico and the
	// picture collection, where each value comes from, Test connection, Save,
	// and the server setup that only .env can change.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronRight, LoaderCircle } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { loadFilamentMeta } from '#lib/spooler/filament-meta.js';

	type Field = { key: string; label: string; type: string; value?: string | number | boolean; set?: boolean; locked?: boolean; source?: 'env' | 'ui' | 'default' };
	type Test = { ok: boolean; message: string } | null;

	const GROUPS = [
		{ title: 'MQTT', prefix: 'mqtt.', test: null,
			help: 'Publishes your printers to your own MQTT broker (mqtt:// for plain connections, mqtts:// for TLS — for example mqtts://mosquitto:8883) — status, temperatures, progress, filament and the snapshot camera, readable by any MQTT consumer. The camera takes a picture on every status change (rapid bursts coalesce into one picture), refreshes at a configurable cadence while a print is running, and rests between prints. Home Assistant discovery is optional (toggle below); notifications can also ride this connection (Notifications → MQTT).' },
		{ title: 'Spoolman', prefix: 'spoolman.', test: 'spoolman', help: '' },
		{ title: 'Slicer', prefix: 'slicer.', test: null, help: '' },
		{ title: 'Spaghetti detection (Obico)', prefix: 'spaghetti.', test: 'spaghetti',
			help: "Run Obico's ML API as its own container, give its address here, and the address Spooler has as seen from that container (for example http://spooler:8080 in the same Docker network). Then turn on Spaghetti detection under Features and 'Possible print failure' under Notifications." },
		{ title: 'Picture collection', prefix: 'dataset.', test: null,
			help: "Saves camera pictures during prints to a folder you choose. Spooler's developer is considering building a print-failure (spaghetti) detector made specifically for Elegoo Centauri printers, and these pictures could help train it. Nothing is ever sent automatically: the pictures stay on your own machine, and you decide whether to share some. If you would like to, open an issue on Spooler's GitHub page and we will work out how. Turn it on under Features. While a print runs, each printer card gets two buttons (Looks OK / Failing now) to mark what you see; marked pictures are the most useful. In Docker, choose a folder that is mounted from the host (for example add - /home/you/print-dataset:/dataset under volumes and enter /dataset here), otherwise the pictures are lost when the container is rebuilt." }
	];
	const SOURCE: Record<string, string> = { env: 'from environment variable', ui: 'custom', default: 'default' };

	let fields = $state<Field[]>([]);
	let tests = $state<Record<string, Test>>({});
	let server = $state<Record<string, string | number | boolean>>({});
	let draft = $state<Record<string, string | number | boolean>>({});
	let loaded = $state(false);
	let saving = $state(false);
	let testing = $state<string | null>(null);

	// keep: what has been typed survives a reload (after Remove), instead of resetting to the saved values.
	function apply(fs: Field[], keep = false) {
		fields = fs;
		const saved = Object.fromEntries(fs.map((f) => [f.key, f.type === 'secret' ? '' : (f.value ?? (f.type === 'bool' ? false : ''))]));
		draft = keep ? { ...saved, ...draft } : saved;
	}
	async function load() {
		const r = await fetch('/api/integrations').catch(() => null);
		if (!r?.ok) return toast.error('Could not load the settings');
		const d = await r.json();
		apply(d.fields);
		tests = d.tests ?? {};
		server = d.server_settings ?? {};
		loaded = true;
	}

	// The Spoolman filament catalogue: a brand's filament types from SpoolmanDB.
	let brands = $state<string[] | null>(null);
	let brand = $state('');
	let importing = $state(false);
	onMount(load);
	// The features arrive after the page does, and with Spoolman off the catalogue answers 403.
	let catalogueAsked = false;
	$effect(() => {
		if (!live.spoolmanOn()) {
			if (live.features.spoolman) brands = []; // known to be off: no catalogue, say so instead of "Loading"
			return;
		}
		if (catalogueAsked) return;
		catalogueAsked = true;
		loadFilamentMeta(true).then((d) => {
			brands = d?.brands ?? [];
			brand = brands.find((b) => b.toLowerCase() === 'elegoo') ?? brands[0] ?? '';
		});
	});
	async function importBrand() {
		if (!brand) return toast.error('Pick a brand first');
		importing = true;
		try {
			const r = await fetch('/api/import-filaments', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ brand }) }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return toast.error('Import failed: ' + (d?.error || r?.status || 'no answer'));
			if (d.created > 0) toast(`Imported ${d.created} ${brand} filaments into Spoolman`, { description: 'You can now create spools from these in Spoolman, or when adding a spool here.' });
			else toast(`All ${d.total} ${brand} filaments are already in Spoolman (${d.skipped} skipped)`);
		} finally {
			importing = false;
		}
	}

	async function test(key: string) {
		testing = key;
		const r = await fetch(`/api/integrations/${encodeURIComponent(key)}/test`, { method: 'POST' }).catch((e) => e as Error);
		tests[key] = r instanceof Error ? { ok: false, message: r.message } : await r.json().catch(() => ({ ok: false, message: 'No answer' }));
		testing = null;
	}
	async function clear(key: string) {
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ clear: [key] }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not clear field');
		apply(d.fields, true);
		draft[key] = '';
		toast('Cleared');
	}
	async function save() {
		saving = true;
		// Every field on the page; a blank secret means "unchanged" on the server.
		const values = Object.fromEntries(fields.filter((f) => GROUPS.some((g) => f.key.startsWith(g.prefix)) && !f.locked).map((f) => [f.key, draft[f.key]]));
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		saving = false;
		if (!r?.ok) return toast.error(d?.error || 'Could not save');
		toast('Saved');
		load();
	}
</script>

<SettingsHeader title="Services and data" description="Spoolman, MQTT, the slicer, failure detection and the picture collection." />

{#if !loaded}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-3">
		{#each GROUPS as g (g.title)}
			{@const gf = fields.filter((f) => f.key.startsWith(g.prefix))}
			{#if gf.length}
				<Card.Root class="gap-0 py-0">
					<details class="group">
						<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
							<span class="flex-1 font-medium">{g.title}</span>
							{#if g.test && tests[g.test]}<span class="text-xs {tests[g.test]?.ok ? 'text-success' : 'text-danger'}">{tests[g.test]?.ok ? 'Connected' : 'Failed'}</span>{/if}
							<ChevronRight class="text-muted-foreground size-4 transition-transform group-open:rotate-90" />
						</summary>
						<div class="space-y-4 border-t px-4 py-4">
							{#if g.help}<p class="text-muted-foreground text-xs">{g.help}</p>{/if}
							{#each gf as f (f.key)}
								<div class="space-y-1.5">
									{#if f.type === 'bool'}
										<div class="flex items-center justify-between gap-3"><Label class="font-normal">{f.label}</Label><Switch checked={!!draft[f.key]} disabled={f.locked} onCheckedChange={(v) => (draft[f.key] = v)} /></div>
									{:else}
										<Label for="i-{f.key}" class="font-normal">{f.label}</Label>
										<div class="flex gap-2">
											<Input id="i-{f.key}" type={f.type === 'secret' ? 'password' : f.type === 'int' ? 'number' : 'text'} autocomplete="off" disabled={f.locked}
												placeholder={f.type === 'secret' ? (f.set ? '•••• (leave blank to keep)' : 'Not set') : ''}
												value={draft[f.key] as string} oninput={(e) => (draft[f.key] = e.currentTarget.value)} />
											{#if f.type === 'secret' && f.set}<Button size="sm" variant="secondary" onclick={() => clear(f.key)}>Remove</Button>{/if}
										</div>
									{/if}
									<div class="flex flex-wrap items-center gap-2">
										<Badge variant="outline" class="text-3xs">{SOURCE[f.source ?? 'default'] ?? 'default'}</Badge>
										{#if f.locked}<span class="text-xs text-warning">Locked by server configuration</span>{/if}
									</div>
								</div>
							{/each}
							{#if g.test}
								<div class="flex flex-wrap items-center gap-3">
									<Button size="sm" variant="secondary" disabled={testing === g.test} onclick={() => test(g.test!)}>{testing === g.test ? 'Testing…' : 'Test connection'}</Button>
									{#if tests[g.test]}<span class="text-xs {tests[g.test]?.ok ? 'text-success' : 'text-danger'}">{tests[g.test]?.message}</span>{/if}
								</div>
							{/if}
							{#if g.prefix === 'spoolman.'}
								<div class="space-y-2 rounded-lg border p-3">
									<div class="text-sm font-medium">Spoolman filament catalogue</div>
									<p class="text-muted-foreground text-xs">Adds a brand's filament types (material, colour, weight) from the open SpoolmanDB to Spoolman so you can pick them when adding a spool. It creates filament types only, not spools, and skips any that already exist. Needs Spoolman running and internet access.</p>
									<div class="flex flex-wrap items-center gap-2">
										<select bind:value={brand} class="border-input bg-background h-8 rounded-md border px-2 text-sm" aria-label="Brand">
											{#if brands === null}<option value="">Loading brands…</option>
											{:else if !brands.length}<option value="">Could not load brands</option>
											{:else}{#each brands as b (b)}<option value={b}>{b}</option>{/each}{/if}
										</select>
										<Button size="sm" variant="secondary" disabled={importing || !brand} title="Import this brand's filaments from SpoolmanDB" onclick={importBrand}>{importing ? 'Importing…' : 'Import'}</Button>
									</div>
								</div>
							{/if}
						</div>
					</details>
				</Card.Root>
			{/if}
		{/each}

		<Button onclick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>

		{#if Object.keys(server).length}
			<Card.Root size="sm">
				<Card.Header><Card.Title class="text-sm">Server setup (change in .env)</Card.Title></Card.Header>
				<Card.Content>
					<dl class="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 text-xs">
						{#each Object.entries(server) as [k, v] (k)}<dt class="text-muted-foreground">{k}</dt><dd class="font-mono">{String(v)}</dd>{/each}
					</dl>
				</Card.Content>
			</Card.Root>
		{/if}
	</div>
{/if}
