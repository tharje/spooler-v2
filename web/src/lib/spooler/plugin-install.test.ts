import { describe, expect, it } from 'vitest';
import { installAction, installHeading, parseInstallPreview, permissionText, uiEntryText, type InstallPreview } from './plugin-install';

const preview = (over: Partial<InstallPreview> = {}): InstallPreview => ({
	token: 'tok',
	manifest: { id: 'energy', name: 'Energy', version: '1.1.0', api_version: 1, requires: ['printer.layer'], entry: 'plugin.py', has_settings: true, checks: [] },
	asks: {
		capabilities: ['printer.layer'],
		plugin_requires: [],
		activation: { supported: ['p2'], unsupported: [{ printer_id: 'p1', missing: ['printer.layer'] }], none: false },
		ui: [{ slot: 'nav.page', label: 'Energy', permission: 'view' }, { slot: 'printer.card.actions', label: 'Power off', action: 'power_off', permission: 'printer.control' }],
		permissions: ['view', 'printer.control']
	},
	upgrade_from: null,
	downgrade: false,
	reinstall: false,
	expires_in_s: 600,
	...over
});

describe('the install preview', () => {
	it('reads the server response and drops malformed UI entries', () => {
		const p = parseInstallPreview({
			token: 'abc',
			manifest: { id: 'x', name: 'X', version: '1.0.0', api_version: 1, requires: [], entry: 'plugin.py', has_settings: false, checks: [] },
			asks: { capabilities: ['printer.layer'], plugin_requires: ['other'], activation: { supported: ['p1'], unsupported: [], none: false }, ui: [{ slot: 'nav.page', label: 'X', permission: 'view' }, { slot: 'nav.page' }], permissions: ['view'] },
			upgrade_from: null, downgrade: false, reinstall: false, expires_in_s: 600
		});
		expect(p?.token).toBe('abc');
		expect(p?.asks.ui).toEqual([{ slot: 'nav.page', label: 'X', permission: 'view' }]);
		expect(parseInstallPreview({ token: 'abc' })).toBeNull();
	});

	it('names the action and the older version it replaces', () => {
		expect(installHeading(preview())).toBe('Install Energy 1.1.0');
		expect(installAction(preview())).toBe('Install');
		expect(installHeading(preview({ upgrade_from: '1.0.0' }))).toBe('Upgrade Energy 1.0.0 → 1.1.0');
		expect(installAction(preview({ upgrade_from: '1.0.0' }))).toBe('Upgrade');
		expect(installHeading(preview({ upgrade_from: '1.1.0', reinstall: true }))).toBe('Reinstall Energy 1.1.0');
		expect(installAction(preview({ upgrade_from: '1.1.0', reinstall: true }))).toBe('Reinstall');
		expect(installHeading(preview({ upgrade_from: '2.0.0', downgrade: true }))).toBe('Downgrade Energy 2.0.0 → 1.1.0');
	});

	it('tells where it adds UI and what permissions it asks for in words', () => {
		expect(uiEntryText({ slot: 'nav.page', label: 'Energy', permission: 'view' })).toBe('Adds a page to the menu: “Energy”');
		expect(uiEntryText({ slot: 'printer.card.actions', label: 'Power off', action: 'off', permission: 'printer.control' })).toBe('Adds buttons to the printer card: “Power off”');
		expect(permissionText('printer.control')).toBe('control printers (printer.control)');
		expect(permissionText('custom.perm')).toBe('custom.perm');
	});
});
