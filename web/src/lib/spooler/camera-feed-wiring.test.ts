// The browser events reach the feed rules (#318, #320 review): a fake document and window
// stand in for the browser, so a missing or misnamed listener turns these red.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CameraFeed } from './camera-feed.svelte';

type Handler = (e?: unknown) => void;
let doc: { visibilityState: string; on: Record<string, Handler> };
let win: Record<string, Handler>;
let now = 0;

beforeEach(() => {
	doc = { visibilityState: 'visible', on: {} };
	win = {};
	vi.stubGlobal('document', { get visibilityState() { return doc.visibilityState; }, addEventListener: (ev: string, h: Handler) => (doc.on[ev] = h) });
	vi.stubGlobal('window', { addEventListener: (ev: string, h: Handler) => (win[ev] = h) });
	vi.spyOn(Date, 'now').mockImplementation(() => now * 1000);
	now = 0;
});
afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const CAM = '/api/camera/cc1';
const tab = (state: 'visible' | 'hidden') => {
	doc.visibilityState = state;
	doc.on.visibilitychange();
};

describe('the camera feed follows the browser (#318)', () => {
	it('shows nothing in a tab opened in the background, and the camera once the tab is shown', () => {
		doc.visibilityState = 'hidden';
		const feed = new CameraFeed();
		feed.start();
		expect(feed.srcFor(CAM)).toBeNull();
		now = 5;
		tab('visible');
		expect(feed.srcFor(CAM)).toBe(`${CAM}?reconnect=1`);
	});

	it('drops the stream while the tab is hidden and opens a new one when it comes back', () => {
		const feed = new CameraFeed();
		feed.start();
		expect(feed.srcFor(CAM)).toBe(CAM);
		tab('hidden');
		expect(feed.srcFor(CAM)).toBeNull();
		now = 30;
		tab('visible');
		expect(feed.srcFor(CAM)).toBe(`${CAM}?reconnect=1`);
	});

	it('opens the stream again when the window gets focus back after a while away', () => {
		const feed = new CameraFeed();
		feed.start();
		win.blur();
		now = 60;
		win.focus();
		expect(feed.srcFor(CAM)).toBe(`${CAM}?reconnect=1`);
	});

	it('opens it again for a page from the back/forward cache, but not on a first load', () => {
		const feed = new CameraFeed();
		feed.start();
		win.pageshow({ persisted: false });
		expect(feed.srcFor(CAM)).toBe(CAM);
		now = 60;
		win.pageshow({ persisted: true });
		expect(feed.srcFor(CAM)).toBe(`${CAM}?reconnect=1`);
	});

	it('listens once, however many cards start it', () => {
		const feed = new CameraFeed();
		feed.start();
		const first = doc.on.visibilitychange;
		feed.start();
		expect(doc.on.visibilitychange).toBe(first);
	});

	it('has no address for a printer without a camera', () => {
		const feed = new CameraFeed();
		feed.start();
		expect(feed.srcFor(null)).toBeNull();
	});
});
