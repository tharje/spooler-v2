// The print history, for the Stats page: /api/history, newest first, kept
// current by the live messages (a new print, an edited reference, a new
// picture). Loaded when the page first needs it, not at start-up.
import { applyHistoryMessage, type HistoryEntry, type HistoryMessage } from './stats';

class History {
	list = $state<HistoryEntry[]>([]);
	loaded = $state(false);
	failed = $state(false);

	async load() {
		const r = await fetch('/api/history').catch(() => null);
		if (!r?.ok) {
			this.failed = !this.loaded;
			return;
		}
		this.list = ((await r.json()) as HistoryEntry[]).reverse();
		this.loaded = true;
		this.failed = false;
	}

	/** A live message about the history; ignored until the history is loaded. */
	apply(msg: HistoryMessage) {
		if (this.loaded) this.list = applyHistoryMessage(this.list, msg);
	}
}

export const history = new History();
