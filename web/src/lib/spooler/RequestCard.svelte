<script lang="ts">
	// A print request in the queue's Inbox, like reqInboxCardHtml() in
	// public/app-requests.js: approve or decline a new one (with an optional
	// note they see), then give an approved one its g-code, which puts it in
	// the queue, or link a job that is already there.
	import * as Card from '$lib/components/ui/card/index.js';
	import * as Dialog from '$lib/components/ui/dialog/index.js';
	import * as Select from '$lib/components/ui/select/index.js';
	import { Badge } from '$lib/components/ui/badge/index.js';
	import { Button } from '$lib/components/ui/button/index.js';
	import { Label } from '$lib/components/ui/label/index.js';
	import { Textarea } from '$lib/components/ui/textarea/index.js';
	import { toast } from 'svelte-sonner';
	import { ExternalLink, FileUp } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { queueCall } from './queue-api';
	import { IMAGE, requestDates, requestHost, requestWhen, requestWho } from './requests';
	import type { PrintRequest, QueueJob } from './types';
	import { viewer } from './viewer.svelte';

	let { r, jobs, onchange }: { r: PrintRequest; jobs: QueueJob[]; onchange: () => void } = $props();

	const path = $derived(`/api/requests/${encodeURIComponent(r.id)}`);
	const fileUrl = (name: string) => `${path}/files/${encodeURIComponent(name)}`;
	const chips = $derived([r.colour, r.material, (r.quantity ?? 1) > 1 ? `×${r.quantity}` : ''].filter(Boolean));
	const pics = $derived((r.files ?? []).filter((f) => IMAGE.test(f.name)));
	const others = $derived((r.files ?? []).filter((f) => !IMAGE.test(f.name)));
	const link = $derived(/^https?:\/\//i.test(r.link ?? '') ? r.link! : '');
	const dates = $derived(requestDates(r, live.now * 1000));
	const queueOn = $derived(live.enabled('job_queue'));

	async function act(action: string, reply = '') {
		try {
			await queueCall('PATCH', path, { action, reply });
		} catch (e) {
			toast.error((e as Error).message);
		}
		onchange();
	}

	// Approve or decline: a short note for them, optional.
	let replyFor = $state<'approve' | 'decline' | null>(null);
	let reply = $state('');
	const openReply = (a: 'approve' | 'decline') => ((reply = ''), (replyFor = a));
	async function sendReply() {
		const a = replyFor;
		replyFor = null;
		if (a) await act(a, reply);
	}

	// The g-code goes into the queue with the request's colour, material and quantity, and the new job is linked to it.
	let gcodeInput = $state<HTMLInputElement | null>(null);
	let uploading = $state(false);
	async function addGcode(file: File) {
		const params = new URLSearchParams({
			name: file.name, material: r.material || '', colour: r.colour || '', quantity: String(r.quantity || 1),
			due: r.needed_by ? String(r.needed_by) : '', note: `Request from ${requestWho(r)}: ${r.title}`.slice(0, 500)
		});
		uploading = true;
		toast(`Uploading ${file.name}…`);
		try {
			const res = await fetch(`/api/queue/upload?${params}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
			const d = await res.json().catch(() => ({}));
			if (!res.ok || !d.ok) throw new Error(d.error || `Upload failed (HTTP ${res.status})`);
			await queueCall('PATCH', path, { action: 'link', job_id: d.job.id });
			toast(`In the queue: ${file.name}`);
			live.loadQueue();
		} catch (e) {
			toast.error((e as Error).message);
		} finally {
			uploading = false;
		}
		onchange();
	}
	let linkTo = $state('');
	$effect(() => {
		if (!linkTo) return;
		const id = linkTo;
		linkTo = '';
		queueCall('PATCH', path, { action: 'link', job_id: id }).catch((e) => toast.error((e as Error).message)).finally(onchange);
	});
</script>

<Card.Root size="sm" class="gap-0 py-0" data-request={r.id}>
	<div class="grid gap-1 p-3 pl-4">
		<div class="flex flex-wrap items-center gap-1.5 font-semibold [overflow-wrap:anywhere]">
			<Badge class={r.stage === 'new' ? 'bg-warning/15 text-warning' : 'bg-success/15 text-success'}>{r.stage === 'new' ? 'Request' : 'Approved'}</Badge>
			<span>{r.title}</span>
		</div>
		<div class="text-muted-foreground text-xs">
			From {requestWho(r)} · {requestWhen(r.created_at)}{#if r.email} · <a class="hover:text-foreground underline-offset-2 hover:underline" href="mailto:{r.email}">{r.email}</a>{/if}
		</div>
		{#if dates.length}
			<div class="text-xs">{#each dates as d, i (i)}{i ? ' · ' : ''}<span class={d.late ? 'text-danger' : 'text-muted-foreground'}>{d.text}</span>{/each}</div>
		{/if}
		{#if link}<a class="text-primary flex w-fit items-center gap-1 text-xs hover:underline" href={link} target="_blank" rel="noopener noreferrer">{requestHost(link)}<ExternalLink class="size-3" /></a>{/if}
		{#if chips.length}<div class="flex flex-wrap gap-1">{#each chips as c (c)}<Badge variant="outline">{c}</Badge>{/each}</div>{/if}
		{#if r.note}<div class="bg-muted rounded-md px-2 py-1.5 text-sm whitespace-pre-wrap">{r.note}</div>{/if}
		{#if pics.length}
			<div class="flex flex-wrap gap-1.5">
				{#each pics as f, i (f.name)}
					<button type="button" aria-label="Show {f.name}" onclick={() => viewer.open(pics.map((x) => ({ src: fileUrl(x.name), alt: x.name })), i)}>
						<img src={fileUrl(f.name)} alt={f.name} loading="lazy" class="bg-muted size-16 rounded-md object-cover" />
					</button>
				{/each}
			</div>
		{/if}
		{#if others.length}<div class="flex flex-wrap gap-x-3 text-xs">{#each others as f (f.name)}<a class="text-primary hover:underline" href={fileUrl(f.name)} download>{f.name}</a>{/each}</div>{/if}
		{#if r.reply}<div class="text-muted-foreground text-xs italic">“{r.reply}”</div>{/if}
		{#if r.problem}<div class="text-danger text-xs">{r.problem}</div>{/if}
		{#if r.stage === 'approved'}<div class="text-muted-foreground text-xs">Slice it and add the g-code: it goes into the queue</div>{/if}

		<div class="mt-1.5 flex flex-wrap gap-1.5">
			{#if r.stage === 'new'}
				<Button size="sm" onclick={() => openReply('approve')}>Approve</Button>
				<Button size="sm" variant="secondary" onclick={() => openReply('decline')}>Decline</Button>
			{:else}
				{#if queueOn}
					<Button size="sm" disabled={uploading} onclick={() => gcodeInput?.click()}><FileUp />Add g-code</Button>
					<input bind:this={gcodeInput} type="file" accept=".gcode,.gco,.bgcode" hidden onchange={(e) => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ''; if (f) addGcode(f); }} />
					{#if jobs.length}
						<Select.Root type="single" bind:value={linkTo}>
							<Select.Trigger size="sm" aria-label="Link a queue job">Or link a job…</Select.Trigger>
							<Select.Content>{#each jobs as j (j.id)}<Select.Item value={j.id}>{j.filename}</Select.Item>{/each}</Select.Content>
						</Select.Root>
					{/if}
				{/if}
				<Button size="sm" variant="secondary" onclick={() => openReply('decline')}>Decline</Button>
			{/if}
		</div>
	</div>
</Card.Root>

<Dialog.Root open={!!replyFor} onOpenChange={(o) => !o && (replyFor = null)}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header>
			<Dialog.Title>{replyFor === 'approve' ? 'Approve' : 'Decline'} “{r.title}”</Dialog.Title>
			<Dialog.Description>{replyFor === 'approve' ? 'A short note for them, if you like.' : 'Why not? Optional; they will see it.'}</Dialog.Description>
		</Dialog.Header>
		<div class="grid gap-1.5">
			<Label for="reply-{r.id}" class="sr-only">Note</Label>
			<Textarea id="reply-{r.id}" rows={3} maxlength={500} bind:value={reply} />
		</div>
		<Dialog.Footer>
			<Button variant="secondary" onclick={() => (replyFor = null)}>Cancel</Button>
			<Button variant={replyFor === 'decline' ? 'destructive' : 'default'} onclick={sendReply}>{replyFor === 'approve' ? 'Approve' : 'Decline'}</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
