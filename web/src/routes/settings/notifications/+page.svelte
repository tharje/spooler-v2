<script lang="ts">
	// Notifications, as the previous settings page. An
	// admin (settings.manage) edits the shared setup: channels, thresholds,
	// pictures and the events those channels get; their own devices follow it.
	// Everyone else picks only which events reach their own devices and channels.
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { Camera, ChevronRight, LoaderCircle } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { subscribePush, unsubscribePush } from '#lib/spooler/push.js';
	import { consentedPluginCount, normalizePluginNotifications, notificationSettingsBody, userNotificationEvents, type PluginNotify } from '#lib/spooler/plugin-notify.js';

	type Param = { name: string; label: string; def: number; min: number; max: number };
	type Ev = { key: string; label: string; desc: string; image?: boolean; param?: Param; perm?: string };
	type Setting = { enabled: boolean; image?: boolean; [k: string]: number | boolean | undefined };

	const t = (name: string, label: string, def: number, max: number): Param => ({ name, label, def, min: 1, max });
	const GROUPS: { key: string; title: string; sub: string; events: Ev[] }[] = [
		{ key: 'progress', title: 'Print progress', sub: 'Started, complete, paused, layer checkpoint', events: [
			{ key: 'finished', label: 'Print complete', desc: 'When a print finishes or is cancelled', image: true },
			{ key: 'layer', label: 'Layer checkpoint', desc: 'When a specific layer number is reached', image: true, param: { name: 'layer', label: 'Notify at layer', def: 1, min: 1, max: 100000 } },
			{ key: 'started', label: 'Print started', desc: 'When a print begins', image: true },
			{ key: 'paused', label: 'Print paused', desc: "When a print pauses, with the cause (pauses you start from Spooler aren't announced)", image: true }
		] },
		{ key: 'problems', title: 'Problems', sub: 'Errors, filament runout, possible failure, overheat, offline', events: [
			{ key: 'nozzle_printing', label: 'Nozzle overheat', desc: 'When the nozzle exceeds a temperature during printing', param: t('threshold', 'Temperature (°C)', 260, 400) },
			{ key: 'error', label: 'Print error', desc: 'When the printer reports an error, with the cause and code when known -- during a print, or a standalone run (e.g. a failed bed levelling/calibration)', image: true },
			{ key: 'filament_runout', label: 'Filament runout', desc: 'When the printer stops because filament ran out', image: true },
			{ key: 'spaghetti', label: 'Possible print failure', desc: 'When the spaghetti detector thinks a print is failing (set up under Services and data)', image: true },
			{ key: 'offline', label: 'Printer offline', desc: 'When a printer has been unreachable for a while, and when it comes back', param: { name: 'minutes', label: 'Minutes offline before notifying', def: 5, min: 1, max: 1440 } }
		] },
		{ key: 'status', title: 'Reminders and status', sub: 'Nozzle hot or cooled, bed cooled, spool low, firmware, service', events: [
			{ key: 'nozzle_idle', label: 'Nozzle still hot', desc: 'When the nozzle is above a set temperature while idle', param: t('threshold', 'Temperature (°C)', 50, 400) },
			{ key: 'nozzle_cooled', label: 'Nozzle cooled down', desc: 'When the nozzle was hot while idle and has cooled below a set temperature — for power-off automations', param: t('threshold', 'Temperature (°C)', 50, 400) },
			{ key: 'bed_cooled', label: 'Bed cooled down', desc: 'When the print bed has cooled below a set temperature — for power-off automations and safe part removal', param: t('threshold', 'Temperature (°C)', 40, 120) },
			{ key: 'spool_low', label: 'Spool almost empty', desc: 'When a spool drops below a set amount of filament', param: t('threshold', 'Remaining (g)', 100, 5000) },
			{ key: 'firmware', label: 'Firmware changed', desc: 'When a printer reports a different firmware version than before (and whether it is tested with Spooler)' },
			{ key: 'service', label: 'Service due', desc: 'When a service reminder in the logbook has come due (set under Service)' },
			{ key: 'auto_power_off', label: 'Switched off after cooldown', desc: "When Spooler switches a printer's plug off after a print, once the nozzle has cooled (switch it on per power button)" },
			{ key: 'requests', label: 'New print request', desc: 'When someone asks for a print (only sent to those who handle requests)', perm: 'requests.manage' }
		] }
	];

	const CHANNELS = [
		{ key: 'webpush', feature: 'notify_webpush', title: 'Browser push', prefix: null, help: 'Notifications on this device, even when the app is closed. Allow notifications in your browser when asked.' },
		{ key: 'ntfy', feature: 'notify_ntfy', title: 'ntfy', prefix: 'ntfy.', help: 'ntfy.sh or your own ntfy server. Install the ntfy app and subscribe to the topic.' },
		{ key: 'telegram', feature: 'notify_telegram', title: 'Telegram', prefix: 'telegram.', help: 'Create a bot with @BotFather, send it a message, and enter the bot token and your chat ID. For a group with topics, add the topic number too (the number in the topic link, e.g. t.me/c/123/7 → 7).' },
		{ key: 'discord', feature: 'notify_discord', title: 'Discord', prefix: 'discord.', help: 'Channel settings → Integrations → Webhooks → copy the webhook address.' },
		{ key: 'webhook', feature: 'notify_webhook', title: 'Webhook', prefix: 'webhook.', help: 'Spooler sends each notification as JSON (POST) to this address.' },
		{ key: 'mqtt', feature: 'notify_mqtt', title: 'MQTT', prefix: 'mqtt.', help: 'Publishes each notification as JSON to a topic on your MQTT broker (spooler/notification), with the picture on spooler/notification/image. Uses the broker set under Services and data → MQTT; automations on your broker (Home Assistant among them) can act on it.' }
	];
	const MY_INFO: Record<string, { title: string; help: string }> = {
		ntfy: { title: 'ntfy', help: 'ntfy.sh or your own ntfy server. Install the ntfy app and subscribe to your topic.' },
		telegram: { title: 'Telegram', help: 'Send any message to the Spooler bot, then enter your chat ID (e.g. from @userinfobot). The bot token is only needed if you want to use your own bot.' },
		discord: { title: 'Discord', help: 'Channel settings → Integrations → Webhooks → copy the webhook address.' },
		webhook: { title: 'Webhook', help: 'Spooler sends each of your notifications as JSON (POST) to this address.' }
	};
	const MY_LABEL: Record<string, string> = {
		'ntfy.url': 'ntfy server (blank = ntfy.sh)', 'ntfy.topic': 'ntfy topic', 'ntfy.token': 'ntfy access token (optional)',
		'telegram.chat_id': 'Your Telegram chat ID', 'telegram.thread_id': 'Topic number (optional, for groups with topics)',
		'telegram.token': 'Own bot token (optional)', 'discord.webhook': 'Discord webhook address', 'webhook.url': 'Webhook address'
	};

	type Field = { key: string; label: string; type: string; value?: string | number | boolean; set?: boolean; locked?: boolean };
	type Feat = { key: string; enabled: boolean; missing?: boolean; locked?: boolean };
	type MyChan = { enabled: boolean; configured: boolean; fields: { key: string; secret: boolean; set: boolean; value: string }[] };

	const admin = $derived(live.perms.includes('settings.manage'));
	const ownChannels = $derived(live.perms.includes('notify.channels'));
	const allowed = (e: Ev) => !e.perm || live.perms.includes(e.perm);

	let loading = $state(true);
	let saving = $state(false);
	let s = $state<Record<string, Setting>>({});
	let pluginNotifications = $state<PluginNotify[]>([]);
	const consentCount = $derived(consentedPluginCount(pluginNotifications));
	let ceiling = $state<string | number>('');
	let fields = $state<Field[]>([]);
	let tests = $state<Record<string, { ok: boolean; message: string } | null>>({});
	let draft = $state<Record<string, string | number | boolean>>({}); // shared channel inputs
	let myChans = $state<Record<string, MyChan>>({});
	let myDraft = $state<Record<string, Record<string, string>>>({});
	const feat = $derived(live.features as unknown as Record<string, Feat>);

	function fill(raw: Record<string, Partial<Setting>>) {
		const out: Record<string, Setting> = {};
		for (const g of GROUPS)
			for (const e of g.events) {
				const v = raw[e.key] ?? {};
				out[e.key] = { enabled: !!v.enabled };
				if (e.image) out[e.key].image = !!v.image;
				if (e.param) out[e.key][e.param.name] = (v[e.param.name] as number | undefined) ?? e.param.def;
			}
		s = out;
	}

	// keep: what has been typed into the other channels survives a reload (after
	// a test or a Remove), instead of being reset to the saved values.
	async function loadShared(keep = false) {
		const r = await fetch('/api/integrations').catch(() => null);
		if (!r?.ok) return;
		const d = await r.json();
		fields = d.fields;
		tests = d.tests ?? {};
		const ceilingField = (d.fields as Field[]).find((f) => f.key === 'notify.plugin_per_hour');
		if (ceilingField && (!keep || ceiling === '')) ceiling = String(ceilingField.value ?? '');
		const typed = keep ? { ...draft } : {};
		draft = { ...Object.fromEntries((d.fields as Field[]).filter((f) => CHANNELS.some((c) => c.prefix && f.key.startsWith(c.prefix))).map((f) => [f.key, f.type === 'secret' ? '' : (f.value ?? (f.type === 'bool' ? false : ''))])), ...typed };
	}
	async function loadMine() {
		const r = await fetch('/api/my-channels').catch(() => null);
		if (!r?.ok) return;
		setMine((await r.json()).channels ?? {});
	}
	function setMine(ch: Record<string, MyChan>) {
		myChans = ch;
		myDraft = Object.fromEntries(Object.entries(ch).map(([k, c]) => [k, Object.fromEntries(c.fields.map((f) => [f.key, f.secret ? '' : f.value || '']))]));
	}

	function setPluginNotifications(raw: unknown) {
		pluginNotifications = normalizePluginNotifications(raw);
	}

	async function refreshNotificationData() {
		const r = await fetch(admin ? '/api/notification-settings' : '/api/my-notifications').catch(() => null);
		const d = r?.ok ? await r.json().catch(() => ({})) : {};
		setPluginNotifications(d.plugin_notifications);
	}

	async function setConsent(p: PluginNotify, enabled: boolean) {
		const r = await fetch(`/api/plugins/${encodeURIComponent(p.id)}/notify`, {
			method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled })
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not update plugin notifications');
		await refreshNotificationData();
		toast(enabled ? `${p.name} notifications enabled` : `${p.name} notifications disabled`);
	}

	onMount(async () => {
		// Wait for the permissions: they decide which form this is.
		for (let i = 0; i < 50 && !live.perms.length; i++) await new Promise((r) => setTimeout(r, 100));
		if (admin) await loadShared();
		if (ownChannels) await loadMine();
		const r = await fetch(admin ? '/api/notification-settings' : '/api/my-notifications').catch(() => null);
		const d = r?.ok ? await r.json().catch(() => ({})) : {};
		setPluginNotifications(d.plugin_notifications);
		// Shape a user's own on/off choices like the shared settings, so one form fills both.
		fill(admin ? d : Object.fromEntries(Object.entries(d.events ?? {}).map(([k, on]) => [k, { enabled: !!on }])));
		loading = false;
	});

	const onCount = (g: (typeof GROUPS)[number]) => {
		const evs = g.events.filter(allowed);
		const on = evs.filter((e) => s[e.key]?.enabled).length;
		return on ? `${on} of ${evs.length} on` : 'None on';
	};

	// ── Shared channels (admin) ──
	async function setChannel(feature: string, enabled: boolean) {
		const r = await fetch('/api/features', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: feature, enabled }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not update');
		live.applyFeatures(d.features);
	}
	// Blank secrets mean "unchanged"; a bool is sent as a bool.
	async function saveChannelFields(prefix: string | null) {
		if (!prefix) return true;
		const values: Record<string, string | number | boolean> = {};
		for (const f of fields.filter((x) => x.key.startsWith(prefix) && !x.locked)) values[f.key] = draft[f.key];
		if (!Object.keys(values).length) return true;
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values }) }).catch(() => null);
		if (!r?.ok) {
			toast.error((await r?.json().catch(() => ({})))?.error || 'Could not save');
			return false;
		}
		return true;
	}
	async function clearField(key: string) {
		const r = await fetch('/api/integrations', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ clear: [key] }) }).catch(() => null);
		if (r?.ok) {
			await loadShared(true);
			draft[key] = '';
			toast('Removed');
		} else toast.error('Could not remove');
	}
	let testing = $state<string | null>(null);
	async function testChannel(c: (typeof CHANNELS)[number]) {
		testing = c.key;
		try {
			if (c.key === 'webpush') {
				if ((await Notification.requestPermission()) !== 'granted') return toast.error('Allow notifications in browser settings first');
				if (!(await subscribePush())) return toast.error('Could not register push subscription');
				const r = await fetch('/api/push-test', { method: 'POST' }).catch(() => null);
				if (r?.ok) toast('Test notification sent — check your phone');
				else toast.error((await r?.json().catch(() => ({})))?.error || 'Failed to send test notification');
				return;
			}
			if (!(await saveChannelFields(c.prefix))) return;
			const r = await fetch(`/api/integrations/${encodeURIComponent(c.key)}/test`, { method: 'POST' }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (r?.status === 403) toast.error('Switch this channel on first');
			else if (d?.ok) toast(d.message || 'Sent');
			else toast.error(d?.message || 'Failed');
			await loadShared(true);
		} finally {
			testing = null;
		}
	}

	// ── My channels ──
	async function patchMine(body: object) {
		const r = await fetch('/api/my-channels', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) {
			toast.error(d?.error || 'Could not save');
			return null;
		}
		return d.channels as Record<string, MyChan>;
	}
	async function saveMine(key: string) {
		const ch = await patchMine({ channel: key, enabled: myChans[key].enabled, values: myDraft[key] });
		return !!ch;
	}
	async function testMine(key: string) {
		testing = 'my-' + key;
		try {
			if (!(await saveMine(key))) return;
			const r = await fetch(`/api/my-channels/${encodeURIComponent(key)}/test`, { method: 'POST' }).catch(() => null);
			const d = await r?.json().catch(() => ({}));
			if (d?.ok) toast(d.message || 'Sent');
			else toast.error(d?.message || 'Failed');
		} finally {
			testing = null;
		}
	}
	async function clearMine(key: string, field: string) {
		const ch = await patchMine({ channel: key, clear: [field] });
		if (ch) {
			setMine(ch);
			toast('Removed');
		}
	}

	// ── Save ──
	async function save() {
		saving = true;
		try {
			// Browser push needs this browser's permission. Other channels don't, so a refusal must not block saving.
			const anyOn = Object.values(s).some((v) => v.enabled);
			if (live.enabled('notify_webpush') && 'Notification' in window) {
				if (anyOn) {
					if ((await Notification.requestPermission()) !== 'granted') toast('Browser notifications are blocked — other channels still work');
					else if (!(await subscribePush())) toast('Push subscription failed — browser notifications may not arrive when the app is closed');
				} else await unsubscribePush();
			}
			if (ownChannels) for (const k of Object.keys(myChans)) if (!(await saveMine(k))) return;
			if (admin && ceiling !== '') {
				const cr = await fetch('/api/integrations', {
					method: 'PATCH', headers: { 'Content-Type': 'application/json' },
					body: JSON.stringify({ values: { 'notify.plugin_per_hour': Number(ceiling) } })
				}).catch(() => null);
				const cd = await cr?.json().catch(() => ({}));
				if (!cr?.ok) return toast.error(cd?.error || 'Could not save the plugin notification limit');
			}
			let r: Response | null;
			if (admin) {
				for (const c of CHANNELS) if (!(await saveChannelFields(c.prefix))) return;
				r = await fetch('/api/notification-settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(notificationSettingsBody(s, pluginNotifications)) }).catch(() => null);
				// An admin's own devices follow the shared setup.
				if (r?.ok) await fetch('/api/my-notifications', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events: null }) }).catch(() => {});
			} else {
				const coreEvents = Object.fromEntries(Object.entries(s).map(([k, v]) => [k, !!v.enabled]));
				const events = userNotificationEvents(coreEvents, pluginNotifications);
				r = await fetch('/api/my-notifications', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events }) }).catch(() => null);
			}
			if (r?.ok) {
				toast('Notification settings saved');
				goto(resolve('/settings'));
			} else toast.error('Failed to save notification settings');
		} finally {
			saving = false;
		}
	}
</script>

<SettingsHeader title="Notifications" description={admin ? 'Where notifications go, and which events send one.' : 'Which events reach your own devices and channels.'} />

{#if loading}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<div class="max-w-2xl space-y-3">
		{#if admin}
			{@const on = CHANNELS.filter((c) => feat[c.feature]?.enabled && !feat[c.feature]?.missing).length}
			<Card.Root class="gap-0 py-0">
				<details class="group/g">
					<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
						<div class="flex-1"><div class="font-medium">Shared channels</div><div class="text-muted-foreground text-xs">Browser push, ntfy, Telegram, Discord, webhook, MQTT</div></div>
						<Badge variant="secondary">{on ? `${on} on` : 'None on'}</Badge>
						<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/g:rotate-90" />
					</summary>
					<div class="divide-y border-t">
						{#each CHANNELS as c (c.key)}
							{@const f = feat[c.feature]}
							{#if f}
								<details class="group/c">
									<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 px-4 py-3">
										<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/c:rotate-90" />
										<span class="flex-1 text-sm font-medium">{c.title}</span>
										<span class="text-xs {f.missing ? 'text-warning' : 'text-muted-foreground'}">{f.missing ? 'Not set up' : f.enabled ? 'On' : 'Off'}</span>
										<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
										<span onclick={(e) => e.stopPropagation()}><Switch checked={f.enabled} disabled={f.locked} aria-label="{c.title} on" onCheckedChange={(v) => setChannel(c.feature, v)} /></span>
									</summary>
									<div class="space-y-3 px-4 pb-4 pl-11">
										<p class="text-muted-foreground text-xs">{c.help}</p>
										{#each fields.filter((x) => c.prefix && x.key.startsWith(c.prefix)) as fl (fl.key)}
											{#if fl.type === 'bool'}
												<div class="flex items-center justify-between gap-3"><Label class="font-normal">{fl.label}</Label><Switch checked={!!draft[fl.key]} disabled={fl.locked} onCheckedChange={(v) => (draft[fl.key] = v)} /></div>
											{:else}
												<div class="space-y-1.5">
													<Label for="f-{fl.key}" class="font-normal">{fl.label}</Label>
													<div class="flex gap-2">
														<Input id="f-{fl.key}" type={fl.type === 'secret' ? 'password' : fl.type === 'int' ? 'number' : 'text'} autocomplete="off" disabled={fl.locked}
															placeholder={fl.type === 'secret' ? (fl.set ? '•••• (leave blank to keep)' : 'Not set') : ''}
															value={draft[fl.key] as string} oninput={(e) => (draft[fl.key] = e.currentTarget.value)} />
														{#if fl.type === 'secret' && fl.set && !fl.locked}<Button size="sm" variant="secondary" onclick={() => clearField(fl.key)}>Remove</Button>{/if}
													</div>
												</div>
											{/if}
										{/each}
										<div class="flex items-center gap-3">
											<Button size="sm" variant="secondary" disabled={testing === c.key} onclick={() => testChannel(c)}>{testing === c.key ? 'Sending…' : 'Send test'}</Button>
											{#if tests[c.key]}<span class="text-xs {tests[c.key]?.ok ? 'text-success' : 'text-danger'}">{tests[c.key]?.message}</span>{/if}
										</div>
									</div>
								</details>
							{/if}
						{/each}
					</div>
				</details>
			</Card.Root>
		{/if}

		{#if ownChannels && Object.keys(myChans).length}
			{@const on = Object.values(myChans).filter((c) => c.enabled && c.configured).length}
			<Card.Root class="gap-0 py-0">
				<details class="group/g">
					<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
						<div class="flex-1"><div class="font-medium">My channels</div><div class="text-muted-foreground text-xs">Your own ntfy, Telegram, Discord or webhook</div></div>
						<Badge variant="secondary">{on ? `${on} on` : 'None on'}</Badge>
						<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/g:rotate-90" />
					</summary>
					<div class="divide-y border-t">
						{#each Object.entries(myChans) as [key, ch] (key)}
							<details class="group/c">
								<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 px-4 py-3">
									<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/c:rotate-90" />
									<span class="flex-1 text-sm font-medium">{MY_INFO[key]?.title ?? key}</span>
									<span class="text-xs {ch.configured ? 'text-muted-foreground' : 'text-warning'}">{!ch.configured ? 'Not set up' : ch.enabled ? 'On' : 'Off'}</span>
									<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
									<span onclick={(e) => e.stopPropagation()}><Switch bind:checked={myChans[key].enabled} aria-label="My {MY_INFO[key]?.title ?? key} on" /></span>
								</summary>
								<div class="space-y-3 px-4 pb-4 pl-11">
									<p class="text-muted-foreground text-xs">{MY_INFO[key]?.help}</p>
									{#each ch.fields as fl (fl.key)}
										<div class="space-y-1.5">
											<Label for="my-{fl.key}" class="font-normal">{MY_LABEL[fl.key] ?? fl.key}</Label>
											<div class="flex gap-2">
												<Input id="my-{fl.key}" type={fl.secret ? 'password' : 'text'} autocomplete="off" placeholder={fl.secret ? (fl.set ? '•••• (leave blank to keep)' : 'Not set') : ''} bind:value={myDraft[key][fl.key]} />
												{#if fl.secret && fl.set}<Button size="sm" variant="secondary" onclick={() => clearMine(key, fl.key)}>Remove</Button>{/if}
											</div>
										</div>
									{/each}
									<Button size="sm" variant="secondary" disabled={testing === 'my-' + key} onclick={() => testMine(key)}>{testing === 'my-' + key ? 'Sending…' : 'Send test'}</Button>
								</div>
							</details>
						{/each}
					</div>
				</details>
			</Card.Root>
		{/if}

		{#if pluginNotifications.length}
			<Card.Root class="gap-0 py-0">
				<details class="group/g" open>
					<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
						<div class="flex-1"><div class="font-medium">Plugins</div><div class="text-muted-foreground text-xs">{admin ? 'Plugin notifications, consent and their events' : 'Events from installed plugins'}</div></div>
						<Badge variant="secondary">{consentCount ? `${consentCount} on` : 'None on'}</Badge>
						<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/g:rotate-90" />
					</summary>
					<div class="divide-y border-t">
						{#if admin}
							<div class="space-y-2 px-4 py-3">
								<p class="text-muted-foreground text-xs">Plugins ask Spooler to notify people; consent is off by default. Enabling a plugin seeds its templates as events (on), which you can switch off below or people can change for their own devices. Plugin notifications may include a camera picture or an attached image.</p>
								<div class="flex flex-wrap items-center gap-2">
									<Label for="plugin-ceiling" class="text-xs font-normal">Maximum per plugin per hour</Label>
									<Input id="plugin-ceiling" type="number" min={1} class="h-8 w-24" value={ceiling} oninput={(e) => (ceiling = e.currentTarget.value)} />
									<span class="text-muted-foreground text-xs">default 60</span>
								</div>
							</div>
						{/if}
						{#each pluginNotifications as p (p.id)}
							<div class="space-y-3 px-4 py-3">
								<div class="flex flex-wrap items-center gap-3">
									<div class="min-w-0 flex-1">
										<div class="text-sm font-medium break-words">{p.name} <span class="text-muted-foreground text-xs font-normal">{p.version}</span></div>
										<div class="text-muted-foreground text-xs">At most {p.burst} at once, {p.per_hour} per hour · pictures may be attached</div>
										{#if p.over_ceiling}<div class="text-warning text-xs">Above the admin limit of {p.ceiling}/h — notifications are muted until the ceiling is raised.</div>{/if}
									</div>
									{#if admin}
										<Switch checked={p.consent} aria-label="{p.name} notifications on" onCheckedChange={(v) => setConsent(p, v)} />
									{:else if !p.consent}
										<Badge variant="secondary">Not enabled by an admin</Badge>
									{/if}
								</div>
								{#each p.templates as t (t.event)}
									<div class="flex items-start gap-4 pl-1">
										<div class="min-w-0 flex-1">
											<div class="text-sm">{t.label}</div>
											{#if t.description}<div class="text-muted-foreground text-xs">{t.description}</div>{/if}
										</div>
										<Switch bind:checked={t.enabled} aria-label={t.label} />
									</div>
								{/each}
							</div>
						{/each}
					</div>
				</details>
			</Card.Root>
		{/if}

		{#each GROUPS as g (g.key)}
			<Card.Root class="gap-0 py-0">
				<details class="group/g">
					<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
						<div class="flex-1"><div class="font-medium">{g.title}</div><div class="text-muted-foreground text-xs">{g.sub}</div></div>
						<Badge variant="secondary">{onCount(g)}</Badge>
						<ChevronRight class="text-muted-foreground size-4 transition-transform group-open/g:rotate-90" />
					</summary>
					<div class="divide-y border-t">
						{#each g.events.filter(allowed) as e (e.key)}
							{#if s[e.key]}
								<div class="space-y-2 px-4 py-3">
									<div class="flex items-center gap-4">
										<div class="min-w-0 flex-1"><div class="text-sm font-medium">{e.label}</div><div class="text-muted-foreground text-xs">{e.desc}</div></div>
										<Switch bind:checked={s[e.key].enabled} aria-label={e.label} />
									</div>
									<!-- Thresholds and pictures are part of the shared setup: an admin's. -->
									{#if admin && s[e.key].enabled && (e.param || e.image)}
										<div class="flex flex-wrap items-center gap-4 pl-1">
											{#if e.param}
												<label class="text-muted-foreground flex items-center gap-2 text-xs">{e.param.label}
													<Input type="number" class="h-8 w-24" min={e.param.min} max={e.param.max} value={s[e.key][e.param.name] as number}
														oninput={(ev) => (s[e.key][e.param!.name] = parseFloat(ev.currentTarget.value) || e.param!.def)} /></label>
											{/if}
											{#if e.image}
												<label class="text-muted-foreground flex items-center gap-2 text-xs"><Checkbox bind:checked={s[e.key].image as boolean} /><Camera class="size-3.5" />Include photo</label>
											{/if}
										</div>
									{/if}
								</div>
							{/if}
						{/each}
					</div>
				</details>
			</Card.Root>
		{/each}

		<p class="text-muted-foreground px-1 text-xs">
			{admin ? 'Events are sent to the shared channels above, and to your own devices and channels.' : 'These choices are for your own devices and channels. Thresholds and the shared channels are set by an admin. You only hear about printers you have access to.'}
		</p>
		<Button onclick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>
	</div>
{/if}
