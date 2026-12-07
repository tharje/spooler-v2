<script lang="ts">
	import './layout.css';
	import { Toaster } from '$lib/components/ui/sonner/index.js';
	import ConfirmHost from '$lib/spooler/ConfirmHost.svelte';
	import type { LayoutProps } from './$types';

	let { children }: LayoutProps = $props();
</script>

<Toaster position="bottom-center" richColors />
<ConfirmHost />

{@render children()}
