// Live state from Spooler: the same WebSocket and API the current frontend
// (public/app-core.js) uses. One shared instance; components read it.

import { toast } from 'svelte-sonner';
import type { Printer, QueueJob, Spool } from './types';

const RECONNECT_DELAYS = [1000, 2000, 5000, 10000, 30000];

// In development the page runs on Vite's port and the API is proxied (see
// vite.config.ts). The WebSocket goes straight to Spooler: the session cookie
// is set for the host, not the port, so logging in on Spooler first is enough.
function wsUrl(): string {
	if (import.meta.env.DEV) return import.meta.env.VITE_SPOOLER_WS ?? 'ws://localhost:8080/';
	return (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host;
}

class Live {
	printers = $state<Record<string, Printer>>({});
	spools = $state<Spool[]>([]);
	queue = $state<QueueJob[]>([]);
	user = $state<string | null>(null);
	connected = $state(false);
	// A light press shows the new state at once. The printer confirms a moment later.
	lightPending = $state<Record<string, { on: boolean; until: number }>>({});
	needsLogin = $state(false);

	#ws: WebSocket | null = null;
	#attempt = 0;
	#timer: ReturnType<typeof setTimeout> | undefined;

	start() {
		this.connect();
		this.loadUser();
		document.addEventListener('visibilitychange', () => {
			if (document.visibilityState !== 'visible') return;
			if (!this.#ws || this.#ws.readyState >= WebSocket.CLOSING) {
				this.#attempt = 0;
				this.connect();
			} else this.refresh();
		});
	}

	connect() {
		clearTimeout(this.#timer);
		const ws = new WebSocket(wsUrl());
		this.#ws = ws;
		ws.onopen = () => {
			this.connected = true;
			this.#attempt = 0;
			this.refresh();
		};
		ws.onmessage = (ev) => {
			try {
				this.handle(JSON.parse(ev.data));
			} catch (e) {
				console.error('[WS] Bad message', e);
			}
		};
		ws.onclose = (ev) => {
			this.connected = false;
			if (ev.code === 1008) {
				this.needsLogin = true;
				return;
			}
			const delay = RECONNECT_DELAYS[Math.min(this.#attempt++, RECONNECT_DELAYS.length - 1)];
			this.#timer = setTimeout(() => this.connect(), delay);
		};
		ws.onerror = () => ws.close();
	}

	send(obj: object) {
		if (this.#ws?.readyState === WebSocket.OPEN) this.#ws.send(JSON.stringify(obj));
	}

	// Whatever happened while disconnected must not linger: fetch it all again.
	refresh() {
		this.send({ action: 'list_printers' });
		this.loadSpools();
		this.loadQueue();
	}

	handle(msg: { type: string; [k: string]: unknown }) {
		switch (msg.type) {
			case 'printer_update': {
				const p = msg.printer as Printer;
				this.printers[p.id] = p;
				break;
			}
			case 'printer_removed':
				delete this.printers[msg.printer_id as string];
				break;
			case 'info':
				toast(msg.message as string);
				break;
			case 'error':
				toast.error(msg.message as string);
				break;
			case 'tray_map':
			case 'ledger_update':
				this.loadSpools();
				break;
		}
	}

	// Printer actions: the same messages as the current frontend (ws_handler.py
	// checks the permissions, and answers with an "info" or "error").
	action(printerId: string, action: 'pause' | 'resume' | 'stop' | 'light_on' | 'light_off') {
		if (action === 'light_on' || action === 'light_off') {
			this.lightPending[printerId] = { on: action === 'light_on', until: Date.now() + 3000 };
		}
		this.send({ action, printer_id: printerId });
	}

	setSpeed(printerId: string, speed: number) {
		this.send({ action: 'set_speed', printer_id: printerId, speed });
	}

	lightOn(p: Printer): boolean {
		const pending = this.lightPending[p.id];
		if (pending && Date.now() < pending.until) return pending.on;
		return !!p.status?.LightStatus?.SecondLight;
	}

	async loadSpools() {
		const r = await fetch('/api/spoolman/api/v1/spool').catch(() => null);
		if (r?.ok) this.spools = await r.json();
	}

	async loadQueue() {
		const r = await fetch('/api/queue').catch(() => null);
		if (r?.ok) this.queue = (await r.json()).jobs ?? [];
	}

	async loadUser() {
		const r = await fetch('/api/me').catch(() => null);
		if (r?.ok) this.user = (await r.json()).user ?? null;
		else if (r?.status === 401) this.needsLogin = true;
	}
}

export const live = new Live();
