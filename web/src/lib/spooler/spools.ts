// The spool page's logic, as the previous interface: spools of one kind stacked
// together, what is low or empty, the filters, where each spool is, and the
// deductions still waiting for Spoolman. Pure, so it is tested on its own.
import type { Spool } from './types';

export const remaining = (s: Spool) => Math.round(s.remaining_weight ?? 0);
export const total = (s: Spool) => Math.round(s.initial_weight ?? 1000);
export const pct = (s: Spool) => (total(s) > 0 ? Math.round((remaining(s) / total(s)) * 100) : 0);
export const colourHex = (s: Spool) => {
	const h = s.filament?.color_hex || '888888';
	return h.startsWith('#') ? h : `#${h}`;
};
export const spoolName = (s: Spool) => [s.filament?.vendor?.name, s.filament?.material, s.filament?.name].filter(Boolean).join(' ') || `Spool ${s.id}`;

/** Empty, low (under 10 %), or nothing to say. */
export const spoolTag = (s: Spool): 'empty' | 'low' | null => (remaining(s) === 0 ? 'empty' : pct(s) < 10 ? 'low' : null);
export const isLow = (s: Spool) => spoolTag(s) !== null;
export const lowCount = (spools: Spool[]) => spools.filter(isLow).length;

// ── Stacks of one kind ──
export type SpoolGroup = { key: string; label: string; spools: Spool[] };

const groupKey = (s: Spool) => {
	const f = s.filament ?? {};
	return [f.vendor?.name || '', f.material || '', f.name || '', colourHex(s).toLowerCase()].join('|');
};
const labelOf = (s: Spool) => `${s.filament?.vendor?.name || 'Unknown brand'} ${s.filament?.name || ''}`.trim();

export function groupTotals(g: SpoolGroup) {
	const left = g.spools.reduce((n, s) => n + remaining(s), 0);
	const all = g.spools.reduce((n, s) => n + total(s), 0);
	return { remaining: left, total: all, pct: all > 0 ? Math.round((left / all) * 100) : 0 };
}

/** 0 = every reel empty, 1 = running low, 2 = fine. */
export function groupRank(g: SpoolGroup): number {
	const t = groupTotals(g);
	if (t.remaining === 0) return 0;
	return t.total > 0 && t.pct < 10 ? 1 : 2;
}

/** Spools of the same brand, material, name and colour as one stack, least left
 *  first inside it; stacks that need attention first, then by name. */
export function spoolGroups(spools: Spool[]): SpoolGroup[] {
	const map = new Map<string, SpoolGroup>();
	for (const s of spools) {
		const k = groupKey(s);
		if (!map.has(k)) map.set(k, { key: k, label: labelOf(s), spools: [] });
		map.get(k)!.spools.push(s);
	}
	const groups = [...map.values()];
	for (const g of groups) g.spools.sort((a, b) => remaining(a) - remaining(b));
	return groups.sort((a, b) => groupRank(a) - groupRank(b) || a.label.localeCompare(b.label));
}

// ── Filters ──
export type SpoolFilter = { q: string; material: string; low: boolean };

export function spoolMatches(s: Spool, f: SpoolFilter): boolean {
	const fil = s.filament ?? {};
	if (f.material && (fil.material || '') !== f.material) return false;
	if (f.low && !isLow(s)) return false;
	const q = f.q.trim().toLowerCase();
	if (!q) return true;
	const hay = `${fil.vendor?.name || ''} ${fil.material || ''} ${fil.name || ''} ${s.location || ''}`.toLowerCase();
	return q.split(/\s+/).every((w) => hay.includes(w));
}

/** Where a spool is: "CC2 · slot 1" when it is linked to a Canvas slot, else
 *  its Spoolman location (a printer's name, or a shelf), or null when in stock. */
export function spoolSlot(
	s: Spool,
	trayMap: Record<string, Record<string, number>>,
	printers: Record<string, { id: string; name: string }>
): string | null {
	for (const [pid, slots] of Object.entries(trayMap)) {
		for (const [slot, id] of Object.entries(slots)) if (id === s.id) return `${printers[pid]?.name ?? pid} · slot ${Number(slot) + 1}`;
	}
	if (!s.location) return null;
	return printers[s.location]?.name ?? s.location;
}

// ── Deductions waiting for Spoolman (/api/spoolman-ledger) ──
export type LedgerItem = {
	id?: string;
	status: 'pending' | 'sending' | 'failed' | 'sent' | 'discarded' | string;
	grams?: number;
	spool_id?: number | null;
	printer_name?: string;
	filename?: string;
	created_at?: number;
	attempts?: number;
	next_try_at?: number | null;
	last_error?: string | null;
	note?: string | null;
	history_id?: string;
	part?: number;
	/** Sent, but a corrected link asks the person to check it in Spoolman (#142). */
	check?: string | null;
	/** Discarded because a corrected link moved it to this spool (#142). */
	moved_to?: number | null;
};

export type LedgerGroup = { key: string; items: LedgerItem[]; grams: number };

/** Deductions made while a print ran come in parts (#142): one row per print
 * and spool, in the order the list had them, with the parts in order. */
export function ledgerGroups(items: LedgerItem[]): LedgerGroup[] {
	const groups = new Map<string, LedgerGroup>();
	for (const e of items) {
		const key = e.history_id ? `${e.history_id}:${e.spool_id ?? 'none'}` : (e.id ?? '');
		const g = groups.get(key) ?? groups.set(key, { key, items: [], grams: 0 }).get(key)!;
		g.items.push(e);
		g.grams += e.grams ?? 0;
	}
	for (const g of groups.values()) g.items.sort((a, b) => (a.part ?? Infinity) - (b.part ?? Infinity));
	return [...groups.values()];
}

/** What the ledger card lists: a print and spool while something there still
 * needs Spoolman or a person, with the total of everything it deducts, the
 * parts Spoolman already has included. A part moved by a corrected link is
 * left out: its replacement is listed with the right spool. */
export function ledgerShown(items: LedgerItem[]): LedgerGroup[] {
	const kept = items.filter((e) => e.status !== 'dismissed' && e.moved_to == null);
	return ledgerGroups(kept)
		.filter((g) => g.items.some((e) => e.status !== 'sent' || e.check))
		// A group of only discarded entries shows what was not deducted.
		.map((g) => ({ ...g, grams: g.items.reduce((sum, e) => sum + (e.status === 'discarded' ? 0 : (e.grams ?? 0)), 0) || g.grams }));
}

function inTime(epoch: number, now: number): string {
	const s = Math.round(epoch - now);
	if (s <= 5) return 'shortly';
	if (s < 90) return `in ${s}s`;
	if (s < 5400) return `in ${Math.round(s / 60)} min`;
	return `in ${Math.round(s / 3600)} h`;
}

/** What happens next with a deduction, like _ledgerStatusText(); now in server seconds. */
/** Discarding a pending or failed entry throws away filament Spoolman was
 *  never told about, so it asks first. A sent entry with a check, or a
 *  discarded one, only leaves the list. */
export function discardWarns(e: LedgerItem): boolean {
	return e.status === 'pending' || e.status === 'failed';
}

export function ledgerStatusText(e: LedgerItem, now: number): string {
	if (e.status === 'discarded') return `Not deducted — ${e.last_error || 'discarded'}`;
	if (e.status === 'sending') return 'Sending…';
	if (e.status === 'sent') return 'In Spoolman';
	if (e.status === 'failed' && e.next_try_at == null) return 'Waiting for your decision';
	if (e.status === 'failed') return `Failed ${e.attempts}× — will try again ${inTime(e.next_try_at!, now)}`;
	return 'Waiting to be sent';
}
