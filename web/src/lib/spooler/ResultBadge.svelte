<script lang="ts">
	// How a print ended, as a badge with an icon and a word, never colour alone.
	// `compact` shows only the icon (a narrow list); the word stays for screen readers.
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Check, Minus, TriangleAlert } from '@lucide/svelte';
	import type { EndState } from './stats';

	let { state, compact = false }: { state: EndState; compact?: boolean } = $props();

	const UI = {
		complete: { label: 'Finished', icon: Check, cls: 'bg-success/15 text-success' },
		cancelled: { label: 'Stopped', icon: Minus, cls: 'bg-secondary text-muted-foreground' },
		error: { label: 'Failed', icon: TriangleAlert, cls: 'bg-danger/15 text-danger' }
	};
	const ui = $derived(UI[state]);
</script>

<Badge class="shrink-0 border-transparent {ui.cls}" title={compact ? ui.label : undefined}>
	<ui.icon aria-hidden="true" />
	<span class={compact ? 'sr-only' : ''}>{ui.label}</span>
</Badge>
