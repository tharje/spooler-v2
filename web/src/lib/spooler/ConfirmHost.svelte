<script lang="ts">
	import * as AlertDialog from '$lib/components/ui/alert-dialog/index.js';
	import { buttonVariants } from '$lib/components/ui/button/index.js';
	import { confirmer } from './confirm.svelte';

	const q = $derived(confirmer.current);
</script>

<!-- A question can come from inside another dialog (a card opened from the
     queue's Inbox), so it sits a layer above every other dialog. -->
<AlertDialog.Root open={!!q} onOpenChange={(open) => !open && confirmer.answer(false)}>
	<AlertDialog.Portal><AlertDialog.Overlay class="z-[60]" /></AlertDialog.Portal>
	<AlertDialog.Content class="z-[61]">
		<AlertDialog.Header>
			<AlertDialog.Title>{q?.title}</AlertDialog.Title>
			{#if q?.description}<AlertDialog.Description>{q.description}</AlertDialog.Description>{/if}
		</AlertDialog.Header>
		<AlertDialog.Footer>
			<AlertDialog.Cancel onclick={() => confirmer.answer(false)}>Cancel</AlertDialog.Cancel>
			<AlertDialog.Action class={buttonVariants({ variant: q?.destructive ? 'destructive' : 'default' })} onclick={() => confirmer.answer(true)}>
				{q?.action ?? 'OK'}
			</AlertDialog.Action>
		</AlertDialog.Footer>
	</AlertDialog.Content>
</AlertDialog.Root>
