import { describe, expect, it } from 'vitest';
import { actionBody, actionValues, fieldVisible, isExternal, itemsFor, parseSnapshot, settingsPatch } from './plugin-ui';
import type { SettingsField } from './plugin-ui';

const status = { slot: 'printer.card.status', plugin_id: 'dryer', key: 'p1', permission: 'view', components: [{ component: 'text', data: { text: 'Drying', tone: 'info' } }] };
const nav = { slot: 'nav.page', plugin_id: 'energy', key: 'main', permission: 'view', label: 'Energy', icon: 'zap', components: [] };

describe('the /api/ui snapshot (contract 1)', () => {
	it('keeps the items of the six slots', () => {
		expect(parseSnapshot({ contract: 1, slots: [status, nav] })).toHaveLength(2);
	});

	it('shows nothing from a contract this frontend does not know', () => {
		expect(parseSnapshot({ contract: 2, slots: [status] })).toEqual([]);
		expect(parseSnapshot(null)).toEqual([]);
		expect(parseSnapshot({ contract: 1, slots: 'x' })).toEqual([]);
	});

	it('skips an unknown slot, and an unknown component inside a known slot', () => {
		const items = parseSnapshot({
			contract: 1,
			slots: [
				{ ...status, slot: 'printer.card.footer' },
				{ ...status, key: 'p2', components: [{ component: 'chart', data: {} }, { component: 'badge', data: { text: 'Hot' } }] }
			]
		});
		expect(items).toHaveLength(1);
		expect(items[0].components.map((c) => c.component)).toEqual(['badge']);
	});

	it('drops an unknown icon or tone instead of the component', () => {
		const [item] = parseSnapshot({ contract: 1, slots: [{ ...status, components: [{ component: 'text', data: { text: 'Hi', icon: 'rocket', tone: 'purple' } }] }] });
		expect(item.components[0].data).toEqual({ text: 'Hi' });
	});

	it('finds the items of a slot, and of one printer or print', () => {
		const items = parseSnapshot({ contract: 1, slots: [status, { ...status, key: 'p2' }, nav] });
		expect(itemsFor(items, 'printer.card.status', 'p1').map((i) => i.key)).toEqual(['p1']);
		expect(itemsFor(items, 'nav.page').map((i) => i.plugin_id)).toEqual(['energy']);
	});
});

describe('links from a plugin', () => {
	it('opens an http(s) link outside Spooler, and a path inside it', () => {
		expect(isExternal('https://example.com/x')).toBe(true);
		expect(isExternal('/stats')).toBe(false);
	});
});

describe('a button press', () => {
	it('carries the context of the slot it sits in', () => {
		expect(actionBody({ slot: 'printer.card.actions', key: 'p1' })).toEqual({ printer_id: 'p1' });
		expect(actionBody({ slot: 'print.page.section', key: 'a1b2' })).toEqual({ print_id: 'a1b2' });
		expect(actionBody({ slot: 'nav.page', key: 'main' })).toEqual({});
		expect(actionBody({ slot: 'settings.plugin', key: 'main' })).toEqual({});
	});
});

const f = (over: Partial<SettingsField>): SettingsField => ({ key: 'x', label: 'X', type: 'string', help: '', placeholder: '', required: false, group: null, visible_if: [], ...over });

describe('the settings form (§7)', () => {
	it('shows a field when every visible_if condition holds', () => {
		const timeout = f({ key: 'timeout', visible_if: [{ field: 'mode', equals: 'advanced' }] });
		expect(fieldVisible(timeout, { mode: 'advanced' })).toBe(true);
		expect(fieldVisible(timeout, { mode: 'simple' })).toBe(false);
		const both = f({ visible_if: [{ field: 'mode', in: ['a', 'b'] }, { field: 'on', equals: true }] });
		expect(fieldVisible(both, { mode: 'b', on: true })).toBe(true);
		expect(fieldVisible(both, { mode: 'b', on: false })).toBe(false);
		expect(fieldVisible(f({}), {})).toBe(true);
	});

	it('sends only what changed, leaves a blank password alone, and clears what was asked', () => {
		const fields = [f({ key: 'url', type: 'url', value: 'http://a' }), f({ key: 'mode', type: 'choice', value: 'simple' }), f({ key: 'token', type: 'password', set: true })];
		expect(settingsPatch(fields, { url: 'http://b', mode: 'simple', token: '' }, [])).toEqual({ values: { url: 'http://b' }, clear: [] });
		expect(settingsPatch(fields, { url: 'http://a', mode: 'simple', token: 'secret-1' }, ['mode'])).toEqual({ values: { token: 'secret-1' }, clear: ['mode'] });
	});

	it('turns a typed number back into a number', () => {
		const fields = [f({ key: 'timeout', type: 'int', value: 10 }), f({ key: 'ratio', type: 'float', value: 0.5 })];
		expect(settingsPatch(fields, { timeout: '20', ratio: '0.5' }, [])).toEqual({ values: { timeout: 20 }, clear: [] });
	});
});

describe('a settings action (Test connection)', () => {
	it('sends the form as typed for the fields it names, a blank password meaning the saved one', () => {
		const fields = [f({ key: 'url', type: 'url', value: 'http://a' }), f({ key: 'timeout', type: 'int', value: 10 }), f({ key: 'token', type: 'password', set: true })];
		const action = { key: 'test', label: 'Test', fields: ['url', 'token'] };
		expect(actionValues(fields, { url: 'http://b', timeout: '30', token: '' }, action)).toEqual({ url: 'http://b', token: '' });
	});
});
