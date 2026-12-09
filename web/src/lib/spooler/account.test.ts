import { describe, expect, it } from 'vitest';
import { safeNext } from './account';

describe('where sign-in sends you after', () => {
	it('back to the page you were going to', () => {
		expect(safeNext('/queue')).toBe('/queue');
		expect(safeNext('/settings/users?x=1')).toBe('/settings/users?x=1');
		expect(safeNext('/old/')).toBe('/old/');
	});

	it('to the start page when there is nowhere to go back to', () => {
		expect(safeNext(null)).toBe('/');
		expect(safeNext('')).toBe('/');
	});

	it('never to another site, the API, or the sign-in page again', () => {
		for (const bad of ['https://evil.example/', '//evil.example/', '/\\evil.example', 'javascript:alert(1)',
			'/login', '/login/', '/api/me', '/queue/../api/me'])
			expect(safeNext(bad)).toBe('/');
	});
});
