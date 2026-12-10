<script lang="ts">
	// Reads a spool's barcode with the camera, like openScanner() in
	// the previous interface, with html5-qrcode (loaded only when it opens). The
	// live camera needs HTTPS; without it, or without a camera, a photo of the
	// barcode is read instead.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { toast } from 'svelte-sonner';
	import { Camera, CircleAlert } from '@lucide/svelte';

	let { open = $bindable(false), onread }: { open?: boolean; onread: (code: string) => void } = $props();

	const REGION = 'spool-scanner-region';
	let problem = $state<{ msg: string; sub: string; photo: boolean } | null>(null);
	let photoInput = $state<HTMLInputElement | null>(null);
	type Scanner = { start: (...a: unknown[]) => Promise<unknown>; stop: () => Promise<unknown>; clear: () => void; scanFile: (f: File, show: boolean) => Promise<string> };
	let live: Scanner | null = null;

	// Stopping a scanner that never got going throws, sometimes at once and
	// sometimes later: either way there is nothing left to stop.
	function stop() {
		const s = live;
		live = null;
		if (!s) return;
		const clear = () => {
			try {
				s.clear();
			} catch {
				/* already cleared */
			}
		};
		try {
			Promise.resolve(s.stop()).catch(() => {}).finally(clear);
		} catch {
			clear();
		}
	}

	async function start() {
		problem = null;
		if (!window.isSecureContext) {
			problem = { msg: 'The live scanner needs HTTPS', sub: 'Take a photo of the barcode instead, or type the code.', photo: true };
			return;
		}
		const { Html5Qrcode } = await import('html5-qrcode');
		// A computer with no camera can leave start() hanging: give up after a while.
		let timedOut = false;
		const giveUp = setTimeout(() => {
			timedOut = true;
			stop();
			problem = { msg: 'No camera found on this device', sub: 'Type the code instead.', photo: false };
		}, 5000);
		try {
			live = new Html5Qrcode(REGION, { verbose: false }) as unknown as Scanner;
			await live.start({ facingMode: 'environment' }, { fps: 10, qrbox: { width: 280, height: 100 } }, (text: string) => {
				clearTimeout(giveUp);
				open = false;
				onread(text);
			}, () => {});
			clearTimeout(giveUp);
		} catch (e) {
			clearTimeout(giveUp);
			if (timedOut) return;
			stop();
			const notFound = (e as { name?: string })?.name === 'NotFoundError';
			problem = { msg: notFound ? 'No camera found on this device' : 'The camera is not available', sub: 'Take a photo of the barcode instead, or type the code.', photo: true };
		}
	}

	async function fromPhoto(file: File) {
		try {
			const { Html5Qrcode } = await import('html5-qrcode');
			const reader = new Html5Qrcode(`${REGION}-file`, { verbose: false }) as unknown as Scanner;
			const text = await reader.scanFile(file, false);
			open = false;
			onread(text);
		} catch {
			toast.error('No barcode found in the picture. Try again.');
		}
	}

	$effect(() => {
		if (open) queueMicrotask(start);
		else stop();
		return stop;
	});
</script>

<Dialog.Root bind:open>
	<Dialog.Content class="sm:max-w-lg">
		<Dialog.Header>
			<Dialog.Title>Scan the barcode</Dialog.Title>
			{#if !problem}<Dialog.Description>Hold the barcode steady in the frame.</Dialog.Description>{/if}
		</Dialog.Header>
		<div id={REGION} class="bg-muted overflow-hidden rounded-lg {problem ? 'hidden' : 'min-h-48'}"></div>
		<div id="{REGION}-file" class="hidden"></div>
		{#if problem}
			<div class="text-muted-foreground grid justify-items-center gap-1.5 py-4 text-center text-sm">
				<CircleAlert class="size-8" />
				<p class="text-foreground font-medium">{problem.msg}</p>
				<p>{problem.sub}</p>
			</div>
		{/if}
		<input bind:this={photoInput} type="file" accept="image/*" capture="environment" hidden onchange={(e) => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ''; if (f) fromPhoto(f); }} />
		<Dialog.Footer>
			{#if problem?.photo}<Button onclick={() => photoInput?.click()}><Camera />Take a photo</Button>{/if}
			<Button variant="secondary" onclick={() => (open = false)}>Close</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
