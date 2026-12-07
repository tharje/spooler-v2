<script lang="ts">
	import * as Dialog from '$lib/components/ui/dialog/index.js';

	let { open = $bindable(false), changelog }: { open: boolean; changelog: { version: string; date: string; changes: string[] }[] } = $props();
</script>

<Dialog.Root bind:open>
	<Dialog.Content class="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
		<Dialog.Header>
			<Dialog.Title>What's new</Dialog.Title>
			<Dialog.Description>Release notes for every version.</Dialog.Description>
		</Dialog.Header>
		<div class="space-y-6">
			{#each changelog as e (e.version)}
				<section>
					<div class="mb-2 flex items-baseline gap-3"><span class="text-primary font-semibold">v{e.version}</span><span class="text-muted-foreground text-xs">{e.date}</span></div>
					<ul class="text-muted-foreground list-disc space-y-1.5 pl-5 text-sm">
						{#each e.changes as c, i (i)}<li>{c}</li>{/each}
					</ul>
				</section>
			{/each}
		</div>
	</Dialog.Content>
</Dialog.Root>
