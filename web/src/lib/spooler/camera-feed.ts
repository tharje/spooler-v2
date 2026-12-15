// The printer camera is an MJPEG stream in an <img>. A browser never restarts one that
// stopped: Firefox stalls it when the window has been in the background, and a stream the
// server ends stays on its last picture (#318). So the feed is dropped while the tab is
// hidden (which also frees one of the CC2 camera's four streams) and a new one is opened
// when the page is back: the tab shows again, the window gets focus after a while away,
// or the page returns from the back/forward cache.

/** How long the window may be out of focus before the feed is opened again on return (s). */
export const AWAY_S = 10;

export type FeedEvent = 'hidden' | 'visible' | 'blur' | 'focus' | 'pageshow';

export interface Feed {
	/** Show the stream at all: false while the tab is hidden. */
	show: boolean;
	/** Bumped for every reconnect, so the <img> asks for a new stream. */
	generation: number;
	/** When the window lost focus (s), or null while it has it. */
	blurredAt: number | null;
}

export function startFeed(visible: boolean): Feed {
	return { show: visible, generation: 0, blurredAt: null };
}

export function nextFeed(f: Feed, ev: FeedEvent, now: number): Feed {
	switch (ev) {
		case 'hidden':
			return { ...f, show: false };
		case 'visible':
			// Coming back from hidden always reconnects; the focus that follows then finds nothing to do.
			return f.show ? f : { show: true, generation: f.generation + 1, blurredAt: null };
		case 'blur':
			return f.blurredAt === null ? { ...f, blurredAt: now } : f;
		case 'focus': {
			const away = f.blurredAt !== null && now - f.blurredAt >= AWAY_S;
			return { ...f, blurredAt: null, generation: away && f.show ? f.generation + 1 : f.generation };
		}
		case 'pageshow':
			return { ...f, show: true, generation: f.generation + 1 };
	}
}

/** The stream's address: a new one after each reconnect, so the browser opens it afresh. */
export function feedSrc(src: string, f: Feed): string {
	return f.generation ? `${src}${src.includes('?') ? '&' : '?'}r=${f.generation}` : src;
}
