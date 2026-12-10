<script lang="ts">
	// "Me": the signed-in user's own page, as the previous interface: who I am, my
	// prints and records, milestones, what I may do, notifications and devices,
	// my queue jobs and commands, and the account.
	import { onMount } from 'svelte';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { toast } from 'svelte-sonner';
	import { Star, Timer, Spool, Handshake, LoaderCircle } from '@lucide/svelte';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { signOut } from '#lib/spooler/account.js';
	import { theme } from '#lib/spooler/theme.svelte.js';

	type Me = {
		user: string | null;
		role: { name?: string; label?: string };
		stats: {
			prints: number; complete: number; success_rate: number | null; grams: number; hours: number; favourite_material?: string;
			first_at?: number | string; longest_s?: number; longest_file?: string; biggest_g?: number; biggest_file?: string;
			favourite_printer?: string; favourite_printer_prints?: number;
			milestones: { title: string; reached: boolean; progress: number }[];
		};
		all_printers: boolean;
		printers: { name: string }[];
		permissions: { key: string; label: string }[];
		notifications: { events_on: number; own_events: boolean; channels_on: number };
		devices: { id: string; name: string; added?: number | string }[];
		jobs: { filename?: string; status?: string; printer?: string }[];
		commands: { action: string; params?: Record<string, string | number>; printer: string; time: number; result: string }[];
		sessions: number;
	};

	let me = $state<Me | null>(null);
	let error = $state<string | null>(null);
	let thisDevice = $state<string | null>(null);

	async function load() {
		const r = await fetch('/api/me').catch((e) => e as Error);
		if (r instanceof Error || !r.ok) return (error = `Could not load your page: ${r instanceof Error ? r.message : 'HTTP ' + r.status}`);
		me = await r.json();
	}

	// sha-256 of this browser's push endpoint, to mark "this device" in the list.
	// crypto.subtle only exists on https/localhost; without it nothing is marked.
	async function deviceId() {
		try {
			if (!crypto?.subtle || !navigator.serviceWorker) return null;
			const sub = await (await navigator.serviceWorker.getRegistration())?.pushManager?.getSubscription();
			if (!sub) return null;
			const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(sub.endpoint));
			return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
		} catch {
			return null;
		}
	}

	onMount(() => {
		load();
		deviceId().then((id) => (thisDevice = id));
	});

	const hours = (secs: number) => {
		const h = Math.floor(secs / 3600), m = Math.round((secs % 3600) / 60);
		return h ? `${h} h ${m} min` : `${m} min`;
	};
	const grams = (g: number) => (g >= 1000 ? `${(g / 1000).toFixed(2)} kg` : `${Math.round(g)} g`);
	const date = (ts?: number | string) => {
		if (!ts) return '';
		const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
		return isNaN(+d) ? '' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
	};
	const LABEL: Record<string, string> = {
		set_temperature: 'Temperature', set_fan: 'Fan', move_axis: 'Move', home: 'Home', auto_level: 'Auto leveling',
		heaters_off: 'All heating off', pid_calibrate: 'PID calibration', shaper_calibrate: 'Resonance test'
	};
	function paramText(e: Me['commands'][number]) {
		const q = e.params ?? {};
		if (e.action === 'set_temperature') return `${q.heater ?? ''} → ${q.target ?? ''} °C`;
		if (e.action === 'set_fan') return `${q.fan ?? ''} → ${q.percent ?? ''} %`;
		if (e.action === 'move_axis') return `${q.axis ?? ''} ${Number(q.distance) > 0 ? '+' : ''}${q.distance ?? ''} mm`;
		if (e.action === 'home') return String(q.axes ?? '');
		if (e.action === 'pid_calibrate') return `${q.target ?? ''} °C`;
		return '';
	}

	async function removeDevice(dev: Me['devices'][number]) {
		if (!(await ask({ title: `Stop push notifications to ${dev.name}?`, action: 'Remove', destructive: true }))) return;
		const r = await fetch('/api/me/devices/' + encodeURIComponent(dev.id), { method: 'DELETE' }).catch(() => null);
		if (!r?.ok) return toast.error('Could not remove the device');
		toast('Device removed');
		load();
	}
	async function signOutOthers() {
		if (!(await ask({ title: 'Sign out on all your other devices and browsers?', description: 'You stay signed in here.', action: 'Sign out the others' }))) return;
		const r = await fetch('/api/me/sign-out-others', { method: 'POST' }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not sign out the others');
		toast(`Signed out on ${d.signed_out} other device${d.signed_out === 1 ? '' : 's'}`);
		load();
	}
	// Settings pages that aren't in the new frontend yet open in the current one.
	const OLD_SETTINGS = '/#settings';
</script>

<svelte:head><title>Me – Spooler</title></svelte:head>

<header class="mb-4 md:mb-6"><h1 class="text-xl font-semibold tracking-tight md:text-2xl">Me</h1></header>

{#if error}
	<p class="text-sm text-danger">{error}</p>
{:else if !me}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	{@const s = me.stats}
	{@const reached = s.milestones.filter((m) => m.reached).length}
	<div class="grid max-w-5xl gap-4 lg:grid-cols-2">
		<Card.Root class="lg:col-span-2">
			<Card.Content class="flex flex-row items-center justify-start gap-4 text-left">
				<div class="bg-primary/15 text-primary grid size-14 shrink-0 place-items-center rounded-full text-2xl font-semibold">{(me.user || '?').slice(0, 1).toUpperCase()}</div>
				<div class="min-w-0">
					<div class="flex flex-wrap items-center gap-2"><span class="text-lg font-semibold">{me.user || 'Not signed in'}</span>{#if me.role.label}<Badge variant="secondary">{me.role.label}</Badge>{/if}</div>
					{#if s.first_at}<div class="text-muted-foreground text-sm">First print from Spooler {date(s.first_at)}</div>{/if}
				</div>
			</Card.Content>
		</Card.Root>

		<Card.Root class="lg:col-span-2">
			<Card.Header><Card.Title>My prints</Card.Title></Card.Header>
			<Card.Content class="space-y-4">
				{#if !s.prints}
					<p class="text-muted-foreground text-sm">Nothing yet. Prints you start from Spooler (file browser, queue or upload) are counted here from now on.</p>
				{:else}
					<div class="grid grid-cols-2 gap-3 md:grid-cols-4">
						{#each [['Prints', String(s.prints), `${s.complete} finished`], ['Success rate', s.success_rate == null ? '—' : `${s.success_rate}%`, 'finished without being stopped'], ['Filament', grams(s.grams), s.favourite_material ? `mostly ${s.favourite_material}` : ''], ['Print time', `${s.hours} h`, '']] as [label, value, sub] (label)}
							<div class="rounded-lg border p-3"><div class="text-muted-foreground text-xs">{label}</div><div class="text-xl font-semibold">{value}</div>{#if sub}<div class="text-muted-foreground text-xs">{sub}</div>{/if}</div>
						{/each}
					</div>
					<div class="grid gap-2 md:grid-cols-3">
						{#if s.longest_s}<div class="flex gap-3 rounded-lg border p-3"><Timer class="text-primary size-5 shrink-0" /><div class="min-w-0 text-sm"><div class="text-muted-foreground text-xs">Longest print</div><div class="font-semibold">{hours(s.longest_s)}</div><div class="text-muted-foreground truncate text-xs">{s.longest_file}</div></div></div>{/if}
						{#if s.biggest_g}<div class="flex gap-3 rounded-lg border p-3"><Spool class="text-primary size-5 shrink-0" /><div class="min-w-0 text-sm"><div class="text-muted-foreground text-xs">Most filament in one print</div><div class="font-semibold">{grams(s.biggest_g)}</div><div class="text-muted-foreground truncate text-xs">{s.biggest_file}</div></div></div>{/if}
						{#if s.favourite_printer}<div class="flex gap-3 rounded-lg border p-3"><Handshake class="text-primary size-5 shrink-0" /><div class="min-w-0 text-sm"><div class="text-muted-foreground text-xs">Printer buddy</div><div class="font-semibold">{s.favourite_printer}</div><div class="text-muted-foreground text-xs">{s.favourite_printer_prints} of your prints</div></div></div>{/if}
					</div>
				{/if}
			</Card.Content>
		</Card.Root>

		<Card.Root class="lg:col-span-2">
			<Card.Header><Card.Title>Milestones · {reached} of {s.milestones.length}</Card.Title></Card.Header>
			<Card.Content class="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
				{#each s.milestones as m (m.title)}
					<div class="space-y-1.5 rounded-lg border p-3 {m.reached ? 'border-primary/50 bg-primary/10' : ''}">
						<div class="flex items-center gap-2 text-sm"><Star class="size-4 shrink-0 {m.reached ? 'fill-primary text-primary' : 'text-muted-foreground'}" />{m.title}</div>
						{#if !m.reached}<Progress value={Math.round(m.progress * 100)} class="h-1" />{/if}
					</div>
				{/each}
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header><Card.Title>What you can do</Card.Title></Card.Header>
			<Card.Content class="space-y-3 text-sm">
				<p class="text-muted-foreground">{me.all_printers ? 'You see all printers.' : me.printers.length ? `You see: ${me.printers.map((p) => p.name).join(', ')}` : "You don't see any printers yet."}</p>
				<details class="rounded-lg border p-3">
					<summary class="cursor-pointer">{me.permissions.length} permissions from your role</summary>
					<ul class="text-muted-foreground mt-2 list-disc space-y-1 pl-5">{#each me.permissions as p (p.key)}<li>{p.label}</li>{/each}</ul>
				</details>
			</Card.Content>
		</Card.Root>

		<Card.Root>
			<Card.Header><Card.Title>Notifications</Card.Title></Card.Header>
			<Card.Content class="space-y-3 text-sm">
				<p class="text-muted-foreground">
					{me.notifications.events_on} event types on ({me.notifications.own_events ? 'your own choice' : 'following the shared settings'}){me.notifications.channels_on ? ` · ${me.notifications.channels_on} own channel${me.notifications.channels_on > 1 ? 's' : ''}` : ''}
				</p>
				{#if me.devices.length}
					<div class="divide-y rounded-lg border">
						{#each me.devices as dev (dev.id)}
							<div class="flex items-center gap-3 p-3">
								<div class="min-w-0 flex-1"><div class="font-medium">{dev.name}{dev.id === thisDevice ? ' · this device' : ''}</div>{#if dev.added}<div class="text-muted-foreground text-xs">Added {date(dev.added)}</div>{/if}</div>
								<Button size="sm" variant="secondary" onclick={() => removeDevice(dev)}>Remove</Button>
							</div>
						{/each}
					</div>
				{:else}
					<p class="text-muted-foreground">No devices get push notifications for you yet.</p>
				{/if}
				<Button size="sm" variant="secondary" href={OLD_SETTINGS} data-sveltekit-reload>Notification settings</Button>
			</Card.Content>
		</Card.Root>

		{#if me.jobs.length}
			<Card.Root>
				<Card.Header><Card.Title>My jobs in the queue</Card.Title></Card.Header>
				<Card.Content class="divide-y rounded-lg text-sm">
					{#each me.jobs as j, i (i)}
						<div class="py-2"><div class="font-medium">{j.filename || '?'}</div><div class="text-muted-foreground text-xs">{[j.status, j.printer].filter(Boolean).join(' · ')}</div></div>
					{/each}
				</Card.Content>
			</Card.Root>
		{/if}

		{#if me.commands.length}
			<Card.Root>
				<Card.Header><Card.Title>My recent commands</Card.Title></Card.Header>
				<Card.Content class="divide-y text-sm">
					{#each me.commands.slice(0, 8) as e, i (i)}
						<div class="flex items-center gap-3 py-2">
							<div class="min-w-0 flex-1"><div class="font-medium">{LABEL[e.action] ?? e.action}{paramText(e) ? ` · ${paramText(e)}` : ''}</div><div class="text-muted-foreground text-xs">{e.printer} · {new Date(e.time * 1000).toLocaleString()}</div></div>
							<span class="text-xs {e.result === 'ok' ? 'text-success' : 'text-danger'}">{e.result === 'ok' ? 'OK' : e.result}</span>
						</div>
					{/each}
				</Card.Content>
			</Card.Root>
		{/if}

		<Card.Root class="lg:col-span-2">
			<Card.Header><Card.Title>Account</Card.Title></Card.Header>
			<Card.Content class="divide-y text-sm">
				<div class="flex items-center gap-3 py-2"><div class="flex-1 font-medium">Password</div><Button size="sm" variant="secondary" href={resolve('/settings/password')}>Change</Button></div>
				<div class="flex items-center gap-3 py-2"><div class="flex-1"><div class="font-medium">Appearance</div><div class="text-muted-foreground text-xs">{theme.mode === 'system' ? `Follows the system (${theme.light ? 'light' : 'dark'} now)` : theme.light ? 'Light' : 'Dark'}</div></div><Button size="sm" variant="secondary" href={resolve('/settings')}>Change</Button></div>
				{#if me.sessions > 1}
					<div class="flex items-center gap-3 py-2"><div class="flex-1"><div class="font-medium">Signed in</div><div class="text-muted-foreground text-xs">on {me.sessions} devices or browsers</div></div><Button size="sm" variant="secondary" onclick={signOutOthers}>Sign out the others</Button></div>
				{:else if me.user}
					<div class="flex items-center gap-3 py-2"><div class="flex-1"><div class="font-medium">Signed in</div><div class="text-muted-foreground text-xs">only here</div></div><Button size="sm" variant="secondary" onclick={signOut}>Sign out</Button></div>
				{/if}
			</Card.Content>
		</Card.Root>
	</div>
{/if}
