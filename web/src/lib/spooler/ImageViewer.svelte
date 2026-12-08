<script lang="ts">
	// The picture viewer (viewer.svelte.ts): a dialog over the page, like the
	// start dialog. Arrow keys or the buttons step through several pictures.
	import * as Dialog from '$lib/components/ui/dialog/index.js';
	import { Button } from '$lib/components/ui/button/index.js';
	import { ChevronLeft, ChevronRight, ExternalLink } from '@lucide/svelte';
	import { viewer } from './viewer.svelte';

	const pic = $derived(viewer.pictures[viewer.index]);
	const many = $derived(viewer.pictures.length > 1);
	function key(e: KeyboardEvent) {
		if (!pic || !many) return;
		if (e.key === 'ArrowLeft') viewer.step(-1);
		if (e.key === 'ArrowRight') viewer.step(1);
	}
</script>

<svelte:window onkeydown={key} />

<Dialog.Root open={!!pic} onOpenChange={(o) => !o && viewer.close()}>
	<Dialog.Content class="sm:max-w-3xl">
		{#if pic}
			<Dialog.Header>
				<Dialog.Title class="break-all">{pic.alt}</Dialog.Title>
				{#if many}<Dialog.Description>{viewer.index + 1} of {viewer.pictures.length}</Dialog.Description>{/if}
			</Dialog.Header>
			<img src={pic.src} alt={pic.alt} class="bg-muted mx-auto max-h-[70vh] w-full rounded-lg object-contain" />
			<Dialog.Footer class="flex-row items-center justify-between sm:justify-between">
				<div class="flex gap-1.5">
					{#if many}
						<Button variant="secondary" size="icon" aria-label="Previous picture" onclick={() => viewer.step(-1)}><ChevronLeft /></Button>
						<Button variant="secondary" size="icon" aria-label="Next picture" onclick={() => viewer.step(1)}><ChevronRight /></Button>
					{/if}
				</div>
				<Button variant="ghost" size="sm" href={pic.src} target="_blank" rel="noopener"><ExternalLink />Open full size</Button>
			</Dialog.Footer>
		{/if}
	</Dialog.Content>
</Dialog.Root>
