<script lang="ts">
	// One print, as _renderPrintDetail() in the previous interface: the picture
	// taken when it ended, its reference number (editable), what is known about
	// it, and its pauses. The print is /stats/print?id=<history id>.
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronLeft, ImageOff, TriangleAlert } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { history } from '#lib/spooler/history.svelte.js';
	import { viewer } from '#lib/spooler/viewer.svelte.js';
	import { spoolName } from '#lib/spooler/spools.js';
	import { categoryLabel, duration, initiatorLabel } from '#lib/spooler/view.js';
	import ResultBadge from '#lib/spooler/ResultBadge.svelte';
	import PluginItem from '#lib/spooler/PluginItem.svelte';
	import { kvRows } from '#lib/spooler/plugin-ui.js';
	import { pluginUi } from '#lib/spooler/plugin-ui.svelte.js';
	import { endStateOf, estimateText, layerText, num, people, stopCause } from '#lib/spooler/stats.js';

	const id = $derived(page.url.searchParams.get('id') ?? '');
	$effect(() => {
		if (!history.loaded) history.load();
	});
	const e = $derived(history.list.find((x) => x.id === id));
	const pictures = $derived(live.enabled('print_snapshot'));
	const when = (ts: string | null | undefined) => (ts ? ts.replace('T', ' ').slice(0, 16) : '—');

	let reference = $state('');
	let saving = $state(false);
	// The field follows the print until you start typing in it.
	let shownFor = '';
	$effect(() => {
		if (e && shownFor !== e.id) {
			shownFor = e.id;
			reference = e.reference ?? '';
		}
	});

	async function saveReference() {
		if (!e) return;
		saving = true;
		try {
			const r = await fetch(`/api/history/${encodeURIComponent(e.id)}`, {
				method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ reference })
			});
			const d = await r.json().catch(() => ({}));
			if (!r.ok) {
				toast.error(d.error || 'Could not save the reference');
				return;
			}
			// The live "history_update" updates the list; the field shows what the server kept.
			reference = d.reference ?? '';
			toast.success(d.reference ? `Reference saved: ${d.reference}` : 'Reference cleared');
		} catch (err) {
			toast.error(`Could not save the reference: ${(err as Error).message}`);
		} finally {
			saving = false;
		}
	}

	const facts = $derived.by(() => {
		if (!e) return [];
		const f: [string, string][] = [
			['Printer', e.printer_name || '—'],
			['Started', when(e.started_at)],
			['Ended', when(e.timestamp)],
			['Print time', duration(e.print_time_s)],
			...(estimateText(e) ? [['Estimate', estimateText(e) as string] as [string, string]] : []),
			['Filament', `${num((e.filament_mm || 0) / 1000, 2)} m · ${num(e.filament_g, 1)} g`]
		];
		const layers = layerText(e);
		if (layers) f.push(['Layers', layers.replace('/', ' / ')]);
		f.push(...people(e));
		if (e.verdict) f.push(['Checked', e.verdict === 'ok' ? 'Came out fine' : "Didn't come out right"]);
		if (e.project) f.push(['Project', e.project]);
		if (e.note) f.push(['Queue note', e.note]);
		if (e.material || e.vendor) f.push(['Material', [e.vendor, e.material].filter(Boolean).join(' ')]);
		if (e.spools?.length) {
			const names = e.spools.map((sp) => {
				const s = live.spools.find((x) => x.id === sp.id);
				return `${s ? spoolName(s) : `Spool #${sp.id}`}: ${num(sp.g, 1)} g`;
			});
			f.push([e.spools.length > 1 ? 'Spools used' : 'Spool', names.join('\n')]);
		}
		return f;
	});
	const cause = $derived(e ? stopCause(e) : null);
	const pluginFacts = $derived(kvRows(pluginUi.of('print.page.facts', id)));
	const pluginSections = $derived(pluginUi.of('print.page.section', id));
</script>

<svelte:head><title>{e?.filename || 'Print'} · Stats · Spooler</title></svelte:head>

<Button variant="ghost" size="sm" href={resolve('/stats')} class="-ml-2 mb-2 self-start"><ChevronLeft />Prints</Button>

{#if !e}
	<p class="text-muted-foreground text-sm" role="status" aria-live="polite">
		{!history.loaded ? (history.failed ? 'Could not load the prints.' : 'Loading…') : 'This print is not in the history (any more).'}
	</p>
{:else}
	<div class="mb-3 flex flex-wrap items-center gap-2">
		<h1 class="text-lg font-semibold break-all">{e.filename || 'Unnamed print'}</h1>
		<ResultBadge state={endStateOf(e)} />
	</div>

	<div class="grid items-start gap-4 lg:grid-cols-[minmax(0,32rem)_minmax(0,1fr)]">
		{#if pictures && e.snapshot}
			<button type="button" class="overflow-hidden rounded-xl border" title="Show larger" aria-label="Show the picture larger"
				onclick={() => viewer.open([{ src: `/api/snapshot/${encodeURIComponent(e.id)}`, alt: `Picture of ${e.filename || 'the print'} when it ended` }])}>
				<img src="/api/snapshot/{encodeURIComponent(e.id)}" alt="" class="block aspect-4/3 w-full object-cover" />
			</button>
		{:else}
			<div class="bg-muted text-muted-foreground grid aspect-4/3 place-items-center rounded-xl border text-sm">
				<span class="flex items-center gap-2"><ImageOff class="size-4" aria-hidden="true" />No picture was saved for this print</span>
			</div>
		{/if}

		<div class="grid gap-3">
			<form class="flex items-end gap-2" onsubmit={(ev) => { ev.preventDefault(); saveReference(); }}>
				<div class="grid gap-1.5">
					<Label for="print-ref">Reference number</Label>
					<Input id="print-ref" bind:value={reference} maxlength={40} placeholder="e.g. 042" class="w-40" />
				</div>
				<Button type="submit" disabled={saving}>Save</Button>
			</form>

			<Card.Root class="py-4">
				<Card.Content class="px-4">
					<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
						{#each facts as [k, v] (k)}<dt class="text-muted-foreground">{k}</dt><dd class="whitespace-pre-line">{v}</dd>{/each}
						{#if cause}
							<dt class="text-muted-foreground">Cause</dt>
							<dd class="flex items-start gap-1.5 {endStateOf(e) === 'error' ? 'text-danger' : ''}">
								{#if endStateOf(e) === 'error'}<TriangleAlert class="mt-0.5 size-4 shrink-0" aria-hidden="true" />{/if}{cause}
							</dd>
						{/if}
						{#each pluginFacts as row, i (i)}
							<dt class="text-muted-foreground break-words">{row.label}</dt>
							<dd class="break-words whitespace-pre-line">{row.value}</dd>
						{/each}
					</dl>
				</Card.Content>
			</Card.Root>

			{#each pluginSections as item (item.plugin_id)}
				<Card.Root class="gap-2 py-4">
					<Card.Content class="px-4">
						<PluginItem {item} />
					</Card.Content>
				</Card.Root>
			{/each}

			{#if e.pauses?.length}
				<Card.Root class="gap-2 py-4">
					<Card.Header class="px-4"><Card.Title>Pauses ({e.pauses.length})</Card.Title></Card.Header>
					<Card.Content class="px-4">
						<ul class="divide-y text-sm">
							{#each e.pauses as p, i (i)}
								{@const who = initiatorLabel(p.initiated_by) ?? p.initiated_by}
								<li class="flex gap-3 py-1.5">
									<span class="text-muted-foreground w-11 shrink-0 tabular-nums">{when(p.since).slice(11)}</span>
									<span>{p.duration_s != null ? `${duration(p.duration_s)} — ` : ''}{categoryLabel(p.category) ?? p.category ?? 'Paused'}{who ? ` (${who})` : ''}</span>
								</li>
							{/each}
						</ul>
					</Card.Content>
				</Card.Root>
			{/if}
		</div>
	</div>
{/if}
