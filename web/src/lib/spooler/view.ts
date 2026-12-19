// Turns Spooler's payloads into what the printer card shows. Pure functions,
// so they can be unit-tested without a browser.

import type { Printer, Reason, Spool } from './types';

export const STATE: Record<string, { label: string; tone: string; live: boolean }> = {
	printing: { label: 'Printing', tone: 'bg-info/15 text-info', live: true },
	preparing: { label: 'Preparing', tone: 'bg-info/15 text-info', live: true },
	pausing: { label: 'Pausing', tone: 'bg-warning/15 text-warning', live: true },
	paused: { label: 'Paused', tone: 'bg-warning/15 text-warning', live: false },
	stopping: { label: 'Stopping', tone: 'bg-warning/15 text-warning', live: true },
	complete: { label: 'Complete', tone: 'bg-success/15 text-success', live: false },
	cancelled: { label: 'Cancelled', tone: 'bg-muted text-muted-foreground', live: false },
	error: { label: 'Error', tone: 'bg-danger/15 text-danger', live: false },
	idle: { label: 'Idle', tone: 'bg-muted text-muted-foreground', live: false },
	offline: { label: 'Offline', tone: 'bg-muted text-muted-foreground', live: false },
	unknown: { label: 'Unknown', tone: 'bg-muted text-muted-foreground', live: false }
};

export const stateOf = (p: Printer) => STATE[p.state] ?? STATE.unknown;

// Why a printer is unreachable, as printers/base.py classifies it. Short
// enough for the camera placeholder at 360 px; unknown codes stay quiet.
const OFFLINE_TEXT: Record<string, string> = {
	refused: 'connection refused',
	timeout: 'not answering',
	unreachable: 'no route',
	auth: 'access code refused',
	silent: 'stopped reporting',
	error: 'connection error'
};

/** "Printer offline — no route", or "" while connected. */
export function offlineText(p: Printer): string {
	if (p.connected) return '';
	const why = p.offline_reason ? OFFLINE_TEXT[p.offline_reason] : '';
	return why ? `Printer offline — ${why}` : 'Printer offline';
}

export const isPrinting = (p: Printer) => ['printing', 'preparing'].includes(p.state);
export const isPaused = (p: Printer) => ['paused', 'pausing'].includes(p.state);

/** The print speed in percent, where each printer type reports it. */
export const speed = (p: Printer) =>
	Math.round((p.printer_type === 'cc2' ? p.status?.SpeedFactor : p.status?.PrintInfo?.PrintSpeedPct) ?? 100);

/** The speed modes on every printer card. A CC2 only knows these four (method 1031).
 *  A CC1 takes any percentage, but gets the same four stops. A speed set elsewhere (for
 *  example 75 % on the printer) sits on the nearest stop and shows as that number only. */
export const SPEED_MODES: [number, string][] = [[50, 'Silent'], [100, 'Balanced'], [130, 'Sport'], [160, 'Ludicrous']];

/** The last move's speed with the speed factor applied: what the print actually runs at.
 *  The firmware reports the move's feed before the factor (mm/s, from gcode_move.speed). */
export function effectiveSpeed(p: Printer): number | null {
	const move = p.status?.PrintSpeed;
	if (typeof move !== 'number') return null;
	return Math.round((move * speed(p)) / 100);
}

/** Whether a committed slider value is a stop the user moved to. Bits UI updates and commits
 *  on a plain click of the thumb too, which must not become a printer command; a keyboard step
 *  has no pointer-down (null) and always counts as a move. */
export function speedPicked(start: number | null, value: number): boolean {
	return start === null || value !== start;
}

export const isActive = (p: Printer) => ['printing', 'preparing', 'pausing', 'paused', 'stopping'].includes(p.state);

/** What the power button's tooltip says: switch state, auto-off, or why it is disabled. */
export function powerButtonHint(
	state: string,
	autoOff: string | null | undefined,
	autoOffEnabled: boolean,
	delayMin: number | null | undefined,
	locked: boolean
): string {
	const shown = state === 'unknown' ? 'state unknown' : state;
	if (locked) return `${shown} · stop the print before switching the power off`;
	const pending =
		autoOff === 'armed'
			? 'will switch off once the nozzle has cooled'
			: autoOff === 'cooling'
				? 'switching off after the cooldown'
				: autoOff === 'switching_off'
					? 'switching off now'
					: autoOffEnabled
						? `switches off ${delayMin ?? 5} min after the nozzle cools`
						: '';
	return [shown, pending].filter(Boolean).join(' · ');
}

/** Linking a *different* spool to the active tray during a print is ambiguous:
 *  the old link was probably wrong (charge the whole print to the new spool),
 *  but the spool may also have been swapped (split at this moment). Ask. */
export const needsMidPrintChoice = (
	p: Printer,
	trayId: number,
	current: number | null,
	chosen: number | null
): boolean =>
	chosen != null &&
	current != null &&
	chosen !== current &&
	isActive(p) &&
	(p.canvas?.active_tray ?? -1) === trayId;

/** 4980 -> "1h 23m", 300 -> "5m", 59 -> "<1m", 0 -> "0m". Under a minute is
 *  not "0m", which would read as done while a print still has seconds left. */
export function duration(seconds: number | null | undefined): string {
	const s = Math.max(0, Math.round(seconds ?? 0));
	if (s > 0 && s < 60) return '<1m';
	const h = Math.floor(s / 3600);
	const m = Math.floor((s % 3600) / 60);
	return h ? `${h}h ${m}m` : `${m}m`;
}

/** When the print should be done, from the printer's own estimate: "Done ~14:05",
 *  "Done tomorrow 08:10" or "Done Dec 9, 08:10", like formatFinishAt() in
 *  the previous interface. Nothing while paused: the estimate only moves on resume. */
export function doneAt(p: Printer, now = Date.now() / 1000): string | null {
	const left = timeLeft(p);
	if (!isActive(p) || isPaused(p) || !left) return null;
	const c = clockIn(p, left, now);
	if (c.ahead <= 0) return `Done ~${c.time}`;
	if (c.ahead === 1) return `Done tomorrow ${c.time}`;
	return `Done ${c.date}, ${c.time}`;
}

/** The clock `seconds` from now, and how many days ahead that is. server_time
 *  is when Spooler built the payload; count from there. */
function clockIn(p: Printer, seconds: number, now: number) {
	const at = new Date(((p.server_time || now) + seconds) * 1000);
	const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
	return {
		time: at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
		date: at.toLocaleDateString([], { month: 'short', day: 'numeric' }),
		ahead: Math.round((day(at) - day(new Date(now * 1000))) / 86_400_000)
	};
}

/** "14:32", "tomorrow 14:32" or "Dec 16, 14:32". */
function clockText(p: Printer, seconds: number, now: number): string {
	const c = clockIn(p, seconds, now);
	return c.ahead <= 0 ? c.time : c.ahead === 1 ? `tomorrow ${c.time}` : `${c.date}, ${c.time}`;
}

/** The time left: while the printer gets ready, the rest of that and the whole
 *  print (#315); then the file's own figure at the print's measured pace (#158)
 *  when Spooler has one, else the printer's, which can jump by minutes (#154). */
export function timeLeft(p: Printer): number {
	return p.warmup?.finish_in_s ?? p.eta?.remaining_s ?? p.time_remaining;
}

/** What getting ready (heating, levelling, homing) takes on this printer for a
 *  start with or without levelling, learned from its recent prints; null until
 *  that kind has a few. One kind never borrows the other's time (#315, #325). */
export function readySeconds(p: Printer, leveling: boolean): number | null {
	return (leveling ? p.warmup?.levelled : p.warmup?.plain) ?? null;
}

/** For the start dialog: "+ ~9m to get ready", or null when not known. */
export function readyText(p: Printer, leveling: boolean): string | null {
	const s = readySeconds(p, leveling);
	if (s == null) return null;
	return s < 30 ? '+ under a minute to get ready' : `+ ~${Math.max(1, Math.round(s / 60))}m to get ready`;
}

/** How the print keeps to the slicer's plan: "on schedule" within 5 %. */
export function paceText(p: Printer): string | null {
	const pace = p.eta?.pace;
	if (pace == null || !Number.isFinite(pace)) return null;
	const off = Math.round(Math.abs(pace - 1) * 100);
	if (off < 5) return 'on schedule';
	return `${off} % ${pace > 1 ? 'behind' : 'ahead'}`;
}

/** The status badge: the phase while preparing/printing/error, and an error's code. */
export function badgeText(p: Printer): string {
	if (p.state === 'error' && p.state_reason?.code != null) return `Error (${p.state_reason.code})`;
	if (p.phase && ['preparing', 'error', 'printing'].includes(p.state)) return p.phase;
	return stateOf(p).label;
}

/** The slicer's pauses, as positions on the progress bar, and the next one with its ETA.
 *  The bar is time-based, so a pause goes where the slicer's own time position
 *  puts it (pct, from its M73 P lines, #168); without one, by its share of the
 *  layers, which is only right when every layer takes the same time. */
export function pauses(p: Printer, now = Date.now() / 1000) {
	const total = p.total_layer || Number(p.gcode_layers) || 0;
	const list = (p.gcode_pauses ?? []).filter((x) => Number.isInteger(x.layer) && x.layer > 0);
	const pos = (x: (typeof list)[number]) => (Number.isFinite(x.pct) ? (x.pct as number) : total ? (x.layer / total) * 100 : null);
	const ticks = list
		.map((x) => ({ at: pos(x), layer: x.layer + 1 }))
		.filter((t): t is { at: number; layer: number } => t.at != null && t.at > 0 && t.at < 100);
	const timed = list.filter((x) => Number.isFinite(x.pct));
	const progress = p.progress;
	const byTime = timed.length > 0 && progress != null && Number.isFinite(progress);
	// The printer pauses when it reaches the layer, not at the slicer's time mark
	// (#303): a pause stays next until the printer's layer (from 1) is the
	// pause's (from 0) + 1. Without a layer from the printer, the time mark decides.
	const next = p.layer > 0
		? list.filter((x) => x.layer + 1 > p.layer).sort((a, b) => a.layer - b.layer)[0]
		: byTime
			? timed.filter((x) => (x.pct as number) > progress).sort((a, b) => (a.pct as number) - (b.pct as number))[0]
			: undefined;
	if (!next) return { ticks, next: null };
	// The file's own figure for this pause (#158); else the time left, shared out
	// by time position, or else evenly over the layers left.
	const fromFile = p.eta?.pause_in_s?.[String(next.layer)];
	const share = !(p.time_remaining > 0)
		? null
		: byTime && Number.isFinite(next.pct)
			? progress < 100 ? Math.round((p.time_remaining * ((next.pct as number) - progress)) / (100 - progress)) : null
			: total > p.layer ? Math.round((p.time_remaining * (next.layer - p.layer)) / (total - p.layer)) : null;
	const raw = fromFile != null ? fromFile : share;
	// Past its time mark but not yet reached: due any moment, not "in the past".
	const eta = raw == null ? null : Math.max(0, raw);
	// gcode_pauses counts layers from 0; the printer and the slicer from 1.
	return { ticks, next: { layer: next.layer + 1, eta, at: eta == null ? null : clockText(p, eta, now), z: next.z ?? null } };
}

/** Data is stale when the printer has gone quiet while still connected: 30 s
 *  mid-print, 2 min otherwise. serverNow is the server's clock, not the browser's. */
export function isStale(p: Printer, serverNow: number): boolean {
	if (!p.connected || p.last_seen == null) return false;
	return serverNow - p.last_seen > (isPrinting(p) ? 30 : 120);
}

export function ago(seconds: number): string {
	const d = Math.max(0, Math.round(seconds));
	if (d < 60) return `${d}s ago`;
	const m = Math.round(d / 60);
	return m < 60 ? `${m}m ago` : `${Math.round(m / 60)}h ago`;
}

const REASON_KIND: Record<string, string> = { pause: 'Paused', stop: 'Stopped', error: 'Error' };
const REASON_CATEGORY: Record<string, string> = {
	filament_runout: 'Filament runout', nozzle_clog: 'Nozzle clog', thermal: 'Thermal issue', collision: 'Collision detected',
	power_loss: 'Power loss', door_open: 'Door open', leveling: 'Leveling failed', fan: 'Fan fault', motion: 'Motion fault',
	sensor: 'Sensor fault', hardware: 'Hardware fault', connection: 'Lost communication with a printer part', system: 'System error',
	filament_feed: 'Filament feed problem', filament_tangle: 'Filament tangled', user: 'User action', unknown: 'Reason not yet identified'
};
const REASON_BY: Record<string, string> = {
	spooler: 'from Spooler',
	printer: 'reported by printer',
	gcode: 'planned in the g-code',
	unknown: 'from printer screen, app, or unknown source'
};

/** Why the printer paused, stopped or failed, as renderReasonBox() in the previous interface
 *  words it. A pause from Spooler or one the file planned has a known cause, so no
 *  "not yet identified". */
export function reasonText(r: Reason) {
	const by = REASON_BY[r.initiated_by ?? 'unknown'] ?? REASON_BY.unknown;
	const knownSource = r.initiated_by === 'spooler' || r.initiated_by === 'gcode';
	const detail = knownSource ? r.message || '' : r.message || REASON_CATEGORY[r.category ?? 'unknown'] || REASON_CATEGORY.unknown;
	return { title: REASON_KIND[r.kind ?? ''] ?? 'Notice', by, detail };
}

/** The label for a stop or pause category ("filament_runout" -> "Filament runout"), or undefined. */
export const categoryLabel = (c: string | null | undefined): string | undefined => (c ? REASON_CATEGORY[c] : undefined);
/** Who paused or stopped it, as the card words it ("printer" -> "reported by printer"), or undefined. */
export const initiatorLabel = (who: string | null | undefined): string | undefined => (who ? REASON_BY[who] : undefined);

export function faultText(f: Omit<Reason, 'kind' | 'initiated_by'>): string {
	return f.message || REASON_CATEGORY[f.category ?? 'unknown'] || REASON_CATEGORY.unknown;
}

export function model(p: Printer): string {
	// The CC2 names its model in attrs.Model; the CC1 in MachineName.
	return p.attrs?.MachineName || p.attrs?.Model || p.attrs?.Name || p.printer_type.toUpperCase();
}

/** The vendor, when the printer reports one; the Elegoo protocols don't. */
export function vendor(p: Printer): string {
	return p.attrs?.BrandName || ({ cc1: 'Elegoo', cc2: 'Elegoo' } as Record<string, string>)[p.printer_type] || '';
}

/** "Elegoo Centauri Carbon 2": the full vendor and model, for a wide header. */
export function fullName(p: Printer): string {
	const m = model(p);
	const v = vendor(p);
	// A model that fell back to the type ("CC2") says nothing about the vendor.
	if (!v || m === p.printer_type.toUpperCase() || m.toLowerCase().startsWith(v.toLowerCase())) return m;
	return `${v} ${m}`;
}

/** "CC2": the short name a phone header has room for. */
export function shortName(p: Printer): string {
	return ({ cc1: 'CC1', cc2: 'CC2' } as Record<string, string>)[p.printer_type] ?? model(p);
}

export function cameraSrc(p: Printer): string | null {
	if (!p.connected || !p.camera_url || p.camera_connected === false) return null;
	return `/api/camera/${encodeURIComponent(p.id)}`;
}

/** "3.56 m · 10.6 / 25.6 g": metres used, and grams against the slicer's plan. */
export function filament(p: Printer): string | null {
	if (!p.filament_g && !p.filament_planned_g && !p.filament_mm) return null;
	// An estimate (the printer reports no extrusion counter) says so with a ~.
	const about = p.filament_estimated ? '~' : '';
	const used = `${about}${(p.filament_g ?? 0).toFixed(1)}`;
	const grams = p.filament_planned_g ? `${used} / ${p.filament_planned_g.toFixed(1)} g` : `${about || '~'}${(p.filament_g ?? 0).toFixed(1)} g`;
	return p.filament_mm ? `${about}${(p.filament_mm / 1000).toFixed(2)} m · ${grams}` : grams;
}

export type SlotView = {
	n: number;
	material: string;
	grams: number | null;
	pct: number;
	color: string | null;
	name: string;
	active: boolean;
	/** Canvas auto-link asks which spool is in the slot: the ones to pick from. */
	ask?: number[];
	/** Filament is loaded but no spool is linked, so a print isn't booked anywhere. */
	unlinked?: boolean;
	empty: boolean;
	total?: number;
	low?: boolean;
	none?: boolean;
	/** grams is the estimate during a print (#148), not Spoolman's weight. */
	estimated?: boolean;
};

/** What the print has left on a spool now (#148), or null: Spoolman's weight
 *  only moves when the print ends. */
const estimateFor = (p: Printer, spoolId: number | null | undefined): number | null =>
	spoolId != null ? (p.spool_estimates?.[String(spoolId)] ?? null) : null;

/** A spool colour as CSS, or null when it has none: the theme's muted colour stands in then. */
export const hex = (c: string | null | undefined) => (c ? (c.startsWith('#') ? c : `#${c}`) : null);

/** Ink for text laid over a filament swatch (a Canvas slot number): black on
 *  light colours, white on dark ones, by relative luminance — so it stays
 *  readable on a black spool (#299). Null when the colour is not a 6-digit
 *  hex, and the theme's foreground stands in. */
export function swatchInk(colour: string | null | undefined): '#000' | '#fff' | null {
	const m = /^#?([0-9a-f]{6})$/i.exec(colour ?? '');
	if (!m) return null;
	const n = parseInt(m[1], 16);
	const lin = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
		const s = c / 255;
		return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
	});
	const luminance = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
	return luminance > 0.179 ? '#000' : '#fff';
}

/** Canvas slots (CC2, or a CC1 with a Canvas), joined with their Spoolman spools.
 *  Shown when the Canvas reports its trays, or when trays are linked (the links
 *  survive while the printer is offline). Otherwise the printer has one spool. */
export function slots(p: Printer): SlotView[] {
	if (!p.tray_slots || (!p.canvas?.trays.length && !p.tray_spools?.length)) return [];
	const active = p.canvas?.active_tray ?? -1;
	return Array.from({ length: p.tray_slots }, (_, id) => {
		const spool = p.tray_spools?.find((t) => t.tray_id === id);
		const tray = p.canvas?.trays.find((t) => t.id === id);
		// Canvas auto-link asks which spool is in the slot.
		const ask = p.tray_choices?.[String(id)];
		const asking = ask?.length ? { name: 'Which spool?', empty: false, ask } : {};
		const loaded = tray?.status === 1 || tray?.status === 2;
		// The printer says the slot is empty: a stored link (bookkeeping for the deduction)
		// is not proof that a spool is there, and the last record can outlive the spool.
		const empty = !!p.canvas && tray?.status === 0;
		if (spool && !empty) {
			const est = estimateFor(p, spool.spool_id);
			return {
				n: id + 1,
				// The printer's record is the truth about what is in the slot; the link adds the
				// spool's name and remaining weight, and stands in while the printer is offline.
				material: tray?.material || spool.material || '?',
				grams: est ?? (spool.remaining_g != null ? Math.round(spool.remaining_g) : null),
				pct: est != null && spool.total_g ? Math.round((est / spool.total_g) * 100) : spool.remaining_pct ?? 0,
				...(est != null ? { estimated: true } : {}),
				color: hex(tray?.color) || hex(spool.color_hex),
				name: spool.name ?? '',
				active: id === active,
				empty: false,
				...asking
			};
		}
		return {
			n: id + 1,
			material: empty ? '' : tray?.material ?? '',
			grams: null,
			pct: 0,
			color: empty ? null : hex(tray?.color),
			// Without a Canvas report (offline) we can't tell empty from not linked.
			name: empty ? 'Empty' : loaded ? 'No spool linked' : tray?.material ? 'Not linked' : p.canvas ? 'Empty' : 'Not linked',
			active: id === active,
			empty: empty || (!!p.canvas && !tray?.material),
			...(loaded ? { unlinked: true } : {}),
			...asking
		};
	});
}

/** The one spool on a printer without a Canvas: the Spoolman spool located at it. */
export function singleSpool(p: Printer, spools: Spool[]): SlotView | null {
	const s = spools.find((sp) => !sp.archived && (sp.location === p.name || sp.location === p.id));
	if (!s) return null;
	const total = s.initial_weight ?? s.filament.weight ?? 0;
	const est = estimateFor(p, s.id);
	const left = est ?? s.remaining_weight ?? 0;
	return {
		n: 1,
		material: s.filament.material ?? '?',
		grams: Math.round(left),
		pct: total ? Math.round((left / total) * 100) : 0,
		color: hex(s.filament.color_hex),
		name: [s.filament.vendor?.name, s.filament.name].filter(Boolean).join(' '),
		active: true,
		empty: false,
		total: Math.round(total),
		// The same tags as the current card: Empty at 0 g, Low under 10 %.
		none: Math.round(left) === 0,
		low: Math.round(left) > 0 && total > 0 && (left / total) * 100 < 10,
		...(est != null ? { estimated: true } : {})
	};
}

/** The fields the idle card reads from one history entry. Narrower than stats.ts's
 *  HistoryEntry, so this module keeps no dependency on the Stats page. */
export type LastPrintEntry = {
	printer_id?: string;
	filename?: string;
	timestamp?: string;
	end_state?: string | null;
	completed?: boolean;
	print_time_s?: number;
	current_layer?: number | null;
	total_layers?: number | null;
	filament_g?: number;
};

export type LastPrintView = {
	filename: string;
	result: string;
	when: string | null;
	elapsed: string | null;
	layers: string | null;
	filament: string | null;
};

/** The newest finished print for a printer (history is newest first), in the slots the idle
 *  card shows. Null when the printer has no history. */
export function lastPrint(entries: LastPrintEntry[], printerId: string, now = new Date()): LastPrintView | null {
	const e = entries.find((x) => x.printer_id === printerId);
	if (!e) return null;
	const at = e.timestamp ? new Date(e.timestamp) : null;
	const known = at != null && !Number.isNaN(at.getTime());
	return {
		filename: e.filename || 'print',
		result:
			e.end_state === 'cancelled' ? 'Cancelled'
				: e.end_state === 'error' ? 'Error'
					: e.end_state === 'complete' || e.completed ? 'Completed'
						: '',
		// Today: the time; older: the day, which is what a glance needs and keeps the row short.
		when: !known ? null
			: at.toDateString() === now.toDateString()
				? at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
				: at.toLocaleDateString([], { month: 'short', day: 'numeric' }),
		elapsed: e.print_time_s ? duration(e.print_time_s) : null,
		layers: e.current_layer != null && e.total_layers != null ? `${e.current_layer} / ${e.total_layers}` : null,
		filament: e.filament_g ? `${e.filament_g.toFixed(1)} g` : null
	};
}
