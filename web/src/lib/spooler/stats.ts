// The Stats page's logic, as the previous interface: the period and filters, the
// print list, and the words and numbers it shows. The totals and the chart's
// series come from /api/stats (stats.py); this only draws them.
import { categoryLabel, duration, initiatorLabel } from './view';

export type EndState = 'complete' | 'cancelled' | 'error';

export type Pause = { since?: string; duration_s?: number | null; category?: string | null; initiated_by?: string | null };

/** One print in /api/history (printers/base.py writes it when a print ends). */
export type HistoryEntry = {
	id: string;
	timestamp: string; // when it ended, local time, "2026-12-09T08:14:00"
	started_at?: string | null;
	printer_id?: string;
	printer_name?: string;
	filename?: string;
	reference?: string;
	project?: string;
	note?: string;
	owner?: string;
	/** The API key's name a print came through, when one sent it (#185). */
	via?: string | null;
	/** Who pressed start on a queued job, when that was kept (owner is who queued it). */
	started_by?: string | null;
	queue_job_id?: string | null;
	verdict?: 'ok' | 'failed' | string | null;
	end_state?: EndState | string | null;
	completed?: boolean;
	print_time_s?: number;
	/** The slicer's estimate of the whole print, kept when it ended (#157). */
	estimated_time_s?: number | null;
	filament_mm?: number;
	filament_g?: number;
	current_layer?: number | null;
	total_layers?: number | null;
	material?: string;
	vendor?: string;
	spools?: { id: number; g: number }[];
	snapshot?: boolean;
	error_message?: string | null;
	error_code?: string | null;
	stop_reason?: string | null;
	initiated_by?: string | null;
	pauses?: Pause[];
};

export type Bucket = 'day' | 'week' | 'month';
export type SeriesPoint = { key: string; prints: number; grams: number; hours: number };

/** /api/stats (stats.compute_stats). */
export type Stats = {
	prints: number;
	results: Record<EndState, number>;
	success_rate: number | null;
	hours: number;
	grams: number;
	layers: number;
	avg_print_s: number | null;
	by_material: Record<string, number>;
	by_printer: Record<string, { prints: number; hours: number; grams: number; layers: number }>;
	failure_reasons: Record<string, number>;
	/** The slicer's estimate against completed prints without a pause (#157). */
	estimates?: {
		prints: number;
		median_pct: number | null;
		files: { filename: string; prints: number; estimated_s: number; actual_s: number; pct: number }[];
	};
	bucket: Bucket;
	series: SeriesPoint[];
};

/** Which number the chart shows per bar. */
export type Metric = 'grams' | 'prints' | 'hours';

/** One row of a BarList. */
export type BarRow = { label: string; value: number; text: string; sub?: string };

export type Range = '7' | '30' | '365' | 'all' | 'custom';
export type Period = { from: string; to: string };

const isoDay = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

/** The days a range covers, both ends included; empty strings mean no bound. */
export function statsPeriod(range: Range, custom: Period | null, today = new Date()): Period {
	if (range === 'custom') return custom ?? { from: '', to: '' };
	if (range === 'all') return { from: '', to: '' };
	const from = new Date(today);
	if (range === '365') {
		from.setMonth(from.getMonth() - 11);
		from.setDate(1);
	} else from.setDate(from.getDate() - (Number(range) - 1));
	return { from: isoDay(from), to: isoDay(today) };
}

/** The query /api/stats and /api/history.csv take. */
export function statsQuery(p: Period, printer: string): string {
	const q = new URLSearchParams();
	if (p.from) q.set('from', p.from);
	if (p.to) q.set('to', p.to);
	if (printer) q.set('printer', printer);
	return q.toString();
}

/** How a print ended. Entries from before end_state only say whether it completed. */
export function endStateOf(e: HistoryEntry): EndState {
	if (e.end_state === 'complete' || e.end_state === 'cancelled' || e.end_state === 'error') return e.end_state;
	return e.completed ? 'complete' : 'cancelled';
}

/** The prints in the period, on the printer, matching the search (file, reference, project, note). */
export function filterPrints(history: HistoryEntry[], p: Period, printer: string, search: string): HistoryEntry[] {
	const q = search.trim().toLowerCase();
	return history.filter((e) => {
		const day = (e.timestamp || '').slice(0, 10);
		if (p.from && day < p.from) return false;
		if (p.to && day > p.to) return false;
		if (printer && e.printer_id !== printer) return false;
		if (q && !`${e.filename ?? ''} ${e.reference ?? ''} ${e.project ?? ''} ${e.note ?? ''}`.toLowerCase().includes(q)) return false;
		return true;
	});
}

/** "412/412" for a finished print, "61/190" where a stopped one got to; null without a layer count. */
export function layerText(e: HistoryEntry): string | null {
	if (!e.total_layers) return null;
	if (endStateOf(e) === 'complete') return `${e.total_layers}/${e.total_layers}`;
	return `${e.current_layer ?? '—'}/${e.total_layers}`;
}

function niceStep(rough: number): number {
	const exp = Math.pow(10, Math.floor(Math.log10(rough)));
	for (const m of [1, 2, 2.5, 5, 10]) if (m * exp >= rough - 1e-9) return round(m * exp);
	return round(10 * exp);
}
const round = (v: number) => Math.round(v * 1e6) / 1e6;

/** The chart's value axis: about four round steps, the top at or above the largest value. */
export function axis(max: number): { step: number; top: number; ticks: number[] } {
	const step = max > 0 ? niceStep(max / 4) : 1;
	const top = Math.max(step, round(step * Math.ceil(round(max / step))));
	const ticks: number[] = [];
	for (let i = 0; round(i * step) <= top; i++) ticks.push(round(i * step));
	return { step, top, ticks };
}

const bucketDate = (key: string, kind: Bucket) => new Date(kind === 'month' ? `${key}-01T00:00` : `${key}T00:00`);

/** The axis label under a bar: "Dec 7", or "Dec 26" for a month. */
export function bucketLabel(key: string, kind: Bucket, locale?: string): string {
	const d = bucketDate(key, kind);
	return kind === 'month'
		? d.toLocaleDateString(locale, { month: 'short', year: '2-digit' })
		: d.toLocaleDateString(locale, { day: 'numeric', month: 'short' });
}

/** The bar's full name, for the tooltip and the table. */
export function bucketTitle(key: string, kind: Bucket, locale?: string): string {
	const d = bucketDate(key, kind);
	if (kind === 'month') return d.toLocaleDateString(locale, { month: 'long', year: 'numeric' });
	const label = d.toLocaleDateString(locale, { weekday: kind === 'day' ? 'short' : undefined, day: 'numeric', month: 'short', year: 'numeric' });
	return kind === 'week' ? `Week of ${label}` : label;
}

/** A number with at most `digits` decimals, grouped as the locale does. */
export const num = (v: number | null | undefined, digits = 0, locale?: string) =>
	Number(v ?? 0).toLocaleString(locale, { minimumFractionDigits: 0, maximumFractionDigits: digits });

/** "640 g", or "2.41 kg" from 1000 g. */
export const weight = (g: number, locale?: string) => (g >= 1000 ? `${num(g / 1000, 2, locale)} kg` : `${num(g, 0, locale)} g`);

/** "2 prints · 1,210 g": the line above the print list. */
export function printsSummary(rows: HistoryEntry[], locale?: string): string {
	const g = rows.reduce((s, e) => s + (e.filament_g || 0), 0);
	return `${rows.length} print${rows.length === 1 ? '' : 's'} · ${num(g, 0, locale)} g`;
}

/** Why a print didn't finish: the printer's message or the stop category, its code, and who stopped it. */
export function stopCause(e: HistoryEntry): string | null {
	if (endStateOf(e) === 'complete') return null;
	const cause = e.error_message || categoryLabel(e.stop_reason) || e.stop_reason || 'Cause not known';
	const code = e.error_code ? ` · code ${e.error_code}` : '';
	const by = e.initiated_by ? ` (${initiatorLabel(e.initiated_by) ?? e.initiated_by})` : '';
	return cause + code + by;
}

export type HistoryMessage =
	| { type: 'history_entry'; entry: HistoryEntry }
	| { type: 'history_update'; id: string; fields: Partial<HistoryEntry> }
	| { type: 'history_snapshot'; id: string };

/** The history list after a live message: a new print first, an edit or a new
 *  picture changes only that print. The same list back when nothing matched. */
export function applyHistoryMessage(list: HistoryEntry[], msg: HistoryMessage): HistoryEntry[] {
	if (msg.type === 'history_entry') return [msg.entry, ...list];
	const i = list.findIndex((e) => e.id === msg.id);
	if (i < 0) return list;
	const changed = msg.type === 'history_update' ? { ...list[i], ...msg.fields } : { ...list[i], snapshot: true };
	return list.map((e, n) => (n === i ? changed : e));
}

/** Who added a print to the queue and who started it, as [label, name] rows.
 *  `owner` is who queued a queue job, and who started any other print;
 *  `started_by` is who pressed start on a queued job (older entries lack it).
 *  One "Started by" row when it was the same person or a direct print. */
export function people(e: HistoryEntry): [string, string][] {
	const starter = e.started_by || null;
	const via = e.via ? ` via ${e.via}` : '';
	if (e.queue_job_id) {
		const rows: [string, string][] = [];
		if (e.owner && e.owner !== starter) rows.push(['Added by', `${e.owner}${via}`]);
		if (starter) rows.push(['Started by', `${starter}${e.owner === starter ? via : ''}`]);
		return rows;
	}
	const who = starter || e.owner;
	return who ? [['Started by', `${who}${via}`]] : [];
}

/** A difference from the slicer's estimate: "+5 %", "−12 %", or "on the estimate". */
export function pctText(pct: number): string {
	const r = Math.round(pct);
	return r === 0 ? 'on the estimate' : `${r > 0 ? '+' : '−'}${Math.abs(r)} %`;
}

/** "Slicer said 7h 29m, took 7h 50m (+5 %)" for a completed print without a
 *  pause; only what the slicer said when there is nothing fair to compare
 *  (cut short, or a pause the slicer didn't plan the time of); null without an estimate. */
export function estimateText(e: HistoryEntry): string | null {
	const est = e.estimated_time_s;
	if (!est || est <= 0) return null;
	const said = `Slicer said ${duration(est)}`;
	const took = e.print_time_s ?? 0;
	if (endStateOf(e) !== 'complete' || e.pauses?.length || took <= 0) return said;
	return `${said}, took ${duration(took)} (${pctText((100 * (took - est)) / est)})`;
}
