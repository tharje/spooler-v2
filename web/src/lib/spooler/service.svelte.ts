// The service logbook for the Service page and the printer cards' "service
// due": /api/service, loaded at start-up (when the feature is on), again after
// each print and after every change made here.
import { toast } from 'svelte-sonner';
import type { ServiceBook } from './service';

class Service {
	book = $state<ServiceBook | null>(null);
	// Why it could not be loaded (only while nothing has been loaded yet).
	failed = $state<string | null>(null);
	// Printers with a reminder that is due, for the card notice and the menu.
	duePrinters = $derived(new Set((this.book?.tasks ?? []).filter((t) => t.due).map((t) => t.printer_id)));
	dueTotal = $derived((this.book?.tasks ?? []).filter((t) => t.due).length);

	async load() {
		const r = await fetch('/api/service').catch(() => null);
		if (!r?.ok) {
			if (!this.book) this.failed = r?.status === 403 ? "You don't have access to the service logbook." : 'Could not load the service logbook.';
			return;
		}
		this.book = await r.json();
		this.failed = null;
	}

	/** A change (POST or DELETE under /api/service); true when it worked. Reloads the book. */
	async call(method: 'POST' | 'DELETE', path: string, body?: object): Promise<boolean> {
		const r = await fetch(path, {
			method,
			headers: body ? { 'Content-Type': 'application/json' } : {},
			body: body ? JSON.stringify(body) : undefined
		}).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		if (!r?.ok) {
			toast.error(d?.error || 'Something went wrong');
			return false;
		}
		await this.load();
		return true;
	}
}

export const service = new Service();
