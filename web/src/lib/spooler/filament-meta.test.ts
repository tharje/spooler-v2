import { describe, expect, it, vi } from 'vitest';
import { loadFilamentMeta } from './filament-meta';

const reply = (status: number, body: unknown = {}) =>
	vi.fn(async () => new Response(JSON.stringify(body), { status }));

describe('loadFilamentMeta', () => {
	it('does not ask the server while the Spoolman feature is off', async () => {
		const fetcher = reply(403, { error: 'feature_disabled' });
		expect(await loadFilamentMeta(false, fetcher)).toBeNull();
		expect(fetcher).not.toHaveBeenCalled();
	});

	it('returns the brands and materials when Spoolman is on', async () => {
		const body = { brands: ['Elegoo'], materials: [{ name: 'PLA', density: 1.24 }] };
		expect(await loadFilamentMeta(true, reply(200, body))).toEqual(body);
	});

	it('fills in empty lists when the answer leaves them out', async () => {
		expect(await loadFilamentMeta(true, reply(200, {}))).toEqual({ brands: [], materials: [] });
	});

	it('returns null when the server refuses or does not answer', async () => {
		expect(await loadFilamentMeta(true, reply(403))).toBeNull();
		expect(await loadFilamentMeta(true, vi.fn(async () => { throw new Error('offline'); }))).toBeNull();
	});
});
