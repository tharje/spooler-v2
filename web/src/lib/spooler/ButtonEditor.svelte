<script lang="ts">
	// One webhook or power button's editor, as _buttonEditorHtml() in
	// the previous interface. Its fields are local state, so a background
	// refresh of the button list never wipes what is being typed (#133).
	import { onDestroy, onMount, untrack } from 'svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import type { SpoolerButton } from './types';

	let { b, targets, oncancel }: { b: SpoolerButton | null; targets: Record<string, { id: string; name: string }[]>; oncancel?: () => void } = $props();

	const start = untrack(() => b);
	let label = $state(start?.label ?? '');
	let kind = $state<'webhook' | 'power'>(start?.kind === 'power' ? 'power' : 'webhook');
	let vendor = $state<string>(start?.vendor ?? 'custom');
	let baseUrl = $state(start?.base_url ?? '');
	let token = $state(start?.token ?? '');
	let username = $state(start?.username ?? '');
	let password = $state(start?.password ?? '');
	let target = $state(start?.target ?? '');
	let filter = $state('');
	let autoOff = $state(!!start?.auto_off);
	let delay = $state(String(start?.auto_off_delay_min ?? 5));
	let url = $state(start?.url ?? '');
	let method = $state<'GET' | 'POST'>(start?.method === 'GET' ? 'GET' : 'POST');
	let body = $state(start?.body ?? '');
	let placement = $state(start?.placement ?? '');
	let when = $state<'any' | 'idle'>(start?.when === 'idle' ? 'idle' : 'any');
	let confirmFirst = $state(!!start?.confirm);

	const isVendor = $derived(vendor !== 'custom');
	const isShelly = $derived(vendor.startsWith('shelly'));
	const printers = $derived(Object.values(live.printers).sort((a, c) => a.name.localeCompare(c.name)));
	// A power button belongs on a printer's card: it can't be global.
	$effect(() => {
		if (kind === 'power' && !placement && printers.length) placement = printers[0].id;
	});
	// The idle guard needs a printer.
	$effect(() => {
		if (!placement && when === 'idle') when = 'any';
	});

	const key = (v: string, u: string) => `${v}|${u.trim().replace(/\/+$/, '')}`;
	const all = $derived(targets[key(vendor, baseUrl)] ?? []);
	const shown = $derived(filter.trim() ? all.filter((t) => t.name.toLowerCase().includes(filter.trim().toLowerCase()) || String(t.id).toLowerCase().includes(filter.trim().toLowerCase())) : all);
	// A chosen switch stays listed even when the filter hides it, or before Load switches.
	const options = $derived([...(target && !shown.some((t) => t.id === target) ? (all.filter((t) => t.id === target).length ? all.filter((t) => t.id === target) : [{ id: target, name: target }]) : []), ...shown]);
	// Home Assistant names aren't unique, so the entity id rides along.
	const tLabel = (t: { id: string; name: string }) => (String(t.id).includes('.') ? `${t.name} — ${t.id}` : t.name);

	const origin = (u: string) => {
		try {
			const x = new URL(u);
			return `${x.protocol}//${x.host}`;
		} catch {
			return '';
		}
	};
	const power = () => ({ vendor, base_url: baseUrl.trim(), target, token: token.trim() || null, username: username.trim() || null, password: password || null });

	function detect() {
		const f = power();
		// Custom has no address field: the origin of its URL is what to probe.
		const address = vendor === 'custom' ? origin(url.trim()) : f.base_url;
		if (!address) return toast.error("Enter the switch's address first.");
		if (vendor === 'custom') pendingAddress = address;
		live.send({ action: 'detect_power_vendor', base_url: address, token: f.token, username: f.username, password: f.password });
		waiting = true;
	}
	function listTargets() {
		const f = power();
		if (!f.base_url) return toast.error("Enter the switch's address first.");
		live.send({ action: 'list_power_targets', vendor: f.vendor, base_url: f.base_url, token: f.token, username: f.username, password: f.password });
		waiting = true;
	}
	function testPower() {
		const f = power();
		if (!f.base_url || !f.target) return toast.error('Pick a switch first.');
		live.send({ action: 'test_power_button', ...f });
		waiting = true;
	}
	let pendingAddress = '';
	// Answers go to every open editor; only the one that asked acts on them.
	let waiting = false;
	const listener = (msg: { type: string }) => {
		if (!waiting) return;
		if (msg.type !== 'power_vendor') waiting = false;
		onPower(msg);
	};
	onMount(() => live.powerListeners.add(listener));
	onDestroy(() => live.powerListeners.delete(listener));
	const NAMES: Record<string, string> = { home_assistant: 'Home Assistant', shelly_gen2: 'Shelly Gen2', shelly_gen1: 'Shelly Gen1' };
	// The answers arrive as their own messages; the page keeps the switch lists.
	function onPower(msg: { type: string; error?: string; vendor?: string; base_url?: string; state?: string }) {
		if (msg.type === 'power_vendor') {
			if (msg.error) return toast.error(msg.error);
			if (!msg.vendor) return toast.error('Nothing answered as Home Assistant or Shelly — pick the vendor yourself.');
			const changed = vendor !== msg.vendor;
			// The token moves with the vendor, so it doesn't have to be typed again.
			vendor = msg.vendor;
			if (!baseUrl) baseUrl = msg.base_url || pendingAddress;
			toast(changed ? `Detected ${NAMES[msg.vendor] ?? msg.vendor}` : `Connected to ${NAMES[msg.vendor] ?? msg.vendor}`);
			// Detecting is only useful with the switch list next to it.
			listTargets();
		} else if (msg.type === 'power_targets') {
			if (msg.error) toast.error(msg.error);
		} else if (msg.type === 'power_test') {
			if (msg.error) return toast.error(msg.error);
			toast(msg.state ? `The switch is ${msg.state}` : 'The switch did not report a state');
		}
	}

	function save() {
		const body_ = method === 'POST' ? body.trim() : '';
		const place = placement || null;
		if (kind === 'power' && place === null) return toast.error('A power button belongs to one printer; choose it under Placement.');
		if (when === 'idle' && place === null) return toast.error('The idle guard needs a printer; a global button cannot use it.');
		if (!isVendor && body_) {
			try {
				JSON.parse(body_);
			} catch {
				// Sent as application/json; invalid JSON makes the receiver fail before the action runs.
				return toast.error('The JSON body is not valid JSON.');
			}
		}
		if (isVendor && !target) return toast.error('Pick the switch this button should control.');
		live.send({
			action: 'save_button', id: b?.id || undefined, label, when, kind, confirm: confirmFirst, placement: place, vendor,
			url: isVendor ? null : url.trim(), method: isVendor ? null : method, body: isVendor ? null : body_ || null,
			base_url: isVendor ? baseUrl.trim() : null, target: isVendor ? target : null,
			username: isVendor && isShelly ? username.trim() || null : null, password: isVendor && isShelly ? password || null : null,
			token: isShelly ? null : token.trim() || null,
			auto_off: isVendor ? autoOff : false, auto_off_delay_min: isVendor ? delay : null
		});
	}
	async function remove() {
		if (b && (await ask({ title: 'Delete this button?', action: 'Delete', destructive: true }))) live.send({ action: 'delete_button', button_id: b.id });
	}
	const looksLikeHa = $derived(!!b?.id && !isVendor && url.includes('/api/services/switch/'));
	const sel = 'border-input bg-background h-9 w-full rounded-md border px-3 text-sm';
</script>

<div class="space-y-4">
	<div class="space-y-1.5"><Label>Label</Label><Input maxlength={40} placeholder="Power printer" bind:value={label} /></div>
	<div class="space-y-1.5">
		<Label>Type</Label>
		<select class={sel} bind:value={kind}><option value="webhook">Button in the card row</option><option value="power">Power button (icon next to Stop)</option></select>
		<p class="text-muted-foreground text-xs">A power button shows only an icon next to Stop, or alone while idle; its label is the tooltip.</p>
	</div>
	<div class="space-y-1.5">
		<Label>Switch</Label>
		<select class={sel} bind:value={vendor}>
			<option value="custom">Detect or custom HTTP request</option><option value="home_assistant">Home Assistant</option><option value="shelly_gen2">Shelly Gen2</option><option value="shelly_gen1">Shelly Gen1</option>
		</select>
		<p class="text-muted-foreground text-xs">A built-in vendor reads the switch state and toggles it for you; Custom sends exactly the request you write below.</p>
	</div>

	{#if isVendor}
		<div class="space-y-4 rounded-lg border p-3">
			<div class="space-y-1.5"><Label>Address</Label><Input placeholder="http://192.0.2.10:8123" bind:value={baseUrl} /></div>
			{#if isShelly}
				<div class="grid gap-3 sm:grid-cols-2">
					<div class="space-y-1.5"><Label>Username (optional)</Label><Input autocomplete="off" bind:value={username} /></div>
					<div class="space-y-1.5"><Label>Password (optional)</Label><Input type="password" autocomplete="new-password" bind:value={password} /></div>
				</div>
				<p class="text-muted-foreground text-xs">Only if the Shelly asks for a login; basic and digest both work.</p>
			{:else}
				<div class="space-y-1.5"><Label>API token (required)</Label><Input type="password" autocomplete="new-password" placeholder="Home Assistant long-lived access token" bind:value={token} /><p class="text-muted-foreground text-xs">Home Assistant: Profile → Security → Long-lived access tokens.</p></div>
			{/if}
			<div class="flex gap-2"><Button size="sm" variant="secondary" onclick={listTargets}>Load switches</Button><Button size="sm" variant="secondary" onclick={testPower}>Test</Button></div>
			<div class="space-y-1.5"><Label>Find a switch</Label><Input placeholder="Filter by name or entity id" bind:value={filter} /></div>
			<div class="space-y-1.5">
				<Label>Switch to control</Label>
				<select class={sel} bind:value={target} aria-label="Switch to control">
					<option value="">{shown.length ? 'Choose a switch' : all.length ? 'No switch matches the filter' : 'Press Load switches to list them'}</option>
					{#each options as t (t.id)}<option value={t.id}>{tLabel(t)}</option>{/each}
				</select>
				<p class="text-muted-foreground text-xs">Every Home Assistant switch is listed, including helpers and adaptive-lighting entries; type above to narrow it down.</p>
			</div>
			<div class="flex items-center justify-between gap-3">
				<div><div class="text-sm font-medium">Switch off after the print</div><div class="text-muted-foreground text-xs">Once the nozzle has cooled below the notification threshold, switch the plug off</div></div>
				<Switch bind:checked={autoOff} aria-label="Switch off after the print" />
			</div>
			<div class="space-y-1.5"><Label>Wait after cooling (minutes)</Label><Input type="number" min="1" max="240" class="w-28" bind:value={delay} /></div>
		</div>
	{:else}
		<div class="space-y-4 rounded-lg border p-3">
			<div class="space-y-1.5"><Label>Webhook URL</Label><Input placeholder="https://home.example/api/webhook/…" bind:value={url} /></div>
			<div class="space-y-1"><Button size="sm" variant="secondary" onclick={detect}>Detect vendor</Button><p class="text-muted-foreground text-xs">If this address is a Home Assistant or a Shelly, Detect fills the form in for you.</p></div>
			<div class="space-y-1.5"><Label>API token (optional)</Label><Input type="password" autocomplete="new-password" placeholder="Bearer token for an authenticated API" bind:value={token} /><p class="text-muted-foreground text-xs">Sent as an Authorization: Bearer header.</p></div>
			<div class="space-y-1.5"><Label>Method</Label><select class="{sel} w-32" bind:value={method}><option>POST</option><option>GET</option></select></div>
			<div class="space-y-1.5"><Label>JSON body (POST only, optional)</Label><Textarea rows={3} placeholder={'{"plug":"on"}'} disabled={method === 'GET'} bind:value={body} /></div>
		</div>
	{/if}

	<div class="space-y-1.5">
		<Label>Placement</Label>
		<select class={sel} bind:value={placement}>
			{#if kind !== 'power'}<option value="">Global (sidebar menu)</option>{/if}
			{#each printers as p (p.id)}<option value={p.id}>{p.name}</option>{/each}
		</select>
		<p class="text-muted-foreground text-xs">A global button sits in the sidebar and fires without a printer; a printer button appears on that printer's card.</p>
	</div>
	<div class="space-y-1.5">
		<Label>Run only while the printer is idle</Label>
		<select class="{sel} w-48" bind:value={when}><option value="any">Any time</option><option value="idle" disabled={!placement}>Only while idle</option></select>
	</div>
	<div class="flex items-center justify-between gap-3">
		<div><div class="text-sm font-medium">Ask before sending</div><div class="text-muted-foreground text-xs">Show a confirmation prompt when this button is pressed</div></div>
		<Switch bind:checked={confirmFirst} aria-label="Ask before sending" />
	</div>
	<div class="flex flex-wrap gap-2">
		{#if looksLikeHa}<Button variant="secondary" onclick={() => live.send({ action: 'convert_button', button_id: b!.id })}>Convert to Home Assistant</Button>{/if}
		<Button onclick={save}>Save</Button>
		{#if b?.id}<Button variant="ghost" class="text-danger hover:text-danger/80" onclick={remove}>Delete</Button>
		{:else}<Button variant="secondary" onclick={() => oncancel?.()}>Cancel</Button>{/if}
	</div>
</div>
