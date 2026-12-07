// Turns Spooler's payloads into what the printer card shows. Pure functions,
// so they can be unit-tested without a browser.

import type { Printer, Spool } from './types';

export const STATE: Record<string, { label: string; tone: string; live: boolean }> = {
	printing: { label: 'Printing', tone: 'bg-sky-500/15 text-sky-300', live: true },
	preparing: { label: 'Preparing', tone: 'bg-sky-500/15 text-sky-300', live: true },
	pausing: { label: 'Pausing', tone: 'bg-amber-500/15 text-amber-300', live: true },
	paused: { label: 'Paused', tone: 'bg-amber-500/15 text-amber-300', live: false },
	stopping: { label: 'Stopping', tone: 'bg-amber-500/15 text-amber-300', live: true },
	complete: { label: 'Complete', tone: 'bg-emerald-500/15 text-emerald-300', live: false },
	cancelled: { label: 'Cancelled', tone: 'bg-zinc-500/20 text-zinc-300', live: false },
	error: { label: 'Error', tone: 'bg-red-500/15 text-red-300', live: false },
	idle: { label: 'Idle', tone: 'bg-zinc-500/20 text-zinc-300', live: false },
	offline: { label: 'Offline', tone: 'bg-zinc-500/20 text-zinc-400', live: false },
	unknown: { label: 'Unknown', tone: 'bg-zinc-500/20 text-zinc-400', live: false }
};

export const stateOf = (p: Printer) => STATE[p.state] ?? STATE.unknown;

export const isPrinting = (p: Printer) => ['printing', 'preparing'].includes(p.state);
export const isPaused = (p: Printer) => ['paused', 'pausing'].includes(p.state);

/** The print speed in percent, where each printer type reports it. */
export const speed = (p: Printer) =>
	Math.round((p.printer_type === 'cc2' ? p.status?.SpeedFactor : p.status?.PrintInfo?.PrintSpeedPct) ?? 100);

/** The speed modes on every printer card. A CC2 only knows these four (method 1031).
 *  A CC1 takes any percentage, but gets the same four buttons. A speed set
 *  elsewhere (for example 75 % on the printer) shows as a number, with no button lit. */
export const SPEED_MODES: [number, string][] = [[50, 'Silent'], [100, 'Normal'], [130, 'Sport'], [160, 'Ludicrous']];

export const isActive = (p: Printer) => ['printing', 'preparing', 'pausing', 'paused', 'stopping'].includes(p.state);

/** 4980 -> "1h 23m", 300 -> "5m", 59 -> "<1m", 0 -> "0m". Under a minute is
 *  not "0m", which would read as done while a print still has seconds left. */
export function duration(seconds: number | null | undefined): string {
	const s = Math.max(0, Math.round(seconds ?? 0));
	if (s > 0 && s < 60) return '<1m';
	const h = Math.floor(s / 3600);
	const m = Math.floor((s % 3600) / 60);
	return h ? `${h}h ${m}m` : `${m}m`;
}

/** The clock time when the print should be done, from the printer's own estimate. */
export function doneAt(p: Printer, now = Date.now() / 1000): string | null {
	if (!isActive(p) || !p.time_remaining) return null;
	// server_time is when Spooler built the payload; count from there.
	const at = new Date(((p.server_time || now) + p.time_remaining) * 1000);
	return at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function model(p: Printer): string {
	const name = p.attrs?.MachineName || p.attrs?.Name || p.printer_type.toUpperCase();
	return p.firmware_version ? `${name} · fw ${p.firmware_version}` : name;
}

export function cameraSrc(p: Printer): string | null {
	if (!p.connected || !p.camera_url || p.camera_connected === false) return null;
	return `/api/camera/${encodeURIComponent(p.id)}`;
}

export function filament(p: Printer): string | null {
	if (!p.filament_g && !p.filament_planned_g) return null;
	const used = (p.filament_g ?? 0).toFixed(1);
	return p.filament_planned_g ? `${used} / ${p.filament_planned_g.toFixed(1)} g` : `${used} g`;
}

export type SlotView = {
	n: number;
	material: string;
	grams: number | null;
	pct: number;
	color: string;
	name: string;
	active: boolean;
	empty: boolean;
};

const hex = (c: string | null | undefined) => (c ? (c.startsWith('#') ? c : `#${c}`) : '#52525b');

/** Canvas slots (CC2, or a CC1 with a Canvas), joined with their Spoolman spools.
 *  Shown when the Canvas reports its trays, or when trays are linked (the links
 *  survive while the printer is offline). Otherwise the printer has one spool. */
export function slots(p: Printer): SlotView[] {
	if (!p.tray_slots || (!p.canvas?.trays.length && !p.tray_spools?.length)) return [];
	const active = p.canvas?.active_tray ?? -1;
	return Array.from({ length: p.tray_slots }, (_, id) => {
		const spool = p.tray_spools?.find((t) => t.tray_id === id);
		const tray = p.canvas?.trays.find((t) => t.id === id);
		if (spool) {
			return {
				n: id + 1,
				material: spool.material ?? '?',
				grams: spool.remaining_g != null ? Math.round(spool.remaining_g) : null,
				pct: spool.remaining_pct ?? 0,
				color: hex(spool.color_hex),
				name: spool.name ?? '',
				active: id === active,
				empty: false
			};
		}
		return {
			n: id + 1,
			material: tray?.material ?? '',
			grams: null,
			pct: 0,
			color: hex(tray?.color),
			// Without a Canvas report (offline) we can't tell empty from not linked.
			name: tray?.material ? 'Not linked' : p.canvas ? 'Empty' : 'Not linked',
			active: id === active,
			empty: !!p.canvas && !tray?.material
		};
	});
}

/** The one spool on a printer without a Canvas: the Spoolman spool located at it. */
export function singleSpool(p: Printer, spools: Spool[]): SlotView | null {
	const s = spools.find((sp) => !sp.archived && (sp.location === p.name || sp.location === p.id));
	if (!s) return null;
	const total = s.initial_weight ?? s.filament.weight ?? 0;
	const left = s.remaining_weight ?? 0;
	return {
		n: 1,
		material: s.filament.material ?? '?',
		grams: Math.round(left),
		pct: total ? Math.round((left / total) * 100) : 0,
		color: hex(s.filament.color_hex),
		name: [s.filament.vendor?.name, s.filament.name].filter(Boolean).join(' '),
		active: true,
		empty: false
	};
}
