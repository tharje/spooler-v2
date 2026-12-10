<script lang="ts">
	// Features: switch Spooler's optional parts on and off, grouped as the current
	// settings page does (public/app-integrations.js). Enforced on the server.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronRight, TriangleAlert } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';

	type F = { key: string; name: string; description: string; enabled: boolean; locked?: boolean; lock_reason?: string | null; missing?: boolean; risky?: boolean };
	const GROUPS = [
		{ title: 'Monitoring', keys: ['camera', 'print_snapshot', 'spaghetti_detection', 'dataset_collection'] },
		{ title: 'Notifications', keys: ['notifications'] },
		{ title: 'Integrations', keys: ['mqtt_integration', 'telegram_commands'] },
		{ title: 'Data', keys: ['backup', 'statistics', 'service_log'] },
		{ title: 'Printing', keys: ['job_queue', 'slicer_upload', 'print_requests', 'webhook_buttons', 'advanced_control'] },
		{ title: 'Services', keys: ['spoolman', 'canvas_autolink', 'update_check'] }
	];

	const features = $derived(live.features as unknown as Record<string, F>);
	let loginOff = $state(false);
	onMount(async () => {
		const r = await fetch('/api/security-status').catch(() => null);
		if (r?.ok) loginOff = (await r.json()).auth_enabled === false;
	});

	async function toggle(f: F, enabled: boolean) {
		if (enabled && f.risky && !(await ask({ title: `${f.name} is marked risky. Enable it?`, action: 'Enable' }))) return;
		const r = await fetch('/api/features', { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key: f.key, enabled }) }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) return toast.error(d?.error || 'Could not update feature');
		live.applyFeatures(d.features);
	}
</script>

<SettingsHeader title="Features" description="Switch Spooler's optional parts on and off." />

{#if loginOff}
	<p class="mb-4 flex max-w-2xl gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-warning">
		<TriangleAlert class="size-4 shrink-0" />Login is switched off (AUTH_ENABLED=false). Anyone on your network can use Spooler, so features that act on the printers are locked off.
	</p>
{/if}

<div class="max-w-2xl space-y-3">
	{#each GROUPS as g (g.title)}
		{@const present = g.keys.filter((k) => features[k])}
		{#if present.length}
			{@const on = present.filter((k) => features[k].enabled).length}
			<Card.Root class="gap-0 py-0">
				<details class="group">
					<summary class="hover:bg-accent flex cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3">
						<span class="flex-1 font-medium">{g.title}</span>
						<Badge variant="secondary">{on ? `${on} of ${present.length} on` : 'none on'}</Badge>
						<ChevronRight class="text-muted-foreground size-4 transition-transform group-open:rotate-90" />
					</summary>
					<div class="divide-y border-t">
						{#each present as k (k)}
							{@const f = features[k]}
							<div class="flex items-center gap-4 px-4 py-3">
								<div class="min-w-0 flex-1">
									<div class="text-sm font-medium">{f.name}</div>
									<div class="text-muted-foreground text-xs">{f.description}</div>
									{#if f.locked}<div class="mt-1 text-xs text-warning">{f.lock_reason || 'Locked off by server configuration'}</div>
									{:else if f.missing}<div class="mt-1 text-xs text-warning">Needs settings first (see Services and data)</div>{/if}
								</div>
								<Switch checked={f.enabled} disabled={f.locked} aria-label={f.name} onCheckedChange={(v) => toggle(f, v)} />
							</div>
						{/each}
					</div>
				</details>
			</Card.Root>
		{/if}
	{/each}
</div>
