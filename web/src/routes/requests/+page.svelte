<script lang="ts">
	// Print requests, as the previous interface: anyone with "print.request" asks
	// for a print with a link and/or a model file or picture, and follows it to
	// the end. Whoever has "requests.manage" sees everyone's: with the queue on,
	// new and approved ones are handled in the queue's Inbox and the rest is
	// followed here; with the queue off, a board where they are approved,
	// declined and marked done.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { toast } from 'svelte-sonner';
	import { Check, ChevronDown, Inbox, Link2Off, RotateCcw, Trash2, Upload } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import RequestDetails from '#lib/spooler/RequestDetails.svelte';
	import RequestSteps from '#lib/spooler/RequestSteps.svelte';
	import { requests } from '#lib/spooler/requests.svelte.js';
	import {
		askBody, askProblem, formStartsOpen, requestActions, requestBoard, requestWhen, requestWho, type AskForm, type RequestAction
	} from '#lib/spooler/requests.js';
	import type { PrintRequest } from '#lib/spooler/types.js';

	const FILE_TYPES = '.stl,.3mf,.step,.stp,.obj,.zip,.png,.jpg,.jpeg,.webp';

	// New requests show up while the page is open.
	onMount(() => {
		requests.load();
		const t = setInterval(() => requests.load(), 20_000);
		return () => clearInterval(t);
	});

	const queueOn = $derived(live.enabled('job_queue'));
	const view = $derived(!requests.manage ? 'mine' : queueOn ? 'list' : 'board');
	const waiting = $derived(requests.list.filter((r) => r.stage === 'new' || r.stage === 'approved').length);

	// ── Asking ──
	const blank = (): AskForm => ({ title: '', link: '', colour: '', material: '', quantity: '1', neededBy: '', note: '', notify: false });
	let form = $state(blank());
	let files = $state<File[]>([]);
	let fileInput = $state<HTMLInputElement | null>(null);
	let sending = $state(false);
	let status = $state<{ text: string; pct: number | null; failed: boolean } | null>(null);
	// The form starts open for someone who hasn't asked for anything yet; after that it is theirs to open and close.
	let formOpen = $state(false);
	let formSet = false;
	$effect(() => {
		if (requests.loaded && !formSet) {
			formSet = true;
			formOpen = formStartsOpen(requests.manage, requests.list.length);
		}
	});

	function upload(url: string, file: File, onProgress: (p: number) => void): Promise<void> {
		return new Promise((done, fail) => {
			const xhr = new XMLHttpRequest();
			xhr.open('POST', url);
			xhr.setRequestHeader('Content-Type', 'application/octet-stream');
			xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
			xhr.onload = () => {
				let body: { ok?: boolean; error?: string } = {};
				try {
					body = JSON.parse(xhr.responseText);
				} catch {
					/* not JSON */
				}
				if (xhr.status === 200 && body.ok) done();
				else fail(new Error(body.error || `Upload failed (HTTP ${xhr.status})`));
			};
			xhr.onerror = () => fail(new Error('Network error'));
			xhr.send(file);
		});
	}

	async function call(method: string, path: string, body?: unknown) {
		const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
		const d = await r.json().catch(() => ({}));
		if (!r.ok) throw new Error(d.error || 'Something went wrong');
		return d;
	}

	async function send() {
		if (sending) return;
		const problem = askProblem(form);
		if (problem) {
			status = { text: problem, pct: null, failed: true };
			return;
		}
		sending = true;
		status = { text: 'Sending…', pct: null, failed: false };
		try {
			const d = await call('POST', '/api/requests', askBody(form));
			for (const [n, f] of files.entries()) {
				const url = `/api/requests/${encodeURIComponent(d.request.id)}/files?name=${encodeURIComponent(f.name)}`;
				await upload(url, f, (p) => (status = { text: `Sending file ${n + 1} of ${files.length}: ${Math.round(p * 100)} %`, pct: p * 100, failed: false }));
			}
			form = { ...blank(), notify: form.notify };
			files = [];
			status = null;
			toast.success('Request sent');
		} catch (e) {
			status = { text: (e as Error).message, pct: null, failed: true };
		} finally {
			sending = false;
			requests.load();
		}
	}

	// ── Acting on a request ──
	const path = (r: PrintRequest) => `/api/requests/${encodeURIComponent(r.id)}`;
	const LABEL: Record<RequestAction, string> = {
		withdraw: 'Withdraw', remove: 'Remove', inbox: 'Handle in the Inbox', approve: 'Approve', decline: 'Decline',
		done: 'Mark done', unlink: 'Unlink', reopen: 'Reopen', delete: 'Delete'
	};

	async function act(r: PrintRequest, a: RequestAction) {
		try {
			if (a === 'withdraw' || a === 'remove' || a === 'delete') {
				const ok = await ask(
					a === 'delete'
						? { title: `Delete “${r.title}”?`, description: 'The request and its files are removed.', action: 'Delete', destructive: true }
						: { title: a === 'withdraw' ? `Withdraw “${r.title}”?` : `Remove “${r.title}”?`, action: a === 'withdraw' ? 'Withdraw' : 'Remove', destructive: true }
				);
				if (!ok) return;
				await call('DELETE', path(r));
			} else if (a === 'approve' || a === 'decline') {
				replying = { r, action: a };
				reply = '';
				return;
			} else {
				await call('PATCH', path(r), { action: a, reply: '' });
			}
		} catch (e) {
			toast.error((e as Error).message);
		}
		requests.load();
	}

	// Approve or decline: a short note for them, optional.
	let replying = $state<{ r: PrintRequest; action: 'approve' | 'decline' } | null>(null);
	let reply = $state('');
	async function sendReply() {
		const x = replying;
		replying = null;
		if (!x) return;
		try {
			await call('PATCH', path(x.r), { action: x.action, reply });
		} catch (e) {
			toast.error((e as Error).message);
		}
		requests.load();
	}

	async function setNotify(r: PrintRequest, on: boolean) {
		try {
			await call('PATCH', path(r), { notify: on });
			toast(on ? "You'll be told when it moves along" : 'No more updates for this one');
		} catch (e) {
			toast.error((e as Error).message);
		}
		requests.load();
	}
</script>

<svelte:head><title>Requests – Spooler</title></svelte:head>

<header class="mb-4 md:mb-6">
	<h1 class="text-xl font-semibold tracking-tight md:text-2xl">Requests</h1>
	<p class="text-muted-foreground text-sm">{requests.manage ? "Everyone's requests, and where each one is." : "Ask for a print, and follow it until it's done."}</p>
</header>

{#if !live.enabled('print_requests')}
	<Card.Root size="sm" class="text-muted-foreground mb-3 px-4 py-3 text-sm">
		<p>Print requests are turned off. An admin can turn them on under <a class="text-foreground underline-offset-2 hover:underline" href={resolve('/settings/features')}>Settings → Features</a>.</p>
	</Card.Root>
{:else if live.perms.length && !requests.allowed}
	<Card.Root size="sm" class="text-muted-foreground mb-3 px-4 py-3 text-sm"><p>Your role can't ask for prints. Ask an admin if you should.</p></Card.Root>
{:else}
	<Collapsible.Root bind:open={formOpen} class="mb-3">
		<Card.Root size="sm" class="gap-0 py-0">
			<Collapsible.Trigger class="flex w-full items-center justify-between px-4 py-3 text-left text-sm font-medium">
				Ask for a print <ChevronDown class="text-muted-foreground size-4 transition-transform {formOpen ? 'rotate-180' : ''}" />
			</Collapsible.Trigger>
			<Collapsible.Content>
				<form class="grid gap-3 px-4 pb-4" onsubmit={(e) => (e.preventDefault(), send())}>
					<div class="grid gap-3 sm:grid-cols-2">
						<div class="grid gap-1 sm:col-span-2"><Label for="req-title" class="text-xs">What would you like?</Label><Input id="req-title" maxlength={120} placeholder="e.g. Dragon for my shelf" bind:value={form.title} /></div>
						<div class="grid gap-1 sm:col-span-2"><Label for="req-link" class="text-xs">Link <span class="text-muted-foreground font-normal">Printables, MakerWorld, Thingiverse …</span></Label><Input id="req-link" type="url" maxlength={500} placeholder="https://" bind:value={form.link} /></div>
						<div class="grid gap-1"><Label for="req-colour" class="text-xs">Colour</Label><Input id="req-colour" maxlength={60} placeholder="e.g. Red" bind:value={form.colour} /></div>
						<div class="grid gap-1"><Label for="req-material" class="text-xs">Material</Label><Input id="req-material" maxlength={60} placeholder="Don't know? Leave it" bind:value={form.material} /></div>
						<div class="grid gap-1"><Label for="req-quantity" class="text-xs">How many</Label><Input id="req-quantity" type="number" min={1} max={100} bind:value={form.quantity} /></div>
						<div class="grid gap-1"><Label for="req-needed" class="text-xs">Needed by <span class="text-muted-foreground font-normal">optional</span></Label><Input id="req-needed" type="date" bind:value={form.neededBy} /></div>
						<div class="grid gap-1 sm:col-span-2"><Label for="req-note" class="text-xs">Anything else?</Label><Textarea id="req-note" rows={3} maxlength={2000} placeholder="Size, who it's for, when you need it …" bind:value={form.note} /></div>
						<div class="grid gap-1 sm:col-span-2">
							<span class="text-xs font-medium">Model files or pictures <span class="text-muted-foreground font-normal">optional</span></span>
							<div class="border-input text-muted-foreground flex flex-wrap items-center justify-center gap-2 rounded-lg border-[1.5px] border-dashed p-3 text-center text-sm">
								{#if files.length}{files.map((f) => f.name).join(', ')}{:else}stl, 3mf, step, obj, zip or pictures{/if}
								<Button size="sm" variant="outline" type="button" onclick={() => fileInput?.click()}><Upload />{files.length ? 'Change' : 'Choose files'}</Button>
								<input bind:this={fileInput} type="file" multiple accept={FILE_TYPES} hidden onchange={(e) => (files = [...(e.currentTarget.files ?? [])])} />
							</div>
						</div>
					</div>
					<Label class="flex items-center gap-2 font-normal"><Switch bind:checked={form.notify} />Tell me when it moves along (on my own devices and channels)</Label>
					<div class="flex flex-wrap items-center gap-3">
						<Button type="submit" disabled={sending}>Send request</Button>
						{#if status?.pct != null}<Progress value={status.pct} class="h-1.5 w-40" aria-label="Upload" />{/if}
						<!-- Always in the page, so screen readers announce what is put in it. -->
						<span role="status" aria-live="polite" class="text-sm {status?.failed ? 'text-danger' : 'text-muted-foreground'}">{status?.text ?? ''}</span>
					</div>
				</form>
			</Collapsible.Content>
		</Card.Root>
	</Collapsible.Root>

	{#snippet actions(r: PrintRequest, where: 'mine' | 'list' | 'board')}
		{#each requestActions(r, where) as a (a)}
			{#if a === 'inbox'}
				<Button size="sm" variant="secondary" href={resolve('/queue')}><Inbox />{LABEL[a]}</Button>
			{:else if a === 'approve'}
				<Button size="sm" onclick={() => act(r, a)}>{LABEL[a]}</Button>
			{:else}
				<Button size="sm" variant={a === 'done' && where === 'board' ? 'secondary' : 'ghost'} class={a === 'delete' ? 'text-danger hover:text-danger' : ''} onclick={() => act(r, a)}>
					{#if where !== 'board'}
						{#if a === 'done'}<Check />{:else if a === 'unlink'}<Link2Off />{:else if a === 'reopen'}<RotateCcw />{:else if a === 'delete'}<Trash2 />{/if}
					{/if}
					{LABEL[a]}
				</Button>
			{/if}
		{/each}
	{/snippet}

	{#if !requests.loaded}
		<p class="text-muted-foreground text-sm">Loading…</p>
	{:else if view === 'mine'}
		<h2 class="text-muted-foreground mx-0.5 mt-5 mb-2 text-xs font-medium tracking-wider uppercase">My requests</h2>
		{#if !requests.list.length}
			<Card.Root size="sm" class="text-muted-foreground px-4 py-6 text-center text-sm">
				<p>You haven't asked for anything yet. Say what you'd like above: you can follow it here until it's done.</p>
			</Card.Root>
		{:else}
			<div class="grid gap-3">
				{#each requests.list as r (r.id)}
					<Card.Root size="sm" class="gap-2 px-4 py-3">
						<div>
							<div class="font-semibold [overflow-wrap:anywhere]">{r.title}</div>
							<div class="text-muted-foreground text-xs">Asked {requestWhen(r.created_at)}</div>
						</div>
						<RequestSteps stage={r.stage} />
						<RequestDetails {r} />
						<div class="mt-1 flex flex-wrap items-center gap-2 border-t pt-3">
							<Label class="flex items-center gap-2 text-sm font-normal"><Switch checked={!!r.notify} onCheckedChange={(v) => setNotify(r, v)} />Tell me when it moves along</Label>
							<span class="flex-1"></span>
							{@render actions(r, 'mine')}
						</div>
					</Card.Root>
				{/each}
			</div>
		{/if}
	{:else if view === 'list'}
		<Card.Root size="sm" class="border-info/40 bg-info/5 flex-row flex-wrap items-center gap-3 px-4 py-3 text-sm">
			<Inbox class="text-info size-4 shrink-0" />
			<p class="min-w-52 flex-1">
				{#if waiting}<span class="font-semibold">{waiting} waiting in the queue's Inbox.</span>{:else}New requests land in the queue's Inbox.{/if}
				Approve or decline them there, and add the g-code to queue them.
			</p>
			<Button size="sm" variant="secondary" href={resolve('/queue')}>Open the queue</Button>
		</Card.Root>
		<h2 class="text-muted-foreground mx-0.5 mt-5 mb-2 text-xs font-medium tracking-wider uppercase">All requests</h2>
		{#if !requests.list.length}
			<Card.Root size="sm" class="text-muted-foreground px-4 py-6 text-center text-sm"><p>No requests yet.</p></Card.Root>
		{:else}
			<div class="grid gap-3">
				{#each requests.list as r (r.id)}
					<Card.Root size="sm" class="gap-2 px-4 py-3">
						<div>
							<div class="font-semibold [overflow-wrap:anywhere]">{r.title}</div>
							<div class="text-muted-foreground text-xs">
								{requestWho(r)} · {requestWhen(r.created_at)}{#if r.email} · <a class="hover:text-foreground underline-offset-2 hover:underline" href="mailto:{r.email}">{r.email}</a>{/if}
							</div>
						</div>
						<RequestSteps stage={r.stage} />
						<RequestDetails {r} />
						<div class="mt-1 flex flex-wrap items-center justify-end gap-2 border-t pt-3">{@render actions(r, 'list')}</div>
					</Card.Root>
				{/each}
			</div>
		{/if}
	{:else}
		<p class="text-muted-foreground mx-0.5 mt-5 mb-2 text-xs">The queue is off, so requests are approved and marked done here.</p>
		<div class="grid auto-cols-[85%] grid-flow-col gap-3 overflow-x-auto pb-2 sm:auto-cols-[minmax(15rem,1fr)]">
			{#each requestBoard(requests.list) as col (col.stage)}
				<section class="bg-muted/40 flex min-h-72 flex-col gap-2 rounded-xl border p-2.5" aria-label={col.label}>
					<header class="flex items-center justify-between px-1 text-sm font-semibold">{col.label}<Badge variant="secondary">{col.count}</Badge></header>
					{#each col.cards as r (r.id)}
						<Card.Root size="sm" class="gap-1.5 px-3 py-2.5">
							<div>
								<div class="font-semibold [overflow-wrap:anywhere]">{r.title}</div>
								<div class="text-muted-foreground text-xs">{requestWho(r)} · {requestWhen(r.created_at)}</div>
							</div>
							<RequestDetails {r} compact />
							<div class="mt-1 flex flex-wrap gap-1.5 border-t pt-2">{@render actions(r, 'board')}</div>
						</Card.Root>
					{:else}
						<p class="text-muted-foreground py-4 text-center text-sm">Nothing here.</p>
					{/each}
					{#if col.older}<p class="text-muted-foreground text-center text-xs">and {col.older} older</p>{/if}
				</section>
			{/each}
		</div>
	{/if}
{/if}

<Dialog.Root open={!!replying} onOpenChange={(o) => !o && (replying = null)}>
	<Dialog.Content class="sm:max-w-md">
		<Dialog.Header>
			<Dialog.Title>{replying?.action === 'approve' ? 'Approve' : 'Decline'} “{replying?.r.title}”</Dialog.Title>
			<Dialog.Description>{replying?.action === 'approve' ? 'A short note for them, if you like.' : 'Why not? Optional; they will see it.'}</Dialog.Description>
		</Dialog.Header>
		<Label for="req-reply" class="sr-only">Note</Label>
		<Textarea id="req-reply" rows={3} maxlength={500} bind:value={reply} />
		<Dialog.Footer>
			<Button variant="secondary" onclick={() => (replying = null)}>Cancel</Button>
			<Button variant={replying?.action === 'decline' ? 'destructive' : 'default'} onclick={sendReply}>{replying?.action === 'approve' ? 'Approve' : 'Decline'}</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
