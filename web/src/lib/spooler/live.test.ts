import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { live, wsUrl } from './live.svelte';

// Spoolman is optional. With it off the server answers its routes with 403, so
// the page must not ask, and must not ask before it knows whether it's on.
describe('Spoolman calls follow the feature switch', () => {
	const fetch = vi.fn(async () => new Response('[]', { status: 200 }));
	beforeEach(() => {
		fetch.mockClear();
		vi.stubGlobal('fetch', fetch);
	});
	afterEach(() => vi.unstubAllGlobals());
	const asked = () => fetch.mock.calls.map((c) => String((c as unknown[])[0]));

	it('does not ask Spoolman while the features are not known yet', async () => {
		live.applyFeatures([]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual([]);
	});

	it('does not ask Spoolman when it is turned off', async () => {
		live.applyFeatures([{ key: 'spoolman', enabled: false } as never]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual([]);
	});

	it('asks when it is on', async () => {
		live.applyFeatures([{ key: 'spoolman', enabled: true } as never]);
		await live.loadSpools();
		await live.loadLedger();
		expect(asked()).toEqual(['/api/spoolman/api/v1/spool', '/api/spoolman-ledger']);
	});
});

describe('the live WebSocket URL', () => {
	afterEach(() => {
		vi.unstubAllEnvs();
		vi.unstubAllGlobals();
	});

	it('uses the dev server default or VITE_SPOOLER_WS in development', () => {
		vi.stubEnv('DEV', true);
		vi.stubEnv('VITE_SPOOLER_WS', undefined);
		expect(wsUrl()).toBe('ws://localhost:8080/ws');
		vi.stubEnv('VITE_SPOOLER_WS', 'ws://spooler.test/ws');
		expect(wsUrl()).toBe('ws://spooler.test/ws');
	});

	it('uses same-origin /ws on HTTP and HTTPS in production, never the old 8766 port', () => {
		vi.stubEnv('DEV', false);
		vi.stubGlobal('location', { protocol: 'http:', host: 'spooler.test:8080' });
		expect(wsUrl()).toBe('ws://spooler.test:8080/ws');
		vi.stubGlobal('location', { protocol: 'https:', host: 'spooler.test:8443' });
		expect(wsUrl()).toBe('wss://spooler.test:8443/ws');
	});
});
