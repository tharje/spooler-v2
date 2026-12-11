<script lang="ts">
	// Where a request is on its way to done, like _reqStepsHtml() in
	// the previous interface: the stages passed (with a tick), the one it is at,
	// and those still to come. A declined request shows only that.
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Check, ChevronRight } from '@lucide/svelte';
	import { requestSteps } from './requests';

	let { stage }: { stage: string } = $props();

	const steps = $derived(requestSteps(stage));
	const now = $derived(steps.find((s) => s.at === 'now' || s.at === 'declined'));
</script>

<ol class="flex flex-wrap items-center gap-1" aria-label="Stage: {now?.label ?? stage}">
	{#each steps as s, i (s.label)}
		{#if i}<li aria-hidden="true" class="text-muted-foreground/60"><ChevronRight class="size-3" /></li>{/if}
		<li aria-current={s.at === 'now' ? 'step' : undefined}>
			{#if s.at === 'past'}
				<Badge class="bg-success/15 text-success"><Check />{s.label}</Badge>
			{:else if s.at === 'now'}
				<Badge>{s.label}</Badge>
			{:else if s.at === 'declined'}
				<Badge class="bg-danger/15 text-danger">{s.label}</Badge>
			{:else}
				<Badge variant="outline" class="text-muted-foreground">{s.label}</Badge>
			{/if}
		</li>
	{/each}
</ol>
