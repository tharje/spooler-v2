// The plugin items this user may see (GET /api/ui, then ui_update messages),
// and the press of a plugin's button. live.svelte.ts loads it on every
// (re)connect, since ui_update only says what changed while connected.
import { toast } from 'svelte-sonner';
import { ask } from './confirm.svelte';
import { actionBody, itemsFor, parseSnapshot, type Slot, type UIItem } from './plugin-ui';

/** A call to a plugin route, read the same way everywhere: ok, the answer, and a
 *  message to show ("No answer from Spooler", the server's error, or the plugin's). */
export async function pluginCall(url: string, method: 'POST' | 'PATCH', body: unknown): Promise<{ ok: boolean; data: Record<string, unknown> | null; message: string }> {
	const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(() => null);
	if (!r) return { ok: false, data: null, message: 'No answer from Spooler' };
	const data = (await r.json().catch(() => null)) as Record<string, unknown> | null;
	if (!r.ok) return { ok: false, data, message: String(data?.error ?? `Spooler answered ${r.status}`) };
	return { ok: data?.ok !== false, data, message: typeof data?.message === 'string' ? data.message : '' };
}

class PluginUI {
	items = $state<UIItem[]>([]);
	/** false until the first answer, so a page does not say "not available" while it loads. */
	loaded = $state(false);
	/** "<plugin>/<action>/<key>" of a press still waiting for its answer. */
	busy = $state<Record<string, boolean>>({});

	async load() {
		// Signed out, an older server (contract 0) or no answer: no plugin items, so
		// none from before the reconnect stay on the page.
		const r = await fetch('/api/ui').catch(() => null);
		this.apply(r?.ok ? await r.json().catch(() => null) : null);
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
			const res = await pluginCall(`/api/plugins/${encodeURIComponent(item.plugin_id)}/actions/${encodeURIComponent(action)}`, 'POST', actionBody(item));
			if (res.ok) toast.success(res.message || `${label}: done`);
			else toast.error(`${label}: ${res.message || 'did not work'}`);
		} finally {
			delete this.busy[id];
		}
	}
}

export const pluginUi = new PluginUI();
