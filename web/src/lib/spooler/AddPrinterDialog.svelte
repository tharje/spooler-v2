<script lang="ts">
	// Add a printer: scan the network, or enter it by hand. Like the printers
	// panel in the previous interface; ws_handler.py checks printers.manage.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Separator } from '#lib/components/ui/separator/index.js';
	import { toast } from 'svelte-sonner';
	import { Search, Plus, LoaderCircle } from '@lucide/svelte';
	import { live } from './live.svelte';

	const TYPES = [
		['cc1', 'CC1 – Centauri Carbon 1 (WebSocket/SDCP)'],
		['cc2', 'CC2 – Centauri Carbon 2 (MQTT)'],
		['prusa', 'Prusa – PrusaLink HTTP API'],
		['moonraker', 'Klipper – Moonraker HTTP API']
	] as const;

	let name = $state('');
	let ip = $state('');
	let type = $state('cc1');
	let code = $state('');
	const needsKey = $derived(type !== 'cc1');
	const keyLabel = $derived(type === 'cc2' ? 'MQTT password' : 'API key');
	const keyHint = $derived(type === 'moonraker' ? 'API key (optional)' : type === 'prusa' ? 'API key from PrusaLink settings' : '12345');

	let codeInput = $state<HTMLInputElement | null>(null);
	$effect(() => {
		const a = live.addPrinter;
		if (!a) return;
		name = a.name ?? '';
		ip = a.ip ?? '';
		type = a.type ?? 'cc1';
		code = '';
		if (a.scan) live.discover();
		// A CC2 from a scan only needs its access code.
		if (a.ip && a.type === 'cc2') setTimeout(() => codeInput?.focus(), 100);
	});

	function add() {
		if (!ip.trim()) return toast.error('Enter an IP address');
		live.send({ action: 'add_printer', ip: ip.trim(), name: name.trim() || undefined, printer_type: type, access_code: code.trim() });
		live.addPrinter = null;
	}
</script>

<Dialog.Root open={!!live.addPrinter} onOpenChange={(o) => !o && (live.addPrinter = null)}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header>
			<Dialog.Title>Add printer</Dialog.Title>
		</Dialog.Header>

		<div class="space-y-2">
			<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Discover on network</div>
			<Button variant="secondary" class="w-full" disabled={live.scanning} onclick={() => live.discover()}>
				{#if live.scanning}<LoaderCircle class="animate-spin" />Scanning…{:else}<Search />Scan for printers{/if}
			</Button>
			<p class="text-muted-foreground text-xs">Finds Elegoo Centauri Carbon printers on your local network. A CC1 is added right away; a CC2 asks for its access code.</p>
		</div>

		<Separator />

		<form class="space-y-3" onsubmit={(e) => { e.preventDefault(); add(); }}>
			<div class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Add manually</div>
			<div class="space-y-1.5"><Label for="ap-name">Name</Label><Input id="ap-name" placeholder="Centauri Carbon 1" bind:value={name} /></div>
			<div class="space-y-1.5"><Label for="ap-ip">IP address</Label><Input id="ap-ip" placeholder="192.168.1.100" bind:value={ip} /></div>
			<div class="space-y-1.5">
				<Label for="ap-type">Printer type</Label>
				<select id="ap-type" bind:value={type} class="border-input bg-background h-9 w-full rounded-md border px-3 text-sm">
					{#each TYPES as [v, label] (v)}<option value={v}>{label}</option>{/each}
				</select>
			</div>
			{#if needsKey}
				<div class="space-y-1.5"><Label for="ap-code">{keyLabel}</Label><Input id="ap-code" type="password" maxlength={64} placeholder={keyHint} bind:value={code} bind:ref={codeInput} /></div>
			{/if}
			<Dialog.Footer>
				<Button type="submit"><Plus />Add printer</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>
