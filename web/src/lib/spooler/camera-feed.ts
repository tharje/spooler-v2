// The printer camera is an MJPEG stream in an <img>. A browser never restarts one that
// stopped: Firefox stalls it when the window has been in the background, and a stream the
// server ends stays on its last picture (#318). So the feed is dropped while the tab is
// hidden (which also frees one of the CC2 camera's four streams) and a new one is opened
// when the page is back: the tab shows again, the window gets focus after a while away,
// or the page returns from the back/forward cache.

/** How long the window may be out of focus before the feed is opened again on return (s). */
export const AWAY_S = 10;

/** Two return events this close together (focus and pageshow, in either order) are one return (s). */
export const SAME_RETURN_S = 1;

export type FeedEvent = 'hidden' | 'visible' | 'blur' | 'focus' | 'pageshow';

export interface Feed {
	/** Show the stream at all: false while the tab is hidden. */
	show: boolean;
	/** Bumped for every reconnect, so the <img> asks for a new stream. */
	generation: number;
	/** When the window lost focus (s), or null while it has it. */
	blurredAt: number | null;
	/** When the stream was last opened again (s), so one return opens it only once. */
	reconnectedAt: number | null;
}

export function startFeed(visible: boolean): Feed {
	return { show: visible, generation: 0, blurredAt: null, reconnectedAt: null };
}

/** Show the stream and open it again, unless it was just opened again for this same return. */
function reconnect(f: Feed, now: number): Feed {
	const again = f.reconnectedAt !== null && now - f.reconnectedAt < SAME_RETURN_S;
	if (again) return { ...f, show: true, blurredAt: null };
	return { show: true, generation: f.generation + 1, blurredAt: null, reconnectedAt: now };
}

export function nextFeed(f: Feed, ev: FeedEvent, now: number): Feed {
	switch (ev) {
		case 'hidden':
			return { ...f, show: false };
		case 'visible':
			// Coming back from hidden always reconnects; the focus that follows then finds nothing to do.
			return f.show ? f : reconnect(f, now);
		case 'blur':
			return f.blurredAt === null ? { ...f, blurredAt: now } : f;
		case 'focus': {
			const away = f.blurredAt !== null && now - f.blurredAt >= AWAY_S;
			return away && f.show ? reconnect(f, now) : { ...f, blurredAt: null };
		}
		case 'pageshow':
			return reconnect(f, now);
	}
}

/** The stream's address: a new one after each reconnect, so the browser opens it afresh. */
export function feedSrc(src: string, f: Feed): string {
	return f.generation ? `${src}${src.includes('?') ? '&' : '?'}reconnect=${f.generation}` : src;
}
