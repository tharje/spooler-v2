<script lang="ts">
	// Forensics: always-on recent timeline, explicit evidence capture sessions and
	// downloadable bundles for bug proof / protocol reverse engineering.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Download, Square, CircleDot, Trash2, LoaderCircle, TriangleAlert } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { live } from '#lib/spooler/live.svelte.js';

	type Session = {
		id: string;
		status: string;
		started_at: string;
		ended_at?: string | null;
		note?: string;
		printer_id?: string | null;
		raw?: boolean;
		record_count?: number;
		dropped?: number;
	};
	type Probe = {
		id: string;
		issue: number;
		issue_url: string;
		description: string;
		trigger: string;
		fields: string[];
		max_bytes: number;
	};
	type Capture = {
		id: string;
		probe: string;
		issue: number;
		issue_url: string;
		captured_at: string;
		printer_id?: string | null;
		printer_type?: string | null;
		firmware_version?: string | null;
		size?: number;
	};
	type TimelineRecord = {
		seq: number;
		time: string;
		subsystem: string;
		kind: string;
		name: string;
		printer_id?: string | null;
		print_id?: string | null;
		payload?: globalThis.Record<string, unknown>;
	};

	let sessions = $state<Session[]>([]);
	let active = $state<Session[]>([]);
	let recent = $state<TimelineRecord[]>([]);
	let recentLimit = $state(0);
	let loading = $state(true);
	let busy = $state(false);
	let note = $state('');
	let printerId = $state('');
	let raw = $state(false);
	let preRoll = $state(true);
	let capturesEnabled = $state(false);
	let probes = $state<Probe[]>([]);
	let captures = $state<Capture[]>([]);
	let captureLimits = $state<{ per_capture_bytes: number; total_bytes: number; keep_days: number; max_probes: number } | null>(null);
	const printers = $derived(Object.values(live.printers).sort((a, b) => a.name.localeCompare(b.name)));
	const activeIds = $derived(new Set(active.map((s) => s.id)));

	async function refresh() {
		const [st, rec] = await Promise.all([
			fetch('/api/forensics').then((r) => (r.ok ? r.json() : null)).catch(() => null),
			fetch('/api/forensics/recent?limit=30').then((r) => (r.ok ? r.json() : null)).catch(() => null)
		]);
		if (st) {
			sessions = st.sessions ?? [];
			active = st.active ?? [];
			recentLimit = st.recent_limit ?? 0;
			capturesEnabled = !!st.captures_enabled;
			probes = st.probes ?? [];
			captures = st.captures ?? [];
			captureLimits = st.capture_limits ?? null;
		}
		if (rec) recent = rec.records ?? [];
		loading = false;
	}
	onMount(refresh);

	async function start() {
		busy = true;
		try {
			const r = await fetch('/api/forensics/start', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ note, printer_id: printerId || null, raw, pre_roll: preRoll })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return toast.error(d?.error || 'Could not start capture');
			note = '';
			toast('Forensic capture started');
			await Promise.all([refresh(), live.loadForensics()]);
		} finally {
			busy = false;
		}
	}
	async function stop(id: string) {
		busy = true;
		try {
			const r = await fetch('/api/forensics/stop', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ id })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return toast.error(d?.error || 'Could not stop capture');
			toast('Capture saved');
			await Promise.all([refresh(), live.loadForensics()]);
		} finally {
			busy = false;
		}
	}
	async function remove(id: string) {
		busy = true;
		try {
			const r = await fetch(`/api/forensics/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' }).catch(() => null);
			if (!r?.ok) return toast.error('Could not delete session');
			toast('Session deleted');
			await Promise.all([refresh(), live.loadForensics()]);
		} finally {
			busy = false;
		}
	}
	async function toggleCaptures(enabled: boolean) {
		busy = true;
		try {
			const r = await fetch('/api/forensics/captures/enabled', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ enabled })
			}).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (!r?.ok) return toast.error(d?.error || 'Could not change diagnostic captures');
			capturesEnabled = !!d.enabled;
			toast(capturesEnabled ? 'Diagnostic captures on' : 'Diagnostic captures off');
			await refresh();
		} finally {
			busy = false;
		}
	}
	async function removeCapture(id: string) {
		busy = true;
		try {
			const r = await fetch(`/api/forensics/captures/${encodeURIComponent(id)}`, { method: 'DELETE' }).catch(() => null);
			if (!r?.ok) return toast.error('Could not delete capture');
			toast('Capture deleted');
			await refresh();
		} finally {
			busy = false;
		}
	}
	function printerName(id?: string | null) {
		if (!id) return 'All printers';
		return live.printers[id]?.name ?? id;
	}
	function shortTime(t: string) {
		return t.replace('T', ' ').replace('Z', '');
	}
</script>

<SettingsHeader title="Forensics" description="Recent evidence and capture bundles for debugging and reverse engineering." />

<div class="max-w-2xl space-y-4">
	{#if loading}
		<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
	{:else}
		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Recent timeline</Card.Title>
				<Card.Description>
					Spooler continuously keeps the last {recentLimit} significant events in memory (redacted). Download it after a problem without enabling anything first.
				</Card.Description>
			</Card.Header>
			<Card.Content class="flex flex-wrap items-center gap-3">
				<Button href="/api/forensics/export" download data-sveltekit-reload><Download />Download recent timeline</Button>
				<span class="text-muted-foreground text-xs">No raw printer frames included.</span>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Start a capture</Card.Title>
				<Card.Description>
					Capture a print or a protocol session: includes significant events and, when enabled, raw traffic both ways. Raw frames stay on this server until you download them.
				</Card.Description>
			</Card.Header>
			<Card.Content class="space-y-3">
				<div class="space-y-1.5">
					<Label for="forensics-note">Note (what are you testing?)</Label>
					<Input id="forensics-note" bind:value={note} placeholder="e.g. multicolour slot map probe" maxlength={2000} />
				</div>
				<div class="space-y-1.5">
					<Label for="forensics-printer">Printer</Label>
					<select id="forensics-printer" bind:value={printerId} class="border-input bg-background h-9 w-full rounded-md border px-3 text-sm">
						<option value="">All printers</option>
						{#each printers as p (p.id)}
							<option value={p.id}>{p.name}</option>
						{/each}
					</select>
				</div>
				<label class="flex items-start gap-3 text-sm"><Checkbox class="mt-0.5" bind:checked={raw} /><span>Include raw traffic (both directions). Leave off for a smaller, redacted session.</span></label>
				<label class="flex items-start gap-3 text-sm"><Checkbox class="mt-0.5" bind:checked={preRoll} /><span>Include the recent timeline before this moment</span></label>
				<Button disabled={busy} onclick={start}>{#if busy}<LoaderCircle class="animate-spin" />{:else}<CircleDot />{/if}Start capture</Button>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Diagnostic captures</Card.Title>
				<Card.Description>
					Opt-in small captures for known open bugs: only the fields listed below are kept. Nothing is uploaded; download a capture and attach it to its issue yourself.
				</Card.Description>
			</Card.Header>
			<Card.Content class="space-y-3">
				<div class="flex flex-wrap items-center gap-3">
					<Badge variant={capturesEnabled ? 'default' : 'secondary'}>{capturesEnabled ? 'on' : 'off'}</Badge>
					<Button size="sm" variant="secondary" disabled={busy} onclick={() => toggleCaptures(!capturesEnabled)}>
						{capturesEnabled ? 'Turn off diagnostic captures' : 'Turn on diagnostic captures'}
					</Button>
					{#if captureLimits}
						<span class="text-muted-foreground text-xs">Up to {captureLimits.max_probes} probes · {Math.round(captureLimits.total_bytes / (1024 * 1024))} MiB total · kept {captureLimits.keep_days} days</span>
					{/if}
				</div>
				<div class="divide-y rounded-lg border text-sm">
					{#each probes as p (p.id)}
						<div class="space-y-1 px-3 py-2">
							<div class="flex flex-wrap items-center gap-2">
								<span class="font-medium">{p.id}</span>
								<a class="text-xs underline underline-offset-2" href={p.issue_url} target="_blank" rel="noopener">issue #{p.issue}</a>
								<span class="text-muted-foreground text-xs">{p.description}</span>
							</div>
							<div class="text-muted-foreground text-xs">Records: {p.fields.join(', ')}</div>
						</div>
					{/each}
				</div>
				{#if captures.length === 0}
					<p class="text-muted-foreground text-sm">No diagnostic captures yet.</p>
				{:else}
					<div class="divide-y rounded-lg border text-sm">
						{#each captures as c (c.id)}
							<div class="flex flex-wrap items-center gap-2 px-3 py-2">
								<Badge variant="secondary">{c.probe}</Badge>
								<a class="text-xs underline underline-offset-2" href={c.issue_url} target="_blank" rel="noopener">#{c.issue}</a>
								<span class="min-w-0 flex-1 text-xs">{shortTime(c.captured_at)} · {c.printer_type || 'printer'}{#if c.firmware_version} {c.firmware_version}{/if}{#if c.printer_id} · {printerName(c.printer_id)}{/if}</span>
								<Button size="sm" variant="secondary" href={`/api/forensics/captures/${encodeURIComponent(c.id)}`} target="_blank">View</Button>
								<Button size="sm" variant="secondary" href={`/api/forensics/captures/${encodeURIComponent(c.id)}/download`} download data-sveltekit-reload><Download />Download</Button>
								<Button size="sm" variant="ghost" disabled={busy} onclick={() => removeCapture(c.id)} aria-label="Delete capture"><Trash2 /></Button>
							</div>
						{/each}
					</div>
				{/if}
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Captures</Card.Title>
				<Card.Description>Sessions are saved on this server and can be downloaded as a zip bundle: manifest, timeline, notes, and optional raw frames.</Card.Description>
			</Card.Header>
			<Card.Content class="space-y-3">
				{#if sessions.length === 0}
					<p class="text-muted-foreground text-sm">No captures yet.</p>
				{:else}
					<div class="divide-y rounded-lg border">
						{#each sessions as s (s.id)}
							<div class="space-y-2 px-3 py-3 text-sm">
								<div class="flex flex-wrap items-center gap-2">
									<Badge variant={activeIds.has(s.id) ? 'default' : 'secondary'}>{activeIds.has(s.id) ? 'recording' : 'saved'}</Badge>
									<span class="font-medium">{s.note || '(no note)'}</span>
									<span class="text-muted-foreground text-xs">{printerName(s.printer_id)} · started {shortTime(s.started_at)}{#if s.record_count !== undefined} · {s.record_count} records{/if}</span>
								</div>
								<div class="flex flex-wrap gap-2">
									{#if activeIds.has(s.id)}
										<Button size="sm" variant="secondary" disabled={busy} onclick={() => stop(s.id)}><Square />Stop</Button>
									{:else}
										<Button size="sm" variant="secondary" href={`/api/forensics/export?id=${encodeURIComponent(s.id)}`} download data-sveltekit-reload><Download />Share bundle</Button>
										{#if s.raw}
											<Button size="sm" variant="secondary" href={`/api/forensics/export?id=${encodeURIComponent(s.id)}&raw=1`} download data-sveltekit-reload><Download />Full local bundle</Button>
										{/if}
										<Button size="sm" variant="ghost" disabled={busy} onclick={() => remove(s.id)} aria-label="Delete capture"><Trash2 />Delete</Button>
									{/if}
								</div>
							</div>
						{/each}
					</div>
				{/if}
				<p class="text-muted-foreground flex items-start gap-2 text-xs"><TriangleAlert class="mt-0.5 size-3.5 shrink-0" />Raw frames and notes are local and may identify your printer. Review a bundle before sharing it publicly; nothing is uploaded automatically.</p>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header>
				<Card.Title class="text-base">Latest events</Card.Title>
				<Card.Description>The newest redacted records from the recent ring.</Card.Description>
			</Card.Header>
			<Card.Content>
				{#if recent.length === 0}
					<p class="text-muted-foreground text-sm">Nothing recorded yet.</p>
				{:else}
					<div class="divide-y rounded-lg border text-xs">
						{#each [...recent].reverse() as r (r.seq)}
							<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-3 py-2">
								<span class="text-muted-foreground tabular-nums">{shortTime(r.time).slice(11)}</span>
								<span class="font-medium">{r.subsystem}/{r.name}</span>
								<span class="text-muted-foreground">{r.kind}</span>
								{#if r.printer_id}<span class="text-muted-foreground">{printerName(r.printer_id)}</span>{/if}
							</div>
						{/each}
					</div>
				{/if}
			</Card.Content>
		</Card.Root>
	{/if}
</div>
