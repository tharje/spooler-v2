// Live state from Spooler: the same WebSocket and API the current frontend
// (public/app-core.js) uses. One shared instance; components read it.

import { toast } from 'svelte-sonner';
import { ask } from './confirm.svelte';
import type { Feature, Printer, QueueJob, Spool, SpoolerButton } from './types';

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
	features = $state<Record<string, Feature>>({});
	buttons = $state<SpoolerButton[]>([]);
	buttonStates = $state<Record<string, string>>({});
	autoOffStates = $state<Record<string, string>>({});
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
		this.loadFeatures();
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
		if (this.enabled('webhook_buttons')) this.send({ action: 'list_buttons' });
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
			case 'buttons': {
				this.buttons = (msg.buttons as SpoolerButton[]) ?? [];
				this.buttonStates = {};
				this.autoOffStates = {};
				for (const b of this.buttons) {
					if (b.state) this.buttonStates[b.id] = b.state;
					if (b.auto_off_state) this.autoOffStates[b.id] = b.auto_off_state;
				}
				break;
			}
			case 'buttons_changed':
				// No payload on purpose (permission-aware): ask for this user's view.
				if (this.enabled('webhook_buttons')) this.send({ action: 'list_buttons' });
				break;
			case 'buttons_saved': {
				const b = msg.button as SpoolerButton | undefined;
				if (!b) break;
				this.buttons = this.buttons.filter((x) => x.id !== b.id).concat([b]);
				delete this.buttonStates[b.id];
				delete this.autoOffStates[b.id];
				if (b.state) this.buttonStates[b.id] = b.state;
				if (b.auto_off_state) this.autoOffStates[b.id] = b.auto_off_state;
				break;
			}
			case 'button_result':
				if (msg.state) this.buttonStates[msg.button_id as string] = msg.state as string;
				if (msg.ok) toast(`${msg.label}: sent (HTTP ${msg.status})`);
				else toast.error(`${msg.label}: ${msg.error || 'failed'}`);
				break;
			case 'button_state': {
				// Another browser pressed it, or the auto-off announces a pending switch-off.
				const id = msg.button_id as string;
				if (id && msg.state) this.buttonStates[id] = msg.state as string;
				if (id && 'auto_off_state' in msg) {
					if (msg.auto_off_state) this.autoOffStates[id] = msg.auto_off_state as string;
					else delete this.autoOffStates[id];
				}
				break;
			}
			case 'features_changed':
				this.applyFeatures(msg.features as Feature[]);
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

	// A press on a pulsating power button cancels the pending switch-off. It does
	// not toggle the plug, which would cut the power before the nozzle has cooled.
	async runButton(id: string, printerId: string | null = null) {
		const b = this.buttons.find((x) => x.id === id);
		if (!b) return;
		if (this.autoOffStates[id]) {
			if (await ask({ title: `Cancel the automatic switch-off for "${b.label}"?`, action: 'Cancel switch-off' }))
				this.send({ action: 'cancel_auto_off', button_id: id });
			return;
		}
		if (b.confirm && !(await ask({ title: `Run "${b.label}"?`, action: 'Run' }))) return;
		this.send({ action: 'run_button', button_id: id, printer_id: printerId });
	}

	// Unknown or not yet loaded features count as on, like the current frontend,
	// so nothing flashes hidden-then-shown on first paint.
	enabled(key: string): boolean {
		return this.features[key]?.enabled ?? true;
	}

	applyFeatures(list: Feature[] = []) {
		this.features = Object.fromEntries(list.map((f) => [f.key, f]));
	}

	async loadFeatures() {
		const r = await fetch('/api/features').catch(() => null);
		if (r?.ok) this.applyFeatures(await r.json());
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
