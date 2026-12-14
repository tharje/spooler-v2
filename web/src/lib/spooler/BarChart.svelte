<script lang="ts">
	// The Stats page's bar chart, as _renderStatsChart() in the previous interface:
	// one series in the theme's primary colour, bars at most 24 px wide with a
	// rounded top, hairline grid lines. It is drawn at the card's real width, so
	// the text keeps its size on a phone. Every bar's slot can be hovered and
	// reached with Tab, and shows the day's three numbers; the table view
	// (the page's) has them all as text.
	import { axis, bucketLabel, bucketTitle, num, type Bucket, type Metric, type SeriesPoint } from './stats';

	let { series, bucket, metric, label }: { series: SeriesPoint[]; bucket: Bucket; metric: Metric; label: string } = $props();

	let width = $state(640);
	let active = $state<number | null>(null);

	const H = 230, L = 44, R = 8, T = 10, B = 26;
	const W = $derived(Math.max(300, Math.round(width)));
	const pw = $derived(W - L - R);
	const ph = H - T - B;
	const ax = $derived(axis(Math.max(0, ...series.map((b) => b[metric]))));
	const y = (v: number) => T + ph - (v / ax.top) * ph;
	const slot = $derived(pw / Math.max(1, series.length));
	const bw = $derived(Math.min(24, Math.max(3, slot * 0.62)));
	// Every nth label, so they never run into each other.
	const every = $derived(Math.max(1, Math.ceil(56 / slot)));

	function barPath(i: number, v: number): string {
		const cx = L + slot * i + slot / 2;
		const h = Math.max(2, (v / ax.top) * ph), x = cx - bw / 2, top = T + ph - h, r = Math.min(4, h, bw / 2);
		return `M${x},${T + ph} V${top + r} a${r},${r} 0 0 1 ${r},${-r} H${x + bw - r} a${r},${r} 0 0 1 ${r},${r} V${T + ph} Z`;
	}
	const facts = (b: SeriesPoint) => `${b.prints} prints, ${num(b.grams, 1)} g, ${num(b.hours, 1)} h`;

	let tipWidth = $state(170);
	// The tooltip's left edge: centred over the bar, kept inside the card.
	const tipX = $derived(active == null ? 0 : Math.min(Math.max(((L + slot * active + slot / 2) / W) * width - tipWidth / 2, 0), width - tipWidth));
</script>

<div class="relative" bind:clientWidth={width}>
	<svg viewBox="0 0 {W} {H}" class="block h-auto w-full" role="group" aria-label={label}>
		{#each ax.ticks as v (v)}
			<line x1={L} x2={W - R} y1={y(v)} y2={y(v)} class="stroke-border" />
			<text x={L - 6} y={y(v) + 4} text-anchor="end" class="fill-muted-foreground text-[11px]">{num(v, ax.step < 1 ? 1 : 0)}</text>
		{/each}
		{#each series as b, i (b.key)}
			{#if b[metric] > 0}
				<path d={barPath(i, b[metric])} class="fill-primary transition-opacity {active != null && active !== i ? 'opacity-45' : ''}" />
			{/if}
			{#if i % every === 0}
				<text x={L + slot * i + slot / 2} y={H - 8} text-anchor="middle" class="fill-muted-foreground text-[11px]">{bucketLabel(b.key, bucket)}</text>
			{/if}
		{/each}
		<!-- The hit areas: each bar's whole slot, full height, never just the painted bar. -->
		{#each series as b, i (b.key)}
			<!-- Focusable on purpose: a keyboard reaches each bar's numbers as a mouse does (WCAG 2.1.1). -->
			<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
			<rect x={L + slot * i} y={T} width={slot} height={ph} rx="4" tabindex="0" role="img"
				aria-label="{bucketTitle(b.key, bucket)}: {facts(b)}"
				class="fill-transparent outline-none focus-visible:stroke-ring focus-visible:stroke-2 {active === i ? 'stroke-ring stroke-2' : ''}"
				onpointerenter={() => (active = i)} onpointerleave={() => (active = null)}
				onfocus={() => (active = i)} onblur={() => (active = null)} />
		{/each}
	</svg>
	{#if active != null}
		{@const b = series[active]}
		<!-- Over the bar when there is room; under the chart on a phone, so it hides no bars. -->
		<div bind:clientWidth={tipWidth} aria-hidden="true" style:--x="{tipX}px"
			class="bg-card pointer-events-none min-w-40 rounded-lg border px-2.5 py-2 text-xs shadow-lg {width >= 480 ? 'chart-tip absolute top-0' : 'mt-2'}">
			<div class="mb-1 font-semibold">{bucketTitle(b.key, bucket)}</div>
			{#each [['Filament', `${num(b.grams, 1)} g`], ['Prints', num(b.prints)], ['Print time', `${num(b.hours, 1)} h`]] as [k, v] (k)}
				<div class="flex justify-between gap-3"><span>{k}</span><strong class="tabular-nums">{v}</strong></div>
			{/each}
		</div>
	{/if}
</div>
