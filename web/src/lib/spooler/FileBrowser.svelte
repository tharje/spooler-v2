<script lang="ts">
	// The files on a printer: print one (with options), queue it, delete it, or
	// upload a new one. Like the file browser in the previous interface.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { toast } from 'svelte-sonner';
	import { FileText, Folder, RefreshCw, Upload, LoaderCircle } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { ask } from './confirm.svelte';
	import type { PrinterFile } from './types';

	const p = $derived(live.filesFor ? live.printers[live.filesFor] : undefined);
	const uploadOn = $derived(live.enabled('file_upload'));
	const queueOn = $derived(live.enabled('job_queue'));

	let uploading = $state(false);
	let progress = $state(0);
	let status = $state<{ text: string; error: boolean } | null>(null);
	let startAfter = $state(false);
	let dragover = $state(false);
	let input = $state<HTMLInputElement | null>(null);
	const canUpload = $derived(!!p?.supports_upload && !uploading);
	// Starting right after the upload only makes sense on an idle printer.
	const canStart = $derived(canUpload && p?.state === 'idle');
	$effect(() => {
		if (!canStart) startAfter = false;
	});
	$effect(() => {
		if (!live.filesFor) status = null;
	});

	const size = (b?: number) =>
		!b ? '—' : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(1)} KB` : b < 1073741824 ? `${(b / 1048576).toFixed(1)} MB` : `${(b / 1073741824).toFixed(2)} GB`;
	const fileName = (f: PrinterFile) => f.name || f.path.split('/').pop() || f.path;

	function upload(file: File) {
		const printerId = live.filesFor;
		if (!printerId || !canUpload) return;
		const start = startAfter;
		uploading = true;
		progress = 0;
		status = { text: '0%', error: false };
		// XHR rather than fetch, for the upload progress.
		const xhr = new XMLHttpRequest();
		xhr.open('POST', `/api/upload/${encodeURIComponent(printerId)}?name=${encodeURIComponent(file.name)}&start=${start ? 1 : 0}`);
		xhr.setRequestHeader('Content-Type', 'application/octet-stream');
		xhr.upload.onprogress = (e) => {
			if (!e.lengthComputable) return;
			progress = Math.round((e.loaded / e.total) * 100);
			status = { text: progress < 100 ? `${progress}%` : 'Sending to printer…', error: false };
		};
		const done = (text: string, error: boolean) => {
			uploading = false;
			status = { text, error };
		};
		xhr.onload = () => {
			let body: { ok?: boolean; error?: string } = {};
			try {
				body = JSON.parse(xhr.responseText);
			} catch {}
			if (xhr.status === 200 && body.ok) {
				progress = 100;
				done(start ? 'Uploaded – print started' : 'Uploaded', false);
				toast(`Uploaded: ${file.name}`);
				if (live.filesFor === printerId) live.listFiles();
			} else done(body.error || `Upload failed (HTTP ${xhr.status})`, true);
		};
		xhr.onerror = () => done('Upload failed: network error', true);
		xhr.send(file);
	}

	async function remove(f: PrinterFile) {
		if (!(await ask({ title: `Delete "${fileName(f)}"?`, action: 'Delete', destructive: true }))) return;
		live.send({ action: 'delete_file', printer_id: live.filesFor, filename: f.path });
		toast(`Deleting: ${fileName(f)}`);
		setTimeout(() => live.listFiles(), 600);
	}

	async function queueNext(f: PrinterFile) {
		const r = await fetch('/api/queue/from-printer', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ printer_id: live.filesFor, filename: f.path })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Something went wrong');
		toast(`Queued: ${fileName(f)}`);
		live.loadQueue();
	}
</script>

<Dialog.Root open={!!p} onOpenChange={(o) => !o && (live.filesFor = null)}>
	<Dialog.Content class="flex max-h-[85vh] flex-col sm:max-w-2xl">
		<Dialog.Header>
			<Dialog.Title>Files – {p?.name}</Dialog.Title>
			<Dialog.Description>On the printer's storage.</Dialog.Description>
		</Dialog.Header>

		{#if uploadOn}
			<div
				role="region"
				aria-label="Upload"
				class="rounded-lg border border-dashed p-4 {dragover ? 'border-primary bg-primary/10' : ''} {canUpload ? '' : 'opacity-60'}"
				ondragenter={(e) => { e.preventDefault(); if (canUpload) dragover = true; }}
				ondragover={(e) => { e.preventDefault(); if (canUpload) dragover = true; }}
				ondragleave={() => (dragover = false)}
				ondrop={(e) => {
					e.preventDefault();
					dragover = false;
					const f = e.dataTransfer?.files[0];
					if (f && canUpload) upload(f);
				}}
			>
				<div class="flex flex-wrap items-center gap-3">
					<Button size="sm" disabled={!canUpload} onclick={() => input?.click()}><Upload />Upload</Button>
					<div class="flex items-center gap-2">
						<Checkbox id="upload-start" bind:checked={startAfter} disabled={!canStart} />
						<Label for="upload-start" class="text-sm">Start print after upload</Label>
					</div>
					<span class="text-muted-foreground text-xs">
						{p && !p.supports_upload ? p.upload_unsupported_reason || "Upload isn't supported for this printer." : 'or drop a .gcode file here'}
					</span>
					<input bind:this={input} type="file" accept=".gcode,.gco,.bgcode" class="hidden"
						onchange={(e) => { const f = e.currentTarget.files?.[0]; if (f) upload(f); e.currentTarget.value = ''; }} />
				</div>
				{#if status}
					<div class="mt-3 space-y-1">
						{#if uploading || progress}<Progress value={progress} class="h-1.5" />{/if}
						<p class="text-xs {status.error ? 'text-danger' : 'text-muted-foreground'}">{status.text}</p>
					</div>
				{/if}
			</div>
		{/if}

		<div class="-mx-6 min-h-24 flex-1 overflow-y-auto px-6">
			{#if live.files.loading}
				<p class="text-muted-foreground flex items-center gap-2 py-6 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading files…</p>
			{:else if live.files.error}
				<p class="py-6 text-sm text-danger">{live.files.error}</p>
			{:else if !live.files.list.length}
				<p class="text-muted-foreground py-6 text-sm">No files found on this printer.</p>
			{:else}
				<ul class="divide-y">
					{#each live.files.list as f (f.path)}
						<!-- On a phone the buttons go under the name, so the name can be read. -->
						<li class="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5 sm:flex-nowrap">
							{#if f.is_dir}<Folder class="text-muted-foreground size-4 shrink-0" />{:else}<FileText class="text-muted-foreground size-4 shrink-0" />{/if}
							<div class="min-w-0 flex-1 basis-[calc(100%-1.75rem)] sm:basis-auto">
								<div class="truncate text-sm" title={f.path}>{fileName(f)}</div>
								{#if !f.is_dir}<div class="text-muted-foreground text-xs">{size(f.size)}</div>{/if}
							</div>
							{#if !f.is_dir}
								<div class="ml-7 flex items-center gap-2 sm:ml-0">
									<Button size="sm" aria-label="Print {fileName(f)}" onclick={() => (live.printFile = f)}>Print</Button>
									{#if queueOn}<Button size="sm" variant="secondary" aria-label="Queue next: {fileName(f)}" title="Add to the print queue instead of starting it now" onclick={() => queueNext(f)}>Queue next</Button>{/if}
									<Button size="sm" variant="ghost" class="text-danger hover:text-danger/80" aria-label="Delete {fileName(f)}" onclick={() => remove(f)}>Delete</Button>
								</div>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</div>

		<Dialog.Footer>
			<Button variant="secondary" onclick={() => live.listFiles()}><RefreshCw />Refresh</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
