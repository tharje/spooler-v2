<script lang="ts">
	// API access, as the previous settings page:
	// keys for other programs, each with a scope; a key opens only the
	// external API, the slicer upload or the request page, nothing else.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { toast } from 'svelte-sonner';
	import { Copy, KeyRound, Plus, RotateCw } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { cameraUrls, isMoonrakerKey, printerChoices } from '#lib/spooler/slicerKeys.js';
	import { canRotate, rotatedTokens, type ApiKey as Token } from '#lib/spooler/apiKeys.js';
	const SCOPES = [
		['read', 'Read only'],
		['write', 'Read + change reference numbers'],
		['upload', 'Upload to the queue (for a slicer)'],
		['print.start', 'Send to a printer and start it (for a slicer)'],
		['requests', 'Ask for prints (a request page or a web shop)']
	] as const;
	const SCOPE_SHORT: Record<string, string> = { write: 'Read + change references', upload: 'Upload to the queue', 'print.start': 'Send to a printer and start', requests: 'Ask for prints' };
	const when = (ts?: string | null) => (ts ? ts.replace('T', ' ').slice(0, 16) : '—');
	const printerLabel = (t: Token) =>
		t.printers == null ? 'all printers (made before printer limits)'
		: t.printers === '*' ? 'all printers'
		: t.printers.length ? `printers: ${t.printers.map((id) => live.printers[id]?.name ?? id).join(', ')}`
		: 'no printers';

	let tokens = $state<Token[]>([]);
	let name = $state('');
	let scope = $state<string>('read');
	let printer = $state('');
	const choices = $derived(printerChoices(live.printers, scope));
	// a direct key needs a printer: preselect the first one that can take files
	$effect(() => {
		if (!choices.some((c) => c.id === printer && !c.disabled)) printer = choices.find((c) => !c.disabled)?.id ?? '';
	});
	let created = $state<{ key: string; token: Token; scope: string } | null>(null);
	const origin = typeof location !== 'undefined' ? location.origin : '';
	const apiOn = $derived(live.enabled('external_api'));

	async function load() {
		const r = await fetch('/api/api-tokens').catch(() => null);
		if (r?.ok) tokens = (await r.json()).tokens ?? [];
	}
	onMount(load);

	async function setApi(enabled: boolean) {
		if (enabled && !(await ask({ title: 'Allow API access?', description: 'Other programs can then read your print history and pictures with an API key. Keys are created below; nothing is reachable without one.', action: 'Allow' }))) return;
		const r = await fetch('/api/features', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: 'external_api', enabled }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not change this');
		live.applyFeatures(d.features);
		toast(enabled ? 'API access is on' : 'API access is off');
	}

	async function create(e: SubmitEvent) {
		e.preventDefault();
		const r = await fetch('/api/api-tokens', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name.trim(), scope, ...(printer ? { printer } : {}) }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not create the key');
		name = '';
		created = { key: d.key, token: d.token, scope };
		tokens = [...tokens, d.token];
		// The key works only once the part it opens is switched on.
		const needs: Record<string, [string, string]> = {
			upload: ['slicer_upload', 'Upload from slicer is still switched off under Features'],
			'print.start': ['slicer_upload', 'Upload from slicer is still switched off under Features'],
			requests: ['print_requests', 'Print requests are still switched off under Features']
		};
		const [feature, why] = needs[scope] ?? ['external_api', 'API access is still switched off above'];
		if (!live.enabled(feature)) toast.error(`The key is created, but ${why}`);
	}

	async function rotate(t: Token) {
		if (!(await ask({ title: `Rotate "${t.name}"?`, description: 'A new key is shown once now. The old key keeps working for 24 hours so you can update the program, then stops.', action: 'Rotate' }))) return;
		const r = await fetch(`/api/api-tokens/${encodeURIComponent(t.id)}/rotate`, { method: 'POST' }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not rotate the key');
		tokens = rotatedTokens(tokens, t.id, d.previous, d.token);
		created = { key: d.key, token: d.token, scope: d.token.scope };
		toast('Key rotated — copy the new key now');
	}

	async function revoke(t: Token) {
		if (!(await ask({ title: `Revoke "${t.name}"?`, description: 'Any program using this key stops working.', action: 'Revoke', destructive: true }))) return;
		const r = await fetch(`/api/api-tokens/${encodeURIComponent(t.id)}`, { method: 'DELETE' }).catch(() => null);
		if (!r?.ok) return toast.error('Could not revoke the key');
		toast('Key revoked');
		if (created?.token.id === t.id) created = null;
		load();
	}

	const copy = (text: string, what: string) => navigator.clipboard.writeText(text).then(() => toast(`${what} copied`), () => toast.error(`Select and copy the ${what.toLowerCase()}`));
	// a reading key opens these cameras as the Basic password, for Home Assistant (#149)
	const cameras = $derived(created ? cameraUrls(origin, created.token, live.printers) : []);
	const askLink = $derived(created ? `${origin}/ask#key=${encodeURIComponent(created.key)}` : '');

	// The request page with this key and address filled in, to put on another web server.
	async function downloadAskPage() {
		if (!created) return;
		const html = await (await fetch('/ask')).text();
		const filled = html.replace('const SPOOLER_URL = "";', `const SPOOLER_URL = ${JSON.stringify(origin)};`).replace('const API_KEY = "";', `const API_KEY = ${JSON.stringify(created.key)};`);
		const a = document.createElement('a');
		a.href = URL.createObjectURL(new Blob([filled], { type: 'text/html' }));
		a.download = 'ask-for-a-print.html';
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	}
</script>

<SettingsHeader title="API access" description="Keys for other programs: a key opens only this API (a reading key also its printers’ cameras), nothing else in Spooler." />

<div class="max-w-2xl space-y-4">
	<Card.Root>
		<Card.Content class="flex flex-row items-center justify-start gap-4">
			<div class="min-w-0 flex-1">
				<div class="text-sm font-medium">Allow API access</div>
				<div class="text-muted-foreground text-xs">Lets another program read your print history, pictures and statistics, and change reference numbers. Address: <code class="text-foreground">{origin}/api/external/v1/</code> · see <a class="underline" href="https://spooler-v2.github.io/guide/api/" target="_blank" rel="noopener">the API guide</a></div>
			</div>
			<Switch checked={apiOn} aria-label="Allow API access" onCheckedChange={setApi} />
		</Card.Content>
	</Card.Root>

	{#if created}
		<Card.Root class="border-primary/50">
			<Card.Content class="space-y-3">
				<div><div class="font-medium">Key for "{created.token.name}" — copy it now</div><div class="text-muted-foreground text-xs">This is the only time it is shown. If you lose it, revoke it and create a new one.</div></div>
				<div class="flex items-center gap-2"><code class="bg-muted min-w-0 flex-1 break-all rounded-md px-3 py-2 text-xs">{created.key}</code><Button size="sm" variant="secondary" onclick={() => copy(created!.key, 'Key')}><Copy />Copy</Button></div>
				{#if isMoonrakerKey(created.token)}
					<p class="text-muted-foreground text-xs">In OrcaSlicer, add a physical printer for <span class="text-foreground">{live.printers[created.token.printers?.[0] ?? '']?.name ?? 'this printer'}</span>: Host Type "Moonraker" (Klipper), host <code class="text-foreground">{location.host}</code> with no path, and this key as the API key. Orca then reads the filament in each slot from Spooler.
					{#if created.scope === 'print.start'}Upload sends the file to the printer; Upload and print also starts it.{:else}Upload sends a file to the queue's Inbox for this printer; Upload and print puts it straight in its queue, to start once the plate is clear.{/if}
					Make one key, and one printer in Orca, per printer and per choice (queue or direct).</p>
				{:else if created.scope === 'upload'}
					<p class="text-muted-foreground text-xs">In the slicer, add a physical printer: Host Type "Octo/Klipper" (OctoPrint), URL <code class="text-foreground">{origin}/octoprint</code>, and this key as the API key. Upload sends a file to the queue's Inbox; Upload and print puts it straight in the queue.</p>
				{:else if created.scope === 'requests'}
					<p class="text-muted-foreground text-xs">The request page: share this link. Opened once, the page remembers the key on that device. Anyone with it can ask for prints and follow their own; they land in the queue's Inbox.</p>
					<div class="flex items-center gap-2"><code class="bg-muted min-w-0 flex-1 break-all rounded-md px-3 py-2 text-xs">{askLink}</code><Button size="sm" variant="secondary" onclick={() => copy(askLink, 'Link')}><Copy />Copy link</Button></div>
					<p class="text-muted-foreground text-xs">Or put the page on another web server: download it with this key and address filled in. A web shop uses the same API: POST /api/external/v1/requests with this key.</p>
					<Button size="sm" variant="secondary" class="self-start" onclick={downloadAskPage}>Download the page</Button>
				{:else if cameras.length}
					<p class="text-muted-foreground text-xs">For a camera in Home Assistant, add the MJPEG IP Camera integration with the address below, Basic authentication, user name <code class="text-foreground">spooler</code> and this key as the password. Sent that way, the key opens nothing but the cameras.</p>
					{#each cameras as c (c.url)}
						<div class="flex items-center gap-2"><span class="shrink-0 text-xs">{c.name}</span><code class="bg-muted min-w-0 flex-1 break-all rounded-md px-3 py-2 text-xs">{c.url}</code><Button size="sm" variant="secondary" aria-label={`Copy the camera address for ${c.name}`} onclick={() => copy(c.url, 'Address')}><Copy />Copy</Button></div>
					{/each}
				{/if}
			</Card.Content>
		</Card.Root>
	{/if}

	<Card.Root class="gap-0 py-0">
		<div class="text-muted-foreground border-b px-4 py-2 text-xs font-medium uppercase tracking-wider">API keys</div>
		<div class="divide-y">
			{#each tokens as t (t.id)}
				<div class="flex items-center gap-3 px-4 py-3">
					<KeyRound class="text-muted-foreground size-4 shrink-0" />
					<div class="min-w-0 flex-1">
						<div class="text-sm font-medium">{t.name}</div>
						<div class="text-muted-foreground text-xs">{SCOPE_SHORT[t.scope] ?? t.scope} · {printerLabel(t)} · {t.hint} · created {when(t.created).slice(0, 10)}{#if t.owner} by {t.owner}{/if} · {t.last_used ? `last used ${when(t.last_used)}` : 'never used'}{#if t.expires_at}<span class="text-warning">{' · '}expires {when(t.expires_at)}</span>{/if}</div>
					</div>
					<div class="flex shrink-0 gap-2">
						{#if canRotate(t)}<Button size="sm" variant="secondary" onclick={() => rotate(t)}><RotateCw />Rotate</Button>{/if}
						<Button size="sm" variant="secondary" onclick={() => revoke(t)}>Revoke</Button>
					</div>
				</div>
			{:else}
				<p class="text-muted-foreground px-4 py-6 text-sm">No keys yet.</p>
			{/each}
		</div>
	</Card.Root>

	<Card.Root>
		<Card.Header><Card.Title class="text-base">Create a key</Card.Title></Card.Header>
		<Card.Content>
			<form class="flex flex-wrap items-center gap-2" onsubmit={create}>
				<Input class="min-w-48 flex-1" maxlength={60} placeholder="Name, e.g. the program using it" bind:value={name} aria-label="Key name" />
				<Select.Root type="single" bind:value={scope}>
					<Select.Trigger class="min-w-0 max-w-full" aria-label="What the key may do"><span class="truncate">{SCOPES.find(([v]) => v === scope)?.[1]}</span></Select.Trigger>
					<Select.Content>{#each SCOPES as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
				</Select.Root>
				{#if choices.length}
					<Select.Root type="single" bind:value={printer}>
						<Select.Trigger class="min-w-0 max-w-full" aria-label="Printer the key is for"><span class="truncate">{choices.find((c) => c.id === printer)?.name ?? 'Pick a printer'}</span></Select.Trigger>
						<Select.Content>{#each choices as c (c.id)}<Select.Item value={c.id} disabled={c.disabled}>{c.name}</Select.Item>{/each}</Select.Content>
					</Select.Root>
				{/if}
				<Button type="submit"><Plus />Create</Button>
			</form>
		</Card.Content>
	</Card.Root>
</div>
