// The plugin items as the page holds them (#182, #323 review): loaded on every
// (re)connect, rebuilt by ui_update, and emptied when the server has none to give.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pluginUi } from './plugin-ui.svelte';

vi.mock('svelte-sonner', () => ({ toast: Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn() }) }));
vi.mock('./confirm.svelte', () => ({ ask: vi.fn(async () => true) }));

const item = (key: string) => ({ slot: 'printer.card.status', plugin_id: 'dryer', key, permission: 'view', components: [{ component: 'badge', data: { text: 'Hot' } }] });
const answer = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status }));

afterEach(() => vi.unstubAllGlobals());

describe('the plugin items on the page', () => {
	it('loads the items the server gives', async () => {
		vi.stubGlobal('fetch', answer(200, { contract: 1, slots: [item('p1')] }));
		await pluginUi.load();
		expect(pluginUi.of('printer.card.status', 'p1')).toHaveLength(1);
		expect(pluginUi.loaded).toBe(true);
	});

	it('drops the old items after a reconnect to a server without /api/ui (contract 0)', async () => {
		pluginUi.apply({ contract: 1, slots: [item('p1')] });
		vi.stubGlobal('fetch', answer(404, { error: 'not found' }));
		await pluginUi.load();
		expect(pluginUi.items).toEqual([]);
	});

	it('drops them too when Spooler does not answer, or answers without slots', async () => {
		pluginUi.apply({ contract: 1, slots: [item('p1')] });
		vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new Error('offline'))));
		await pluginUi.load();
		expect(pluginUi.items).toEqual([]);
		pluginUi.apply({ contract: 1, slots: [item('p1')] });
		vi.stubGlobal('fetch', answer(200, {}));
		await pluginUi.load();
		expect(pluginUi.items).toEqual([]);
	});

	it('rebuilds the list from a ui_update, so an item that went away is gone', () => {
		pluginUi.apply({ contract: 1, slots: [item('p1'), item('p2')] });
		pluginUi.apply({ type: 'ui_update', contract: 1, slots: [item('p2')] });
		expect(pluginUi.items.map((i) => i.key)).toEqual(['p2']);
	});
});
