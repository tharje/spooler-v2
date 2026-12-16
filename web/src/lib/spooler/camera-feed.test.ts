import { describe, expect, it } from 'vitest';
import { AWAY_S, feedSrc, nextFeed, startFeed, type Feed } from './camera-feed';

const after = (f: Feed, ...events: [Parameters<typeof nextFeed>[1], number][]) =>
	events.reduce((s, [ev, t]) => nextFeed(s, ev, t), f);

describe('the camera feed comes back after the page was away (#318)', () => {
	it('is shown on a visible page and has no reconnect marker yet', () => {
		const f = startFeed(true);
		expect(f.show).toBe(true);
		expect(feedSrc('/api/camera/cc1', f)).toBe('/api/camera/cc1');
	});

	it('drops the stream while the tab is hidden, and opens a new one when it is back', () => {
		const hidden = after(startFeed(true), ['hidden', 0]);
		expect(hidden.show).toBe(false);
		const back = nextFeed(hidden, 'visible', 30);
		expect(back.show).toBe(true);
		expect(feedSrc('/api/camera/cc1', back)).toBe('/api/camera/cc1?reconnect=1');
	});

	it('reconnects when the window gets focus back after being away a while', () => {
		const f = after(startFeed(true), ['blur', 0], ['focus', AWAY_S + 1]);
		expect(f.show).toBe(true);
		expect(feedSrc('/api/camera/a%20b', f)).toBe('/api/camera/a%20b?reconnect=1');
	});

	it('leaves a running picture alone after a short look elsewhere', () => {
		const f = after(startFeed(true), ['blur', 0], ['focus', 2]);
		expect(feedSrc('/api/camera/cc1', f)).toBe('/api/camera/cc1');
	});

	it('reconnects once for a hidden tab that also lost focus', () => {
		const f = after(startFeed(true), ['blur', 0], ['hidden', 1], ['visible', 60], ['focus', 60]);
		expect(f.show).toBe(true);
		expect(feedSrc('/api/camera/cc1', f)).toBe('/api/camera/cc1?reconnect=1');
	});

	it('starts hidden in a tab opened in the background', () => {
		const f = startFeed(false);
		expect(f.show).toBe(false);
		expect(nextFeed(f, 'visible', 5).show).toBe(true);
	});

	it('opens a new stream when the page comes back from the back/forward cache', () => {
		const f = nextFeed(startFeed(true), 'pageshow', 10);
		expect(feedSrc('/api/camera/cc1', f)).toBe('/api/camera/cc1?reconnect=1');
	});
});

describe('one return reconnects once (#320 review)', () => {
	it('a focus right after a back/forward-cache restore does not open the stream again', () => {
		const f = after(startFeed(true), ['blur', 0], ['pageshow', 60], ['focus', 60.2]);
		expect(f.generation).toBe(1);
	});

	it('a restore right after a focus does not open the stream again', () => {
		const f = after(startFeed(true), ['blur', 0], ['focus', 60], ['pageshow', 60.1]);
		expect(f.generation).toBe(1);
	});
});
