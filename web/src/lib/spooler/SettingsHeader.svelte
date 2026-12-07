<script lang="ts">
	import { resolve } from '$app/paths';
	import { ChevronLeft } from '@lucide/svelte';
	import type { Snippet } from 'svelte';

	let { title, description, actions }: { title: string; description?: string; actions?: Snippet } = $props();
</script>

<svelte:head><title>{title} – Spooler</title></svelte:head>

<header class="mb-4 flex items-start gap-2 md:mb-6">
	<a href={resolve('/settings')} class="hover:bg-accent text-muted-foreground -ml-2 mt-0.5 grid size-8 shrink-0 place-items-center rounded-md" aria-label="Back to Settings"><ChevronLeft class="size-5" /></a>
	<div class="min-w-0 flex-1">
		<h1 class="text-xl font-semibold tracking-tight md:text-2xl">{title}</h1>
		{#if description}<p class="text-muted-foreground text-sm">{description}</p>{/if}
	</div>
	{@render actions?.()}
</header>
