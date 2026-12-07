<script lang="ts">
	// What an error code means, from the card's reason or fault box: the same
	// as the service logbook's error code panel in public/app-service.js (that
	// printer's error history, and the code reference for its type, opened at
	// the code), until the service page itself is in the new frontend.
	import * as Dialog from '$lib/components/ui/dialog/index.js';
	import { Input } from '$lib/components/ui/input/index.js';
	import { ChevronRight, CircleAlert, LoaderCircle } from '@lucide/svelte';
	import { live } from './live.svelte';

	type Code = { code: number | string; category?: string; message?: string; action?: string };
	type ErrorEntry = { timestamp?: string; printer_id: string; filename?: string; error_code?: string | number; error_message?: string };
	type Service = { printers: { id: string; name: string; type: string }[]; errors: ErrorEntry[]; error_code_reference: Record<string, Code[]> };

	const CATEGORY: Record<string, string> = {
		thermal: 'Thermal', motion: 'Motion', sensor: 'Sensor', fan: 'Fan', leveling: 'Leveling', hardware: 'Hardware',
		connection: 'Connection', system: 'System', filament_runout: 'Filament runout', filament_feed: 'Filament feed',
		filament_tangle: 'Filament tangle', unknown: 'Unknown'
	};

	const want = $derived(live.errorCode);
	let data = $state<Service | null>(null);
	let failed = $state<string | null>(null);
	let search = $state('');

	$effect(() => {
		if (!want) return;
		search = '';
		failed = null;
		fetch('/api/service')
			.then(async (r) => (r.ok ? (data = await r.json()) : (failed = r.status === 403 ? "You don't have access to the service logbook." : 'Could not load the error codes.')))
			.catch(() => (failed = 'Could not load the error codes.'));
	});

	const printer = $derived(data && want ? data.printers.find((p) => p.id === want.printerId) : undefined);
	const type = $derived(printer?.type ?? (want ? live.printers[want.printerId]?.printer_type : undefined));
	const codes = $derived((type && data?.error_code_reference?.[type]) || []);
	const errors = $derived(data && want ? data.errors.filter((e) => e.printer_id === want.printerId) : []);
	const shown = $derived(search.trim() ? codes.filter((c) => String(c.code).includes(search.trim())) : codes);
	const isCode = (c: Code) => want != null && String(c.code) === String(want.code);

	function issueUrl(c: Code) {
		const title = `Error code ${c.code} (${type || '?'}): more detail wanted`;
		const body =
			`I'd like a more thorough description / fix for this error code.\n\nPrinter type: ${type || 'unknown'}\nCode: ${c.code}\n` +
			`Current short text: ${c.message || '(none)'}${c.action ? `\nCurrent tip: ${c.action}` : ''}\n\nWhat happened when you saw it, and what fixed it (if anything):\n`;
		return `https://github.com/tharje/spooler-v2/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
	}

	// Open at the code, and scroll to it once the list is there.
	function focusCode(node: HTMLElement, on: boolean) {
		if (on) setTimeout(() => node.scrollIntoView({ block: 'center' }), 50);
	}
</script>

<Dialog.Root open={!!want} onOpenChange={(o) => !o && (live.errorCode = null)}>
	<Dialog.Content class="flex max-h-[85vh] flex-col sm:max-w-2xl">
		<Dialog.Header>
			<Dialog.Title>Error code {want?.code}{printer ? ` – ${printer.name}` : ''}</Dialog.Title>
			<Dialog.Description>What the code means, this printer's error history, and every code for its type.</Dialog.Description>
		</Dialog.Header>

		<div class="-mx-6 flex-1 space-y-5 overflow-y-auto px-6">
			{#if failed}
				<p class="text-sm text-red-300">{failed}</p>
			{:else if !data}
				<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
			{:else}
				<section class="space-y-2">
					<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Error history</h3>
					{#if errors.length}
						<div class="divide-y rounded-lg border">
							{#each errors as e, i (i)}
								<div class="flex gap-3 p-3 text-sm">
									<CircleAlert class="mt-0.5 size-4 shrink-0 text-red-300" />
									<div class="min-w-0">
										<div>{e.error_message || 'Print error'}{e.error_code != null ? ` (code ${e.error_code})` : ''}</div>
										<div class="text-muted-foreground truncate text-xs">{e.timestamp ? e.timestamp.replace('T', ' ') : 'Unknown time'}{e.filename ? ` · ${e.filename}` : ''}</div>
									</div>
								</div>
							{/each}
						</div>
					{:else}
						<p class="text-muted-foreground text-sm">No print errors recorded.</p>
					{/if}
				</section>

				<section class="space-y-2">
					<h3 class="text-muted-foreground text-xs font-medium uppercase tracking-wider">Error code reference</h3>
					{#if codes.length}
						<Input type="search" inputmode="numeric" placeholder="Search by code number…" bind:value={search} />
						<div class="divide-y rounded-lg border">
							{#each shown as c (c.code)}
								<details class="group" open={isCode(c)} use:focusCode={isCode(c)}>
									<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 p-3 text-sm {isCode(c) ? 'bg-primary/10' : ''}">
										<span class="w-12 font-mono font-semibold">{c.code}</span>
										<span class="flex-1">{c.message || 'Unknown code'}</span>
										<ChevronRight class="text-muted-foreground size-4 transition-transform group-open:rotate-90" />
									</summary>
									<div class="space-y-1.5 px-3 pb-3 pl-[4.25rem] text-sm">
										<div><span class="text-muted-foreground">Category:</span> {CATEGORY[c.category ?? ''] || c.category || 'Unknown'}</div>
										<div><span class="text-muted-foreground">What it means:</span> {c.message || 'Not described yet.'}</div>
										{#if c.action}<div><span class="text-muted-foreground">Fix tip:</span> {c.action}</div>{/if}
										<div class="text-muted-foreground text-xs">
											{c.action ? 'Know more about this one, or found a different fix?' : 'No fix tip for this one yet — know what causes or fixes it?'}
											<a href={issueUrl(c)} target="_blank" rel="noopener" class="text-primary hover:underline">Tell us on GitHub</a>
										</div>
									</div>
								</details>
							{/each}
							{#if !shown.length}<p class="text-muted-foreground p-3 text-sm">No code matches that number.</p>{/if}
						</div>
					{:else}
						<p class="text-muted-foreground text-sm">No error code reference for this printer type yet.</p>
					{/if}
				</section>
			{/if}
		</div>
	</Dialog.Content>
</Dialog.Root>
