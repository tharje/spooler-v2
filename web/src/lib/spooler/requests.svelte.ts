// The print requests this user may see, shared by the Requests page and the
// menu's count, as loadRequests() in the previous interface: whoever handles
// requests gets everyone's ("manage"), the others their own.
import { live } from './live.svelte';
import type { PrintRequest } from './types';

class Requests {
	list = $state<PrintRequest[]>([]);
	manage = $state(false);
	loaded = $state(false);

	/** The feature is on, and this user may ask for prints or handle requests. */
	get allowed() {
		return live.enabled('print_requests') && ['print.request', 'requests.manage'].some((p) => live.perms.includes(p));
	}

	async load() {
		if (!this.allowed) return;
		const r = await fetch('/api/requests').catch(() => null);
		if (!r?.ok) return; // not ready, or the feature was just turned off
		const d = await r.json();
		this.list = d.requests ?? [];
		this.manage = !!d.manage;
		this.loaded = true;
	}
}

export const requests = new Requests();
