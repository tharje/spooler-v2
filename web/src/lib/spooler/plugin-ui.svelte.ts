// The plugin items this user may see (GET /api/ui, then ui_update messages),
// and the press of a plugin's button. live.svelte.ts loads it on every
// (re)connect, since ui_update only says what changed while connected.
import { toast } from 'svelte-sonner';
import { ask } from './confirm.svelte';
import { actionBody, itemsFor, parseSnapshot, type Slot, type UIItem } from './plugin-ui';

class PluginUI {
	items = $state<UIItem[]>([]);
	/** false until the first answer, so a page does not say "not available" while it loads. */
	loaded = $state(false);
	/** "<plugin>/<action>/<key>" of a press still waiting for its answer. */
	busy = $state<Record<string, boolean>>({});

	async load() {
		const r = await fetch('/api/ui').catch(() => null);
		if (!r?.ok) return void (this.loaded = true);   // signed out, or an older server: no plugin items
		this.apply(await r.json().catch(() => null));
	}

	apply(raw: unknown) {
		this.items = parseSnapshot(raw);
		this.loaded = true;
	}

	of(slot: Slot, key?: string): UIItem[] {
		return itemsFor(this.items, slot, key);
	}

	async press(item: UIItem, action: string, label: string, confirm?: string) {
		if (confirm && !(await ask({ title: confirm, action: label }))) return;
		const id = `${item.plugin_id}/${action}/${item.key}`;
		this.busy[id] = true;
		try {
			const r = await fetch(`/api/plugins/${encodeURIComponent(item.plugin_id)}/actions/${encodeURIComponent(action)}`, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify(actionBody(item))
			}).catch(() => null);
			const d = await r?.json().catch(() => null);
			if (!r) toast.error(`${label}: no answer from Spooler`);
			else if (!r.ok) toast.error(`${label}: ${d?.error ?? r.status}`);
			else if (d?.ok === false) toast.error(d.message || `${label} did not work`);
			else toast.success(d?.message || `${label}: done`);
		} finally {
			delete this.busy[id];
		}
	}
}

export const pluginUi = new PluginUI();
