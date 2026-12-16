<script lang="ts">
	// One plugin on Settings → Plugins: its state, its settings form (§7), its
	// test actions, and the live section the plugin publishes (settings.plugin, #182).
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronRight } from '@lucide/svelte';
	import PluginItem from './PluginItem.svelte';
	import { pluginUi } from './plugin-ui.svelte';
	import { actionValues, fieldVisible, settingsPatch, type PluginView, type SettingsField } from './plugin-ui';

	let { view = $bindable() }: { view: PluginView } = $props();

	const formOf = (v: PluginView) =>
		Object.fromEntries(v.fields.map((f) => [f.key, f.type === 'password' ? '' : f.type === 'bool' ? Boolean(f.value) : (f.value ?? '')])) as Record<string, unknown>;
	let form = $state<Record<string, unknown>>({});
	let toClear = $state<string[]>([]);
	let saving = $state(false);
	let running = $state<string | null>(null);
	let results = $state<Record<string, { ok: boolean; message: string }>>({});
	$effect.pre(() => {
		form = formOf(view);
		toClear = [];
	});

	const STATE: Record<string, { label: string; tone: string }> = {
		// plugins/host.py PluginState; "started" is the one that runs.
		started: { label: 'Running', tone: 'bg-success/15 text-success' },
		stopped: { label: 'Stopped', tone: 'bg-secondary text-secondary-foreground' },
		suspended: { label: 'Suspended', tone: 'bg-warning/15 text-warning' },
		disabled: { label: 'Disabled', tone: 'bg-danger/15 text-danger' },
		failed: { label: 'Failed', tone: 'bg-danger/15 text-danger' }
	};
	const stateOf = (s: string) => STATE[s] ?? { label: s.charAt(0).toUpperCase() + s.slice(1), tone: 'bg-secondary text-secondary-foreground' };

	const groups = $derived([
		{ key: null as string | null, label: '', description: '' },
		...view.groups
	].map((g) => ({ ...g, fields: view.fields.filter((f) => (f.group ?? null) === g.key && fieldVisible(f, form)) })).filter((g) => g.fields.length));
	const live = $derived(pluginUi.of('settings.plugin').find((i) => i.plugin_id === view.id));
	const patch = $derived(settingsPatch(view.fields, form, toClear));
	const dirty = $derived(Object.keys(patch.values).length > 0 || patch.clear.length > 0);
	const base = $derived(`/api/plugins/${encodeURIComponent(view.id)}`);

	async function save() {
		saving = true;
		const r = await fetch(`${base}/settings`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) }).catch(() => null);
		const d = await r?.json().catch(() => null);
		saving = false;
		if (!r?.ok) return toast.error(d?.error || 'Could not save');
		view = { ...view, ...d.settings };
		toast.success(`${view.name}: saved`);
	}

	function clearField(f: SettingsField) {
		if (!toClear.includes(f.key)) toClear = [...toClear, f.key];
		if (f.type !== 'password') form[f.key] = f.default ?? '';
	}

	async function run(action: PluginView['actions'][number]) {
		running = action.key;
		const r = await fetch(`${base}/actions/${encodeURIComponent(action.key)}`, {
			method: 'POST', headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ values: actionValues(view.fields, form, action) })
		}).catch(() => null);
		const d = await r?.json().catch(() => null);
		running = null;
		results[action.key] = !r ? { ok: false, message: 'No answer from Spooler' } : !r.ok ? { ok: false, message: d?.error || String(r.status) } : { ok: d?.ok !== false, message: d?.message ?? '' };
	}
</script>

<details class="group">
	<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
		<span class="min-w-0 flex-1">
			<span class="font-medium break-words">{view.name}</span>
			<span class="text-muted-foreground ml-1 text-xs">{view.version}</span>
		</span>
		<Badge variant="secondary" class={stateOf(view.state).tone}>{stateOf(view.state).label}</Badge>
		<ChevronRight class="text-muted-foreground size-4 shrink-0 transition-transform group-open:rotate-90" aria-hidden="true" />
	</summary>
	<div class="space-y-5 border-t px-4 py-4">
		{#if view.error}<p class="text-danger text-sm break-words" role="alert">{view.error}</p>{/if}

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
									<select {id} class="border-input bg-background h-9 w-full min-w-0 rounded-md border px-2 text-sm" bind:value={form[f.key]}>
										{#if !f.required}<option value="">—</option>{/if}
										{#each f.choices ?? [] as c (c)}<option value={c}>{c}</option>{/each}
									</select>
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
	</div>
</details>
