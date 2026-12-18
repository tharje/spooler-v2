import { describe, expect, it } from 'vitest';
import { consentedPluginCount, normalizePluginNotifications, notificationSettingsBody, userNotificationEvents } from './plugin-notify';

describe('plugin notification settings metadata', () => {
	const raw = [{
		id: 'example', name: 'Example', version: '1.0.0', state: 'started', consent: 1, burst: 3, per_hour: 10, ceiling: 6, over_ceiling: 1,
		templates: [
			{ id: 'low', event: 'plugin.example.low', label: 'Low', description: 'Almost empty', priority: 'high', enabled: 1 },
			{ id: 'off', event: 'plugin.example.off', label: 'Off', enabled: 0 },
			{ bogus: true }
		]
	}, 'not a plugin'];

	it('normalises booleans and drops malformed entries', () => {
		expect(normalizePluginNotifications(raw)).toEqual([{
			id: 'example', name: 'Example', version: '1.0.0', state: 'started', consent: true, burst: 3, per_hour: 10, ceiling: 6, over_ceiling: true,
			templates: [
				{ id: 'low', event: 'plugin.example.low', label: 'Low', description: 'Almost empty', priority: 'high', enabled: true },
				{ id: 'off', event: 'plugin.example.off', label: 'Off', description: '', priority: 'default', enabled: false }
			]
		}]);
		expect(normalizePluginNotifications(undefined)).toEqual([]);
	});

	it('builds shared and per-user event maps and counts consented plugins', () => {
		const plugins = normalizePluginNotifications(raw);
		expect(consentedPluginCount(plugins)).toBe(1);
		expect(notificationSettingsBody({ finished: { enabled: true, image: false } }, plugins)).toEqual({
			finished: { enabled: true, image: false },
			'plugin.example.low': { enabled: true },
			'plugin.example.off': { enabled: false }
		});
		expect(userNotificationEvents({ finished: true }, plugins)).toEqual({
			finished: true,
			'plugin.example.low': true,
			'plugin.example.off': false
		});
	});
});
