<script lang="ts">
	// A queue project as a small button that filters by it, in one of the
	// theme's chart colours picked from its name (projectChart in queue.ts).
	import { projectChart } from './queue';

	let { name, on = false, onclick }: { name: string; on?: boolean; onclick?: () => void } = $props();

	// Written out in full so Tailwind sees every class.
	const TONE: Record<number, [string, string]> = {
		1: ['border-chart-1/45 bg-chart-1/15 text-chart-1', 'bg-chart-1 text-background'],
		2: ['border-chart-2/45 bg-chart-2/15 text-chart-2', 'bg-chart-2 text-background'],
		3: ['border-chart-3/45 bg-chart-3/15 text-chart-3', 'bg-chart-3 text-background'],
		4: ['border-chart-4/45 bg-chart-4/15 text-chart-4', 'bg-chart-4 text-background'],
		5: ['border-chart-5/45 bg-chart-5/15 text-chart-5', 'bg-chart-5 text-background']
	};
	const tone = $derived(TONE[projectChart(name)]);
</script>

<button type="button" class="rounded-full border px-2 py-px text-xs font-medium {on ? tone[1] : tone[0]}" title="Show only {name}" aria-pressed={on} {onclick}>{name}</button>
