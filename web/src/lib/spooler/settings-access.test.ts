import { describe, expect, it } from 'vitest';
import { canOpenSettings, settingsNeeds } from './settings-access';

describe('settingsNeeds', () => {
	it('names the permission the page\'s own API demands', () => {
		expect(settingsNeeds('/settings/users')).toBe('users.manage');
		expect(settingsNeeds('/settings/api')).toBe('apitokens.manage');
		expect(settingsNeeds('/settings/backup')).toBe('backup.manage');
		expect(settingsNeeds('/settings/integrations')).toBe('settings.manage');
		expect(settingsNeeds('/settings/forensics')).toBe('maintenance');
	});

	it('also matches below the page and with a trailing slash', () => {
		expect(settingsNeeds('/settings/users/')).toBe('users.manage');
		expect(settingsNeeds('/settings/users/emma')).toBe('users.manage');
	});

	it('needs nothing for the overview, the password page and pages for everyone', () => {
		expect(settingsNeeds('/settings')).toBeNull();
		expect(settingsNeeds('/settings/password')).toBeNull();
		expect(settingsNeeds('/settings/printers')).toBeNull();
		expect(settingsNeeds('/settings/usersx')).toBeNull();
	});
});

describe('canOpenSettings', () => {
	it('is true when the permission is held or the page needs none', () => {
		expect(canOpenSettings('/settings/users', ['users.manage'])).toBe(true);
		expect(canOpenSettings('/settings/password', [])).toBe(true);
	});

	it('is false without the permission', () => {
		expect(canOpenSettings('/settings/users', ['settings.manage'])).toBe(false);
		expect(canOpenSettings('/settings/backup', [])).toBe(false);
	});
});
