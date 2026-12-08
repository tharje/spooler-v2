import { describe, expect, it } from 'vitest';
import { safeNext } from './account';

describe('where sign-in sends you after', () => {
	it('back to the page you were going to, in the new frontend', () => {
		expect(safeNext('/new/queue')).toBe('/new/queue');
		expect(safeNext('/new/settings/users?x=1')).toBe('/new/settings/users?x=1');
	});

	it('to the start page when there is nowhere to go back to', () => {
		expect(safeNext(null)).toBe('/new/');
		expect(safeNext('')).toBe('/new/');
	});

	it('never to another site, or out of the new frontend', () => {
		for (const bad of ['https://evil.example/new/', '//evil.example/new/', '/\\evil.example', 'javascript:alert(1)', '/login', '/new/../api/me', '/new/login'])
			expect(safeNext(bad)).toBe('/new/');
	});
});
