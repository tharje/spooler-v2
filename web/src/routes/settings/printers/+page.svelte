<script lang="ts">
	// Printers: add, edit and remove, as the current settings page's printers
	// page (public/app-settings.js). The server checks printers.manage.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { toast } from 'svelte-sonner';
	import { Plus, Search, Pencil } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import AddPrinterDialog from '#lib/spooler/AddPrinterDialog.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';

	const TYPE_LABEL: Record<string, string> = {
		cc1: 'CC1 – Centauri Carbon 1 (WebSocket/SDCP)',
		cc2: 'CC2 – Centauri Carbon 2 (MQTT)',
		prusa: 'Prusa – PrusaLink HTTP API',
		moonraker: 'Klipper – Moonraker HTTP API'
	};
	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const canManage = $derived(live.perms.includes('printers.manage'));

	let editId = $state<string | null>(null);
	const p = $derived(editId ? live.printers[editId] : undefined);
	let name = $state('');
	let ip = $state('');
	let code = $state('');
	let autoLight = $state(false);
	$effect(() => {
		const x = editId ? live.printers[editId] : undefined;
		if (!x) return;
		name = x.name;
		ip = x.ip ?? '';
		code = '';
		autoLight = !!x.auto_light;
	});
	const needsKey = $derived(!!p && p.printer_type !== 'cc1');
	// Automatic light applies to the printers that have a light Spooler can switch.
	const lightOption = $derived(!!p && ['cc1', 'cc2'].includes(p.printer_type));

	function save(e: SubmitEvent) {
		e.preventDefault();
		if (!p) return;
		if (!ip.trim()) return toast.error('IP address is required');
		if (!name.trim()) return toast.error('Enter a printer name');
		live.send({ action: 'update_printer', printer_id: p.id, name: name.trim(), ip: ip.trim(), access_code: code.trim(), auto_light: autoLight });
		editId = null;
	}
	async function remove() {
		if (!p) return;
		if (!(await ask({ title: `Remove ${p.name}?`, description: 'Its buttons on the card go with it.', action: 'Remove', destructive: true }))) return;
		live.send({ action: 'remove_printer', printer_id: p.id });
		editId = null;
	}
</script>

<SettingsHeader title="Printers" description="Add, edit and remove printers.">
	{#snippet actions()}
		{#if canManage}
			<div class="flex gap-2">
				<Button variant="outline" aria-label="Scan" disabled={live.scanning} onclick={() => (live.addPrinter = { scan: true })}><Search /><span class="hidden sm:inline">Scan</span></Button>
				<Button aria-label="Add printer" onclick={() => (live.addPrinter = {})}><Plus /><span class="hidden sm:inline">Add printer</span></Button>
			</div>
		{/if}
	{/snippet}
</SettingsHeader>

<Card.Root class="max-w-2xl gap-0 divide-y py-0">
	{#each printers as x (x.id)}
		<div class="flex items-center gap-3 px-4 py-3">
			<span class="size-2 shrink-0 rounded-full {x.connected ? 'bg-info' : 'bg-muted-foreground'}"></span>
			<div class="min-w-0 flex-1">
				<div class="text-sm font-medium">{x.name}</div>
				<div class="text-muted-foreground text-xs">{x.ip} · {x.printer_type.toUpperCase()}</div>
			</div>
			{#if canManage}<Button size="sm" variant="secondary" onclick={() => (editId = x.id)}><Pencil />Edit</Button>{/if}
		</div>
	{:else}
		<p class="text-muted-foreground px-4 py-6 text-sm">No printers added yet.</p>
	{/each}
</Card.Root>

<Dialog.Root open={!!p} onOpenChange={(o) => !o && (editId = null)}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header><Dialog.Title>Edit printer</Dialog.Title></Dialog.Header>
		<form class="space-y-3" onsubmit={save}>
			<div class="space-y-1.5"><Label for="ep-name">Name</Label><Input id="ep-name" bind:value={name} /></div>
			<div class="space-y-1.5"><Label for="ep-ip">IP address</Label><Input id="ep-ip" bind:value={ip} /></div>
			<div class="space-y-1.5"><Label>Printer type</Label><p class="text-muted-foreground text-sm">{p ? (TYPE_LABEL[p.printer_type] ?? p.printer_type) : ''}</p></div>
			{#if needsKey && p}
				<div class="space-y-1.5">
					<Label for="ep-code">{p.printer_type === 'cc2' ? 'MQTT password' : 'API key'}</Label>
					<Input id="ep-code" type="password" maxlength={64} bind:value={code}
						placeholder={p.has_access_code ? 'Leave blank to keep current' : p.printer_type === 'moonraker' ? 'API key (optional)' : p.printer_type === 'prusa' ? 'API key from PrusaLink settings' : '12345'} />
				</div>
			{/if}
			{#if lightOption}
				<div class="flex items-center justify-between gap-3 rounded-lg border p-3">
					<div><div class="text-sm font-medium">Automatic light</div><div class="text-muted-foreground text-xs">On when a print starts, off when it ends</div></div>
					<Switch bind:checked={autoLight} aria-label="Automatic light" />
				</div>
			{/if}
			<Dialog.Footer class="gap-2 sm:justify-between">
				<Button type="button" variant="ghost" class="text-danger hover:text-danger/80" onclick={remove}>Remove printer</Button>
				<Button type="submit">Save</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>

<AddPrinterDialog />
