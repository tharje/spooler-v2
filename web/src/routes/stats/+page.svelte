<script lang="ts">
	// Stats & history, as the previous interface: an overview of a period (totals,
	// a chart per day, week or month, filament by material and printer, how
	// prints ended and why they stopped) and the list of every print in it.
	// The numbers come from /api/stats; the list is /api/history, filtered here.
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import * as ToggleGroup from '#lib/components/ui/toggle-group/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { ChartColumn, Download, Search } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { history } from '#lib/spooler/history.svelte.js';
	import { stats } from '#lib/spooler/stats.svelte.js';
	import { categoryLabel, duration } from '#lib/spooler/view.js';
	import BarChart from '#lib/spooler/BarChart.svelte';
	import BarList from '#lib/spooler/BarList.svelte';
	import PrintRow from '#lib/spooler/PrintRow.svelte';
	import ResultBadge from '#lib/spooler/ResultBadge.svelte';
	import { bucketTitle, filterPrints, num, pctText, printsSummary, weight, type EndState, type Metric, type Range } from '#lib/spooler/stats.js';

	// The short label is for a phone, where five long ones don't fit in a row.
	const RANGES: [Range, string, string][] = [['7', '7 days', '7 d'], ['30', '30 days', '30 d'], ['365', '12 months', '12 mo'], ['all', 'All', 'All'], ['custom', 'Custom', 'Custom']];
	const METRICS: [Metric, string, string][] = [['grams', 'Filament', 'Filament (g)'], ['prints', 'Prints', 'Prints'], ['hours', 'Time', 'Print time (h)']];

	const on = $derived(live.enabled('statistics'));
	const printerList = $derived(Object.values(live.printers));
	const printerLabel = $derived(stats.printer ? (live.printers[stats.printer]?.name ?? stats.printer) : 'All printers');
	const csvHref = $derived(`/api/history.csv${stats.query ? `?${stats.query}` : ''}`);

	// The numbers follow the filters; the list loads once and then stays current.
	$effect(() => {
		const q = stats.query; // reload when the period or the printer changes
		if (on && q !== null) stats.load();
	});
	$effect(() => {
		if (on && stats.tab === 'prints' && !history.loaded) history.load();
	});

	const rows = $derived(filterPrints(history.list, stats.period, stats.printer, stats.search));
	const d = $derived(stats.data);
	const metricTitle = $derived(METRICS.find(([k]) => k === stats.metric)?.[2] ?? '');
	const RESULTS: [EndState, number][] = $derived(d ? [['complete', d.results.complete], ['cancelled', d.results.cancelled], ['error', d.results.error]] : []);
</script>

<svelte:head><title>Stats · Spooler</title></svelte:head>

<div class="flex flex-wrap items-start gap-3">
	<div class="flex-1">
		<h1 class="text-xl font-semibold">Stats</h1>
		<p class="text-muted-foreground text-sm">What your printers made, and every print.</p>
	</div>
	{#if on}
		<Button variant="outline" size="sm" href={csvHref} download="spooler-history.csv" title="Download the history in this period as a spreadsheet (CSV)">
			<Download />Export CSV
		</Button>
	{/if}
</div>

{#if !on}
	<Card.Root class="mt-4"><Card.Content class="text-muted-foreground text-sm">Statistics are turned off. An admin can turn them on in Settings → Features.</Card.Content></Card.Root>
{:else}
	<Tabs.Root bind:value={stats.tab} class="mt-4">
		<Tabs.List>
			<Tabs.Trigger value="overview">Overview</Tabs.Trigger>
			<Tabs.Trigger value="prints">Prints</Tabs.Trigger>
		</Tabs.List>

		<div class="mt-2 flex flex-wrap items-center gap-2">
			<ToggleGroup.Root type="single" variant="outline" size="sm" value={stats.range} onValueChange={(v) => v && stats.pickRange(v as Range)}
				aria-label="Period" class="w-full sm:w-auto">
				{#each RANGES as [k, label, short] (k)}<ToggleGroup.Item value={k} aria-label={label} class="flex-1 sm:flex-none"><span class="sm:hidden" aria-hidden="true">{short}</span><span class="hidden sm:inline">{label}</span></ToggleGroup.Item>{/each}
			</ToggleGroup.Root>
			<Select.Root type="single" bind:value={stats.printer}>
				<Select.Trigger size="sm" class="min-w-40 flex-1 sm:flex-none" aria-label="Printer">{printerLabel}</Select.Trigger>
				<Select.Content>
					<Select.Item value="">All printers</Select.Item>
					{#each printerList as p (p.id)}<Select.Item value={p.id}>{p.name || p.id}</Select.Item>{/each}
				</Select.Content>
			</Select.Root>
			{#if stats.tab === 'prints'}
				<label class="relative w-full sm:max-w-80 sm:flex-1">
					<span class="sr-only">Search prints</span>
					<Search class="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2" aria-hidden="true" />
					<Input type="search" bind:value={stats.search} placeholder="Search file, reference, project, note" class="h-8 pl-8" />
				</label>
			{/if}
		</div>
		{#if stats.range === 'custom'}
			<div class="mt-2 flex flex-wrap gap-3">
				<Label class="text-sm font-normal">From <Input type="date" bind:value={stats.custom.from} class="h-8 w-auto" /></Label>
				<Label class="text-sm font-normal">To <Input type="date" bind:value={stats.custom.to} class="h-8 w-auto" /></Label>
			</div>
		{/if}

		<Tabs.Content value="overview" class="mt-3">
			{#if !d && stats.failed}
				<Card.Root><Card.Content class="text-muted-foreground text-sm">Could not load the statistics. <Button variant="link" class="h-auto p-0" onclick={() => stats.load()}>Try again</Button></Card.Content></Card.Root>
			{:else if !d}
				<p class="text-muted-foreground text-sm" role="status" aria-live="polite">Loading…</p>
			{:else if !d.prints}
				<Card.Root>
					<Card.Content class="text-muted-foreground grid justify-items-center gap-1 py-6 text-center text-sm">
						<ChartColumn class="size-7" aria-hidden="true" />
						<p class="text-foreground font-medium">No prints in this period.</p>
						<p>Pick a longer period, or another printer.</p>
					</Card.Content>
				</Card.Root>
			{:else}
				<!-- The last numbers stay while new ones load, dimmed. -->
				<div class="grid gap-3 transition-opacity {stats.loading ? 'opacity-50' : ''}" aria-busy={stats.loading}>
					<div class="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
						{#each [
							['Prints', num(d.prints), `${d.results.complete} finished · ${d.results.cancelled} stopped · ${d.results.error} failed`],
							['Success rate', d.success_rate == null ? '—' : `${num(d.success_rate)}%`, 'finished without being stopped'],
							['Print time', `${num(d.hours, d.hours >= 100 ? 0 : 1)} h`, d.avg_print_s ? `avg ${duration(d.avg_print_s)} per finished print` : ''],
							['Filament', weight(d.grams), 'includes stopped prints'],
							...(d.layers ? [['Layers printed', num(d.layers), 'across all prints in this period']] : [])
						] as [label, value, sub] (label)}
							<Card.Root class="gap-1 py-4">
								<Card.Content class="px-4">
									<div class="text-muted-foreground text-xs font-medium">{label}</div>
									<div class="text-xl font-semibold tabular-nums sm:text-2xl">{value}</div>
									{#if sub}<div class="text-muted-foreground text-xs">{sub}</div>{/if}
								</Card.Content>
							</Card.Root>
						{/each}
					</div>

					<Card.Root class="gap-3">
						<Card.Header class="flex flex-wrap items-center gap-2">
							<Card.Title class="mr-auto basis-full sm:basis-auto">{metricTitle} per {d.bucket}</Card.Title>
							<ToggleGroup.Root type="single" variant="outline" size="sm" value={stats.metric} onValueChange={(v) => v && (stats.metric = v as Metric)} aria-label="Show">
								{#each METRICS as [k, label] (k)}<ToggleGroup.Item value={k}>{label}</ToggleGroup.Item>{/each}
							</ToggleGroup.Root>
							<ToggleGroup.Root type="single" variant="outline" size="sm" value={stats.view} onValueChange={(v) => v && (stats.view = v as 'chart' | 'table')} aria-label="View">
								<ToggleGroup.Item value="chart">Chart</ToggleGroup.Item>
								<ToggleGroup.Item value="table">Table</ToggleGroup.Item>
							</ToggleGroup.Root>
						</Card.Header>
						<Card.Content>
							{#if stats.view === 'chart'}
								<BarChart series={d.series} bucket={d.bucket} metric={stats.metric} label="{metricTitle} per {d.bucket}" />
							{:else}
								<div class="max-h-80 overflow-auto">
									<table class="w-full text-sm tabular-nums">
										<caption class="sr-only">{metricTitle} per {d.bucket}: prints, filament and print time</caption>
										<thead class="text-muted-foreground"><tr class="border-b">
											<th class="py-2 pr-3 text-left font-medium">Period</th><th class="px-3 text-right font-medium">Prints</th>
											<th class="px-3 text-right font-medium">Filament (g)</th><th class="pl-3 text-right font-medium">Print time (h)</th>
										</tr></thead>
										<tbody>
											{#each d.series as b (b.key)}
												<tr class="border-b last:border-0">
													<td class="py-1.5 pr-3">{bucketTitle(b.key, d.bucket)}</td><td class="px-3 text-right">{num(b.prints)}</td>
													<td class="px-3 text-right">{num(b.grams, 1)}</td><td class="pl-3 text-right">{num(b.hours, 1)}</td>
												</tr>
											{/each}
										</tbody>
									</table>
								</div>
							{/if}
						</Card.Content>
					</Card.Root>

					<div class="grid gap-3 md:grid-cols-2">
						<BarList title="Filament by material" rows={Object.entries(d.by_material).map(([k, v]) => ({ label: k, value: v, text: `${num(v)} g` }))} />
						<BarList title="By printer" rows={Object.entries(d.by_printer).map(([k, v]) => ({
							label: k, value: v.grams, text: `${num(v.grams)} g`,
							sub: `${v.prints} prints · ${num(v.hours, 1)} h${v.layers ? ` · ${num(v.layers)} layers` : ''}` }))} />
						<Card.Root class="gap-3">
							<Card.Header><Card.Title>Results</Card.Title></Card.Header>
							<Card.Content class="grid gap-2">
								{#each RESULTS as [st, n] (st)}
									<div class="flex items-center gap-2 text-sm"><ResultBadge state={st} /><strong class="ml-auto tabular-nums">{n} ({num((100 * n) / d.prints)}%)</strong></div>
								{/each}
							</Card.Content>
						</Card.Root>
						{#if Object.keys(d.failure_reasons).length}
							<Card.Root class="gap-3">
								<Card.Header><Card.Title>Why prints stopped</Card.Title></Card.Header>
								<Card.Content class="grid gap-2">
									{#each Object.entries(d.failure_reasons).slice(0, 8) as [reason, n] (reason)}
										<div class="flex gap-2 text-sm"><span class="min-w-0 flex-1">{categoryLabel(reason) ?? reason}</span><strong class="tabular-nums">{n}</strong></div>
									{/each}
								</Card.Content>
							</Card.Root>
						{/if}
						{#if d.estimates?.prints}
							<Card.Root class="gap-3">
								<Card.Header>
									<Card.Title>Slicer estimate vs actual</Card.Title>
									<Card.Description>
										{d.estimates.median_pct != null && Math.round(d.estimates.median_pct) !== 0 ? `Prints took ${pctText(d.estimates.median_pct)} against the slicer's time` : "Prints took the slicer's time"} (median of {d.estimates.prints} finished without a pause).
									</Card.Description>
								</Card.Header>
								<Card.Content class="grid gap-2">
									{#each d.estimates.files as f (f.filename)}
										<div class="flex items-center gap-2 text-sm">
											<span class="min-w-0 flex-1">
												<span class="block truncate">{f.filename || 'Unnamed print'}</span>
												<span class="text-muted-foreground block text-xs tabular-nums">Slicer {duration(f.estimated_s)}, took {duration(f.actual_s)}{f.prints > 1 ? ` · average of ${f.prints} prints` : ''}</span>
											</span>
											<strong class="tabular-nums">{pctText(f.pct)}</strong>
										</div>
									{/each}
								</Card.Content>
							</Card.Root>
						{/if}
					</div>
				</div>
			{/if}
		</Tabs.Content>

		<Tabs.Content value="prints" class="mt-3">
			{#if !history.loaded}
				<p class="text-muted-foreground text-sm" role="status" aria-live="polite">{history.failed ? 'Could not load the prints.' : 'Loading…'}</p>
			{:else}
				<p class="text-muted-foreground mb-2 text-sm" role="status" aria-live="polite">
					{rows.length ? printsSummary(rows) : history.list.length ? 'No prints match.' : 'No prints logged yet.'}
				</p>
				<div class="grid gap-2">
					{#each rows as e (e.id)}<PrintRow {e} pictures={live.enabled('print_snapshot')} />{/each}
				</div>
			{/if}
		</Tabs.Content>
	</Tabs.Root>
{/if}
