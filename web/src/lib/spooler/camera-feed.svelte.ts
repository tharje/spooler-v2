// The page-wide camera feed state (#318): the browser events that drop and reopen
// every card's camera stream. The rules are in camera-feed.ts.
import { feedSrc, nextFeed, startFeed, type Feed, type FeedEvent } from './camera-feed';

class CameraFeed {
	feed = $state<Feed>(startFeed(true));
	#started = false;

	/** The address to show a camera at right now, or null while the tab is hidden. */
	srcFor(src: string | null): string | null {
		return src && this.feed.show ? feedSrc(src, this.feed) : null;
	}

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

export { CameraFeed };
export const cameraFeed = new CameraFeed();
