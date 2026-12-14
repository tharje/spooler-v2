<script lang="ts">
	// The size may be a CSS length, so the card can scale a reel with its own width.
	// pct null means the fill is unknown (a tray colour with no linked spool): a faint ring.
	// pct 0 is a known empty reel: no arc at all.
	let { pct, color, label, size = 44 }: { pct: number | null; color: string | null; label: string; size?: number | string } = $props();
	const dim = $derived(typeof size === 'number' ? `${size}px` : size);
	const r = 17, c = 2 * Math.PI * r;
</script>

<!-- The size is a CSS variable, so a length from data or a container never becomes an inline style. -->
<svg viewBox="0 0 44 44" class="reel-size shrink-0" style:--reel={dim}>
	<circle cx="22" cy="22" r={r} fill="none" stroke="currentColor" stroke-width="8" class="text-muted" />
	{#if pct === null}
		<circle cx="22" cy="22" r={r} fill="none" stroke-width="8" class="reel opacity-40" style:--swatch={color} />
	{:else if pct > 0}
		<circle cx="22" cy="22" r={r} fill="none" stroke-width="8" stroke-linecap="round" class="reel" style:--swatch={color}
			stroke-dasharray={`${(c * pct) / 100} ${c}`} transform="rotate(-90 22 22)" />
	{/if}
	<circle cx="22" cy="22" r="9" class="fill-card" />
	<text x="22" y="26" text-anchor="middle" class="fill-foreground text-2xs font-semibold">{label}</text>
</svg>

<style>
	.reel-size {
		width: var(--reel);
		height: var(--reel);
	}
</style>
