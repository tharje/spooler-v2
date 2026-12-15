// The page-wide camera feed state (#318): the browser events that drop and reopen
// every card's camera stream. The rules are in camera-feed.ts.
import { nextFeed, startFeed, type Feed, type FeedEvent } from './camera-feed';

class CameraFeed {
	feed = $state<Feed>(startFeed(true));
	#started = false;

	start() {
		if (this.#started || typeof document === 'undefined') return;
		this.#started = true;
		this.feed = startFeed(document.visibilityState === 'visible');
		const on = (ev: FeedEvent) => (this.feed = nextFeed(this.feed, ev, Date.now() / 1000));
		document.addEventListener('visibilitychange', () => on(document.visibilityState === 'visible' ? 'visible' : 'hidden'));
		window.addEventListener('blur', () => on('blur'));
		window.addEventListener('focus', () => on('focus'));
		// Only a page restored from the back/forward cache: the first load fires pageshow too.
		window.addEventListener('pageshow', (e) => e.persisted && on('pageshow'));
	}
}

export const cameraFeed = new CameraFeed();
