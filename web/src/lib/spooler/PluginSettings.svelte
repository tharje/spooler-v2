<script lang="ts">
	// One plugin on Settings → Plugins: its state, its settings form (§7), its
	// test actions, and the live section the plugin publishes (settings.plugin, #182).
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronRight } from '@lucide/svelte';
	import PluginItem from './PluginItem.svelte';
	import { pluginCall, pluginUi } from './plugin-ui.svelte';
	import { actionValues, fieldVisible, settingsPatch, TONE_BADGE, type PluginView, type SettingsField, type Tone } from './plugin-ui';
	import { ask } from './confirm.svelte';
	import { live as spoolerLive } from './live.svelte';

	let { view = $bindable(), onremoved }: { view: PluginView; onremoved?: () => void } = $props();

	const formOf = (v: PluginView) =>
		Object.fromEntries(v.fields.map((f) => [f.key, f.type === 'password' ? '' : f.type === 'bool' ? (f.value ?? null) : (f.value ?? '')])) as Record<string, unknown>;
	let form = $state<Record<string, unknown>>({});
	let toClear = $state<string[]>([]);
	let saving = $state(false);
	let running = $state<string | null>(null);
	let results = $state<Record<string, { ok: boolean; message: string }>>({});
	let open = $state(false);
	let deleteData = $state(false);
	let removing = $state(false);
	const canRemove = $derived(spoolerLive.perms.includes('plugins.install') || !spoolerLive.user);
	// An optional choice left empty: the select needs a value of its own for "none".
	const NONE = '\u0000none';
	$effect.pre(() => {
		form = formOf(view);
		toClear = [];
	});

	const STATE: Record<string, { label: string; tone: Tone }> = {
		// plugins/host.py PluginState; "started" is the one that runs.
		started: { label: 'Running', tone: 'success' },
		stopped: { label: 'Stopped', tone: 'neutral' },
		suspended: { label: 'Suspended', tone: 'warning' },
		disabled: { label: 'Disabled', tone: 'danger' },
		failed: { label: 'Failed', tone: 'danger' }
	};
	const stateOf = (s: string) => STATE[s] ?? { label: s.charAt(0).toUpperCase() + s.slice(1), tone: 'neutral' as Tone };

	const groups = $derived([
		{ key: null as string | null, label: '', description: '' },
		...view.groups
	].map((g) => ({ ...g, fields: view.fields.filter((f) => (f.group ?? null) === g.key && fieldVisible(f, form, view.fields)) })).filter((g) => g.fields.length));
	const live = $derived(pluginUi.of('settings.plugin').find((i) => i.plugin_id === view.id));
	const patch = $derived(settingsPatch(view.fields, form, toClear));
	const dirty = $derived(Object.keys(patch.values).length > 0 || patch.clear.length > 0);
	const base = $derived(`/api/plugins/${encodeURIComponent(view.id)}`);

	async function save() {
		saving = true;
		const res = await pluginCall(`${base}/settings`, 'PATCH', patch);
		saving = false;
		if (!res.ok) return toast.error(`Could not save: ${res.message}`);
		view = { ...view, ...(res.data?.settings as Partial<PluginView>) };
		toast.success(`${view.name}: saved`);
	}

	function clearField(f: SettingsField) {
		if (!toClear.includes(f.key)) toClear = [...toClear, f.key];
		if (f.type !== 'password') form[f.key] = f.default ?? '';
	}

	async function run(action: PluginView['actions'][number]) {
		running = action.key;
		const res = await pluginCall(`${base}/actions/${encodeURIComponent(action.key)}`, 'POST', { values: actionValues(view.fields, form, action) });
		running = null;
		results[action.key] = { ok: res.ok, message: res.message };
	}

	async function removePlugin() {
		if (!(await ask({
			title: `Remove ${view.name}?`,
			description: deleteData
				? 'Its code, settings, secrets and stored data will be removed.'
				: 'Its code will be removed. Its settings, secrets and stored data are kept.',
			action: 'Remove', destructive: true
		}))) return;
		removing = true;
		try {
			const r = await fetch(`${base}${deleteData ? '?data=1' : ''}`, { method: 'DELETE' }).catch(() => null);
			const d = await r?.json().catch(() => null);
			if (!r?.ok) return void toast.error(String(d?.error ?? 'Could not remove the plugin'));
			toast.success(`${view.name} removed`);
			onremoved?.();
		} finally {
			removing = false;
		}
	}
</script>

<Collapsible.Root bind:open>
	<Collapsible.Trigger class="hover:bg-accent flex w-full items-center gap-3 rounded-xl px-4 py-3 text-left">
		<span class="min-w-0 flex-1">
			<span class="font-medium break-words">{view.name}</span>
			<span class="text-muted-foreground ml-1 text-xs">{view.version}</span>
		</span>
		<Badge variant="secondary" class={TONE_BADGE[stateOf(view.state).tone]}>{stateOf(view.state).label}</Badge>
		<ChevronRight class="text-muted-foreground size-4 shrink-0 transition-transform {open ? 'rotate-90' : ''}" aria-hidden="true" />
	</Collapsible.Trigger>
	<Collapsible.Content class="space-y-5 border-t px-4 py-4">
		{#if view.error}<p class="text-danger text-sm break-words" role="alert">{view.error}</p>{/if}
		{#if view.notify}
			<p class="text-muted-foreground text-xs">
				Notifications: {view.notify.enabled ? 'enabled' : 'off'} — up to {view.notify.burst} at once, {view.notify.per_hour} per hour. Change consent under Settings → Notifications.
			</p>
		{/if}

		{#each groups as g (g.key)}
			<section class="space-y-4">
				{#if g.label}
					<div>
						<h3 class="text-sm font-medium">{g.label}</h3>
						{#if g.description}<p class="text-muted-foreground text-xs">{g.description}</p>{/if}
					</div>
				{/if}
				{#each g.fields as f (f.key)}
					{@const id = `pl-${view.id}-${f.key}`}
					<div class="space-y-1.5">
						{#if f.type === 'bool'}
							<div class="flex items-center justify-between gap-3">
								<Label for={id} class="font-normal">{f.label}</Label>
								<Switch {id} checked={!!form[f.key]} onCheckedChange={(v) => (form[f.key] = v)} />
							</div>
						{:else}
							<Label for={id} class="font-normal">{f.label}{f.required ? ' *' : ''}</Label>
							<div class="flex gap-2">
								{#if f.type === 'choice'}
									<Select.Root type="single" value={(form[f.key] as string) || NONE} onValueChange={(v) => (form[f.key] = v === NONE ? '' : v)}>
										<Select.Trigger {id} class="w-full min-w-0">{(form[f.key] as string) || '—'}</Select.Trigger>
										<Select.Content>
											{#if !f.required}<Select.Item value={NONE} label="—">—</Select.Item>{/if}
											{#each f.choices ?? [] as c (c)}<Select.Item value={c} label={c}>{c}</Select.Item>{/each}
										</Select.Content>
									</Select.Root>
								{:else}
									<Input {id} autocomplete="off"
										type={f.type === 'password' ? 'password' : f.type === 'int' || f.type === 'float' ? 'number' : f.type === 'url' ? 'url' : 'text'}
										step={f.type === 'float' ? 'any' : undefined} min={f.min} max={f.max}
										placeholder={f.type === 'password' ? (f.set && !toClear.includes(f.key) ? '•••• (leave blank to keep)' : 'Not set') : f.placeholder}
										value={form[f.key] as string} oninput={(e) => (form[f.key] = e.currentTarget.value)} />
								{/if}
								{#if f.type === 'password' && f.set && !toClear.includes(f.key)}
									<Button size="sm" variant="secondary" class="h-9" onclick={() => clearField(f)}>Clear</Button>
								{/if}
							</div>
							{#if f.type === 'password' && (f.set || f.error)}
								<p class="text-xs {f.error ? 'text-danger' : 'text-muted-foreground'}">
									{f.error ?? (toClear.includes(f.key) ? 'Will be removed when you save' : f.set ? 'Saved' : 'Not set')}
								</p>
							{/if}
						{/if}
						{#if f.help}<p class="text-muted-foreground text-xs">{f.help}</p>{/if}
					</div>
				{/each}
			</section>
		{/each}

		{#if view.fields.length || view.actions.length}
			<div class="flex flex-wrap items-center gap-2">
				{#if view.fields.length}<Button size="sm" disabled={!dirty || saving} onclick={save}>{saving ? 'Saving…' : 'Save'}</Button>{/if}
				{#each view.actions as a (a.key)}
					<Button size="sm" variant="secondary" disabled={running !== null || view.state !== 'started'} onclick={() => run(a)}>{running === a.key ? 'Running…' : a.label}</Button>
				{/each}
			</div>
			{#each view.actions as a (a.key)}
				{#if results[a.key]}<p class="text-xs break-words {results[a.key].ok ? 'text-success' : 'text-danger'}" role="status">{a.label}: {results[a.key].message || (results[a.key].ok ? 'OK' : 'Failed')}</p>{/if}
			{/each}
		{:else if !live}
			<p class="text-muted-foreground text-sm">This plugin has no settings.</p>
		{/if}

		{#if live?.components.length}
			<div class="border-t pt-4"><PluginItem item={live} /></div>
		{/if}

		{#if canRemove}
			<div class="space-y-2 border-t pt-4">
				<div class="flex items-center justify-between gap-3">
					<Label for={`pl-${view.id}-delete-data`} class="font-normal">Also delete its data and secrets</Label>
					<Switch id={`pl-${view.id}-delete-data`} bind:checked={deleteData} />
				</div>
				<Button size="sm" variant="destructive" disabled={removing} onclick={removePlugin}>{removing ? 'Removing…' : 'Remove plugin'}</Button>
			</div>
		{/if}
	</Collapsible.Content>
</Collapsible.Root>
