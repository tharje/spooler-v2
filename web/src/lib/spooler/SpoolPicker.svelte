<script lang="ts">
	import { hex, needsMidPrintChoice } from './view';
	// Assign the spool on a printer without a Canvas, or link one to a Canvas
	// slot. The material comes first, then the spools of that material (#94).
	// A slot Canvas auto-link asks about shows only the spools that match it.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import * as AlertDialog from '#lib/components/ui/alert-dialog/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Check, ChevronLeft, ChevronRight, CircleOff } from '@lucide/svelte';
	import { live } from './live.svelte';
	import type { Printer, Spool } from './types';

	const pick = $derived(live.picker);
	const printer = $derived(pick ? live.printers[pick.printerId] : undefined);
	const isTray = $derived(pick?.trayId != null);
	let material = $state<string | null>(null);
	let all = $state(false);
	let midPrint = $state<number | null>(null); // a mid-print link waiting for its answer
	$effect(() => {
		if (!pick) {
			material = null; // start at the materials each time it opens
			all = false;
			midPrint = null;
		}
	});
	const ask = $derived(isTray && printer && !all ? (printer.tray_choices?.[String(pick!.trayId)] ?? []) : []);

	const byName = (p: Printer | undefined) => (s: Spool) => !!p && (s.location === p.name || s.location === p.id);
	const printerAt = (loc: string | null | undefined) =>
		loc ? Object.values(live.printers).find((p) => p.id === loc || p.name === loc) : undefined;

	const current = $derived.by(() => {
		if (!pick || !printer) return null;
		if (isTray) return live.trayMap[pick.printerId]?.[String(pick.trayId)] ?? printer.tray_spools?.find((t) => t.tray_id === pick.trayId)?.spool_id ?? null;
		return live.spools.find(byName(printer))?.id ?? null;
	});

	const materialOf = (s: Spool) => (s.filament?.material ?? '').trim() || 'Other';
	const groups = $derived.by(() => {
		const m = new Map<string, Spool[]>();
		for (const s of live.spools) m.set(materialOf(s), [...(m.get(materialOf(s)) ?? []), s]);
		const names = [...m.keys()].sort((a, b) => Number(a === 'Other') - Number(b === 'Other') || a.localeCompare(b, undefined, { sensitivity: 'base' }));
		return names.map((n) => [n, m.get(n)!] as const);
	});
	const currentMaterial = $derived(live.spools.find((s) => s.id === current) ? materialOf(live.spools.find((s) => s.id === current)!) : null);
	const showMaterials = $derived(!ask.length && groups.length > 1 && material == null);
	const shown = $derived(
		ask.length ? live.spools.filter((s) => ask.includes(s.id)) : groups.length > 1 ? (groups.find(([n]) => n === material)?.[1] ?? []) : live.spools
	);

	// A spool feeding a printer right now can't be moved: unload it first.
	const activeOn = (s: Spool) =>
		Object.values(live.printers).find((p) => {
			const t = p.canvas?.active_tray ?? -1;
			return t >= 0 && (live.trayMap[p.id]?.[String(t)] ?? p.tray_spools?.find((x) => x.tray_id === t)?.spool_id) === s.id;
		});

	const name = (s: Spool) => [s.filament?.vendor?.name, s.filament?.material, s.filament?.name].filter(Boolean).join(' ') || `Spool ${s.id}`;
	const left = (s: Spool) => Math.round(s.remaining_weight ?? 0);
	const pct = (s: Spool) => {
		const t = Math.round(s.initial_weight ?? 1000);
		return t > 0 ? Math.round((left(s) / t) * 100) : 0;
	};

	async function commit(spoolId: number | null, mode: 'correct' | 'swap') {
		if (!pick) return;
		const ok = isTray
			? live.linkTray(pick.printerId, pick.trayId!, spoolId, mode)
			: await live.assignSpool(pick.printerId, spoolId);
		if (ok) live.picker = null;
	}

	async function choose(spoolId: number | null) {
		if (!pick) return;
		// A different spool on the active tray during a print is either a
		// correction or a physical swap. We cannot tell which; ask.
		if (isTray && printer && needsMidPrintChoice(printer, pick.trayId!, current, spoolId)) {
			midPrint = spoolId;
			return;
		}
		await commit(spoolId, 'correct');
	}

	async function answerMidPrint(mode: 'correct' | 'swap') {
		const chosen = midPrint;
		midPrint = null;
		if (chosen != null) await commit(chosen, mode);
	}
</script>

<Dialog.Root open={!!pick} onOpenChange={(o) => !o && (live.picker = null)}>
	<Dialog.Content class="max-h-[80vh] overflow-y-auto sm:max-w-lg">
		<Dialog.Header>
			<Dialog.Title>{isTray ? `Link spool – ${printer?.name} · Slot ${(pick?.trayId ?? 0) + 1}` : `Assign spool – ${printer?.name}`}</Dialog.Title>
			<Dialog.Description>{ask.length ? "Which of these spools is in the slot?" : showMaterials ? 'Pick the material first.' : material ? `Spools of ${material}` : 'Pick the spool.'}</Dialog.Description>
		</Dialog.Header>

		<div class="space-y-1.5">
			{#if ask.length || showMaterials || groups.length <= 1}
				<button class="hover:bg-accent flex w-full items-center gap-3 rounded-lg border p-3 text-left {current == null ? 'border-primary/60 bg-primary/10' : ''}" onclick={() => choose(null)}>
					<CircleOff class="text-muted-foreground size-5" />
					<span class="flex-1 text-sm">{isTray ? 'None – unlink' : 'None – unassign'}</span>
					{#if current == null}<Check class="text-primary size-4" />{/if}
				</button>
			{:else}
				<button class="hover:bg-accent flex w-full items-center gap-3 rounded-lg border p-3 text-left" onclick={() => (material = null)}>
					<ChevronLeft class="size-4" />
					<span class="flex-1 text-sm">Materials <span class="text-muted-foreground">· {material}</span></span>
				</button>
			{/if}

			{#if showMaterials}
				{#each groups as [m, list] (m)}
					<button class="hover:bg-accent flex w-full items-center gap-3 rounded-lg border p-3 text-left {m === currentMaterial ? 'border-primary/60 bg-primary/10' : ''}" onclick={() => (material = m)}>
						<div class="min-w-0 flex-1">
							<div class="text-sm font-medium">{m} <span class="text-muted-foreground font-normal">({list.length})</span></div>
							<div class="mt-1.5 flex flex-wrap gap-1">
								{#each list.slice(0, 12) as s (s.id)}<span class="swatch size-3" style:--swatch={hex(s.filament?.color_hex)}></span>{/each}
							</div>
						</div>
						<ChevronRight class="text-muted-foreground size-4" />
					</button>
				{/each}
			{:else}
				{#each shown as s (s.id)}
					{@const busy = activeOn(s)}
					{@const elsewhere = s.location && printerAt(s.location)?.id !== pick?.printerId ? printerAt(s.location) : undefined}
					{@const selected = s.id === current}
					<button
						class="hover:bg-accent flex w-full items-center gap-3 rounded-lg border p-3 text-left disabled:pointer-events-none disabled:opacity-50 {selected ? 'border-primary/60 bg-primary/10' : ''}"
						disabled={!!busy}
						title={busy ? `Loaded on ${busy.name}: unload the filament before reassigning` : undefined}
						onclick={() => choose(s.id)}
					>
						<span class="swatch size-5 shrink-0" style:--swatch={hex(s.filament?.color_hex)}></span>
						<div class="min-w-0 flex-1">
							<div class="truncate text-sm font-medium">{name(s)}</div>
							<div class="text-muted-foreground text-xs">
								#{s.id}{s.location && !printerAt(s.location) ? ` · ${s.location}` : ''} · {left(s)} g ({pct(s)}%)
							</div>
						</div>
						{#if busy}<Badge variant="secondary">Active · {busy.name}</Badge>
						{:else if elsewhere}<Badge variant="outline">On · {elsewhere.name}</Badge>{/if}
						{#if selected}<Check class="text-primary size-4" />{/if}
					</button>
				{/each}
				{#if ask.length}
					<button class="hover:bg-accent flex w-full items-center gap-3 rounded-lg border p-3 text-left" onclick={() => (all = true)}>
						<span class="flex-1 text-sm">All spools</span>
						<ChevronRight class="text-muted-foreground size-4" />
					</button>
				{/if}
			{/if}
		</div>
	</Dialog.Content>
</Dialog.Root>

<AlertDialog.Root open={midPrint != null} onOpenChange={(open) => !open && (midPrint = null)}>
	<AlertDialog.Portal>
		<AlertDialog.Overlay class="z-[62]" />
		<AlertDialog.Content class="z-[63]">
			<AlertDialog.Header>
				<AlertDialog.Title>What happened to the spool?</AlertDialog.Title>
				<AlertDialog.Description>
					A print is running in this slot. If the old link was wrong, the whole print is charged to this
					spool. If you changed the spool, only the rest of the print is.
				</AlertDialog.Description>
			</AlertDialog.Header>
			<AlertDialog.Footer>
				<AlertDialog.Cancel onclick={() => (midPrint = null)}>Cancel</AlertDialog.Cancel>
				<button class={buttonVariants({ variant: 'secondary' })} onclick={() => answerMidPrint('swap')}>
					I changed the spool
				</button>
				<AlertDialog.Action class={buttonVariants()} onclick={() => answerMidPrint('correct')}>
					The old link was wrong
				</AlertDialog.Action>
			</AlertDialog.Footer>
		</AlertDialog.Content>
	</AlertDialog.Portal>
</AlertDialog.Root>
