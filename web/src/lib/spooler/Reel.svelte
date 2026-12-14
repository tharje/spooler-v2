<script lang="ts">
	let { pct, color, label, size = 44 }: { pct: number; color: string | null; label: string; size?: number } = $props();
	const r = 17, c = 2 * Math.PI * r;
</script>

<svg width={size} height={size} viewBox="0 0 44 44" class="shrink-0">
	<circle cx="22" cy="22" r={r} fill="none" stroke="currentColor" stroke-width="6" class="text-muted" />
	<circle cx="22" cy="22" r={r} fill="none" stroke-width="6" stroke-linecap="round" class="reel" style:--swatch={color}
		stroke-dasharray={`${(c * pct) / 100} ${c}`} transform="rotate(-90 22 22)" />
	<circle cx="22" cy="22" r="9" class="fill-card" />
	<text x="22" y="26" text-anchor="middle" class="fill-foreground text-2xs font-semibold">{label}</text>
</svg>
