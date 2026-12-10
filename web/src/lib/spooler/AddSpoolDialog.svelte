<script lang="ts">
	// Adding a spool to Spoolman, like the Add Spool modal in the previous interface:
	// scan or type its barcode (EAN) to fill in what the database knows, or pick
	// brand and material; then brand, filament and spool are made in Spoolman.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import { ScanBarcode } from '@lucide/svelte';
	import { live } from './live.svelte';
	import BarcodeScanner from './BarcodeScanner.svelte';

	let { open = $bindable(false) }: { open?: boolean } = $props();

	const API = '/api/spoolman/api/v1';
	const OTHER = '__other__';
	let brands = $state<string[]>([]);
	let materials = $state<{ name: string; density: number }[]>([]);
	let metaLoaded = false;
	async function loadMeta() {
		if (metaLoaded) return;
		const r = await fetch('/api/filament-meta').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json();
		brands = d.brands ?? [];
		materials = d.materials ?? [];
		metaLoaded = true;
	}
	$effect(() => {
		if (open) loadMeta();
	});

	const blank = () => ({ ean: '', brand: '', brandOther: '', material: '', materialOther: '', colour: '', hex: '#888888', weight: '', diameter: '1.75', density: '1.24' });
	let f = $state(blank());
	let found = $state('');
	let scanning = $state(false);
	let saving = $state(false);

	const pick = (list: string[], v: string, other: 'brandOther' | 'materialOther', key: 'brand' | 'material') => {
		if (!v) return;
		if (list.includes(v)) f[key] = v;
		else ((f[key] = OTHER), (f[other] = v));
	};
	// A known material brings its density.
	$effect(() => {
		const m = materials.find((x) => x.name === f.material);
		if (m) f.density = String(m.density);
	});

	async function lookup(ean: string) {
		if (!ean) return;
		f.ean = ean;
		found = '';
		const r = await fetch(`/api/lookup-ean?ean=${encodeURIComponent(ean)}`).catch(() => null);
		if (r?.status === 404) return toast.error(`EAN ${ean} was not found in the database`);
		if (!r?.ok) return toast.error('The lookup failed');
		const d = await r.json();
		await loadMeta();
		pick(brands, d.manufacturer || '', 'brandOther', 'brand');
		pick(materials.map((m) => m.name), d.material || '', 'materialOther', 'material');
		f.colour = d.color_name || '';
		f.hex = d.color_hex ? `#${String(d.color_hex).replace(/^#/, '')}` : '#888888';
		f.weight = String(d.weight ?? 1000);
		found = `Found: ${d.name || [d.manufacturer, d.material, d.color_name].filter(Boolean).join(' ')}${d.weight ? `, ${d.weight} g` : ''}. Check the fields and press Add.`;
	}
	// A barcode scanner that types like a keyboard pastes the code, then Enter.
	let eanTimer: ReturnType<typeof setTimeout> | undefined;
	function eanInput() {
		const v = f.ean.trim();
		clearTimeout(eanTimer);
		if (v.length >= 8 && /^\d+$/.test(v)) eanTimer = setTimeout(() => lookup(v), 300);
	}

	async function call(method: string, path: string, body?: unknown) {
		const r = await fetch(`${API}${path}`, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
		if (!r.ok) throw new Error((await r.text()) || `HTTP ${r.status}`);
		return r.json();
	}
	async function add() {
		const brand = f.brand === OTHER ? f.brandOther.trim() : f.brand;
		const material = (f.material === OTHER ? f.materialOther.trim() : f.material) || 'PLA';
		const weight = parseFloat(f.weight) || 1000;
		saving = true;
		try {
			// Find or make the brand, then the filament, then the spool.
			let vendorId: number | null = null;
			if (brand) {
				const vendors = await call('GET', `/vendor?name=${encodeURIComponent(brand)}`);
				vendorId = vendors.length ? vendors[0].id : (await call('POST', '/vendor', { name: brand })).id;
			}
			const filament: Record<string, unknown> = { material, weight, color_hex: f.hex.replace(/^#/, ''), density: parseFloat(f.density) || 1.24, diameter: parseFloat(f.diameter) || 1.75 };
			if (f.colour.trim()) filament.name = f.colour.trim();
			if (vendorId) filament.vendor_id = vendorId;
			const made = await call('POST', '/filament', filament);
			await call('POST', '/spool', { filament_id: made.id, initial_weight: weight });
			toast('Spool added');
			f = blank();
			found = '';
			open = false;
			live.loadSpools();
		} catch (e) {
			toast.error(`Could not add the spool: ${(e as Error).message}`);
		}
		saving = false;
	}

	const brandItems = $derived<[string, string][]>([...brands.map((b): [string, string] => [b, b]), [OTHER, 'Other…']]);
	const materialItems = $derived<[string, string][]>([...materials.map((m): [string, string] => [m.name, m.name]), [OTHER, 'Other…']]);
	const label = (items: [string, string][], v: string) => items.find(([k]) => k === v)?.[1] ?? '– Choose –';
</script>

<Dialog.Root bind:open>
	<Dialog.Content class="max-h-[92vh] overflow-y-auto sm:max-w-md">
		<Dialog.Header><Dialog.Title>Add a spool</Dialog.Title></Dialog.Header>
		<form class="grid gap-3" onsubmit={(e) => (e.preventDefault(), add())}>
			<div class="grid gap-1.5">
				<Label for="ean">EAN (barcode)</Label>
				<div class="flex gap-2">
					<Input id="ean" inputmode="numeric" placeholder="Scan or type the code" bind:value={f.ean} oninput={eanInput} onkeydown={(e) => e.key === 'Enter' && (e.preventDefault(), lookup(f.ean.trim()))} />
					<Button type="button" variant="outline" onclick={() => (scanning = true)}><ScanBarcode />Scan</Button>
				</div>
			</div>
			{#if found}<p class="border-success/40 bg-success/10 text-success rounded-lg border px-3 py-2 text-xs">{found}</p>{/if}
			<div class="grid grid-cols-2 gap-3">
				<div class="grid gap-1.5">
					<Label>Brand</Label>
					<Select.Root type="single" bind:value={f.brand}>
						<Select.Trigger class="w-full" aria-label="Brand">{label(brandItems, f.brand)}</Select.Trigger>
						<Select.Content>{#each brandItems as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
					</Select.Root>
					{#if f.brand === OTHER}<Input placeholder="Brand name" bind:value={f.brandOther} aria-label="Brand name" />{/if}
				</div>
				<div class="grid gap-1.5">
					<Label>Material</Label>
					<Select.Root type="single" bind:value={f.material}>
						<Select.Trigger class="w-full" aria-label="Material">{label(materialItems, f.material)}</Select.Trigger>
						<Select.Content>{#each materialItems as [v, l] (v)}<Select.Item value={v}>{l}</Select.Item>{/each}</Select.Content>
					</Select.Root>
					{#if f.material === OTHER}<Input placeholder="Material name" bind:value={f.materialOther} aria-label="Material name" />{/if}
				</div>
			</div>
			<div class="grid grid-cols-2 gap-3">
				<div class="grid gap-1.5"><Label for="colour">Colour name</Label><Input id="colour" placeholder="White" bind:value={f.colour} /></div>
				<div class="grid gap-1.5">
					<Label for="hex">Colour</Label>
					<div class="flex items-center gap-2"><Input id="hex" type="color" class="h-9 w-12 p-1" bind:value={f.hex} /><span class="text-muted-foreground text-xs">{f.hex}</span></div>
				</div>
			</div>
			<div class="grid grid-cols-2 gap-3">
				<div class="grid gap-1.5"><Label for="weight">Weight (g)</Label><Input id="weight" type="number" min={1} placeholder="1000" bind:value={f.weight} /></div>
				<div class="grid gap-1.5"><Label for="diameter">Diameter (mm)</Label><Input id="diameter" type="number" step="0.01" min={0.1} bind:value={f.diameter} /></div>
			</div>
			<div class="grid gap-1.5">
				<Label for="density">Density (g/cm³) <span class="text-muted-foreground font-normal">filled in from the material</span></Label>
				<Input id="density" type="number" step="0.01" min={0.1} bind:value={f.density} />
			</div>
			<Dialog.Footer>
				<Button type="button" variant="secondary" onclick={() => (open = false)}>Cancel</Button>
				<Button type="submit" disabled={saving}>{saving ? 'Adding…' : 'Add'}</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>

<BarcodeScanner bind:open={scanning} onread={lookup} />
