<script lang="ts">
	// Which printers a user or role sees: "*" (all), a list of ids, or null
	// (inherit the role's, offered for a user only). As _printerPicker() in the previous interface.
	import { untrack } from 'svelte';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';

	let { value = $bindable(), printers, inherit = false }: { value: string[] | '*' | null; printers: { id: string; name: string }[]; inherit?: boolean } = $props();

	// Starts from the saved value; the page rebuilds the picker ({#key}) after a reload.
	const start = untrack(() => ({ value, inherit }));
	let mode = $state<'inherit' | 'all' | 'custom'>(start.inherit && (start.value === null || start.value === undefined) ? 'inherit' : start.value === '*' ? 'all' : 'custom');
	let picked = $state<string[]>(Array.isArray(start.value) ? [...start.value] : []);
	$effect(() => {
		value = mode === 'inherit' ? null : mode === 'all' ? '*' : [...picked];
	});
	const toggle = (id: string, on: boolean) => (picked = on ? [...picked, id] : picked.filter((x) => x !== id));
</script>

<div class="space-y-2">
	<select bind:value={mode} class="border-input bg-background h-8 rounded-md border px-2 text-sm" aria-label="Printers">
		{#if inherit}<option value="inherit">Inherit from role</option>{/if}
		<option value="all">All printers</option>
		<option value="custom">Choose printers</option>
	</select>
	{#if mode === 'custom'}
		<div class="flex flex-wrap gap-x-4 gap-y-2">
			{#each printers as p (p.id)}
				<label class="flex items-center gap-2 text-sm"><Checkbox checked={picked.includes(p.id)} onCheckedChange={(v) => toggle(p.id, v)} />{p.name || p.id}</label>
			{/each}
		</div>
	{/if}
</div>
