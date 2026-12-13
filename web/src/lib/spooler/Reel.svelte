<script lang="ts">
	// The size may be a CSS length, so the card can scale a reel with its own width.
	let { pct, color, label, size = 44 }: { pct: number; color: string | null; label: string; size?: number | string } = $props();
	const dim = $derived(typeof size === 'number' ? `${size}px` : size);
	const r = 17, c = 2 * Math.PI * r;
</script>

<svg viewBox="0 0 44 44" class="shrink-0" style:width={dim} style:height={dim}>
	<circle cx="22" cy="22" r={r} fill="none" stroke="currentColor" stroke-width="6" class="text-muted" />
	<circle cx="22" cy="22" r={r} fill="none" stroke-width="6" stroke-linecap="round" class="reel" style:--swatch={color}
		stroke-dasharray={`${(c * pct) / 100} ${c}`} transform="rotate(-90 22 22)" />
	<circle cx="22" cy="22" r="9" class="fill-card" />
	<text x="22" y="26" text-anchor="middle" class="fill-foreground text-2xs font-semibold">{label}</text>
</svg>
