import { describe, expect, it } from 'vitest';
import type { Spool } from './types';
import { groupTotals, isLow, lowCount, spoolGroups, spoolMatches, spoolSlot, spoolTag, ledgerStatusText, ledgerGroups, ledgerShown, discardWarns, type LedgerItem } from './spools';

const sp = (id: number, vendor: string, material: string, name: string, color: string, left: number, location: string | null = null, total = 1000): Spool => ({
	id, location, remaining_weight: left, initial_weight: total, filament: { vendor: { name: vendor }, material, name, color_hex: color }
});
const list = [
	sp(1, 'Elegoo', 'PETG', 'Rapid Black', '3f3f46', 580, 'CC2'),
	sp(4, 'Elegoo', 'PETG', 'Rapid Black', '3f3f46', 650),
	sp(9, 'Elegoo', 'PETG', 'Rapid Black', '#3F3F46', 60, 'CC1'),
	sp(3, 'Elegoo', 'PLA', 'Red', 'ef4444', 0),
	sp(5, 'Polymaker', 'PLA', 'PolyLite Blue', '3b82f6', 1000, 'Shelf A')
];

// The same grouping as _spoolGroups() in the previous interface.
describe('spool groups', () => {
	it('stacks spools of one brand, material, name and colour, least left first', () => {
		const g = spoolGroups(list);
		const black = g.find((x) => x.label === 'Elegoo Rapid Black')!;
		expect(black.spools.map((s) => s.id)).toEqual([9, 1, 4]);
		expect(groupTotals(black)).toEqual({ remaining: 1290, total: 3000, pct: 43 });
	});

	it('puts empty stacks first, then low ones, then by name', () => {
		const low = [sp(7, 'Acme', 'PLA', 'Low', 'fff', 50), sp(8, 'Zed', 'PLA', 'Fine', 'fff', 900), sp(2, 'Bee', 'PLA', 'Gone', 'fff', 0)];
		expect(spoolGroups(low).map((g) => g.label)).toEqual(['Bee Gone', 'Acme Low', 'Zed Fine']);
	});

	it('calls a spool empty, low (under 10 %) or nothing', () => {
		expect(spoolTag(list[3])).toBe('empty');
		expect(spoolTag(list[2])).toBe('low');
		expect(spoolTag(list[0])).toBeNull();
		expect(isLow(list[2]) && isLow(list[3]) && !isLow(list[0])).toBe(true);
		expect(lowCount(list)).toBe(2);
	});
});

describe('the filters', () => {
	it('searches brand, material, name and where it is, every word', () => {
		const ids = (q: string) => list.filter((s) => spoolMatches(s, { q, material: '', low: false })).map((s) => s.id);
		expect(ids('elegoo black')).toEqual([1, 4, 9]);
		expect(ids('shelf')).toEqual([5]);
		expect(ids('cc1')).toEqual([9]);
	});

	it('by material, and low or empty only', () => {
		expect(list.filter((s) => spoolMatches(s, { q: '', material: 'PLA', low: false })).map((s) => s.id)).toEqual([3, 5]);
		expect(list.filter((s) => spoolMatches(s, { q: '', material: '', low: true })).map((s) => s.id)).toEqual([9, 3]);
	});
});

describe('where a spool is', () => {
	it('names the Canvas slot when the spool is linked to one', () => {
		const trayMap = { cc2: { '0': 1, '2': 7 } };
		const printers = { cc2: { id: 'cc2', name: 'CC2' }, cc1: { id: 'cc1', name: 'CC1' } };
		expect(spoolSlot(list[0], trayMap, printers)).toBe('CC2 · slot 1');
		expect(spoolSlot(list[2], trayMap, printers)).toBe('CC1');
		expect(spoolSlot(list[1], trayMap, printers)).toBeNull();
		expect(spoolSlot(list[4], trayMap, printers)).toBe('Shelf A');
	});
});

describe('deductions waiting for Spoolman', () => {
	const now = 1_000_000;
	it('says what happens next, like _ledgerStatusText()', () => {
		expect(ledgerStatusText({ status: 'pending' }, now)).toBe('Waiting to be sent');
		expect(ledgerStatusText({ status: 'sending' }, now)).toBe('Sending…');
		expect(ledgerStatusText({ status: 'failed', next_try_at: null }, now)).toBe('Waiting for your decision');
		expect(ledgerStatusText({ status: 'failed', attempts: 3, next_try_at: now + 240 }, now)).toBe('Failed 3× — will try again in 4 min');
		expect(ledgerStatusText({ status: 'discarded', last_error: 'spool gone' }, now)).toBe('Not deducted — spool gone');
	});
});

describe('deductions made while a print ran (#142)', () => {
	it('puts the parts of one print and spool under one row with their total', () => {
		const items = [
			{ id: 'h1:7:2', history_id: 'h1', spool_id: 7, part: 2, grams: 50.2, status: 'failed' },
			{ id: 'h2:3', history_id: 'h2', spool_id: 3, grams: 4, status: 'pending' },
			{ id: 'h1:7:1', history_id: 'h1', spool_id: 7, part: 1, grams: 50.1, status: 'failed' },
			{ id: 'h1:8', history_id: 'h1', spool_id: 8, grams: 9, status: 'pending' }
		];
		const groups = ledgerGroups(items);
		expect(groups.map((g) => g.items.map((e) => e.id))).toEqual([['h1:7:1', 'h1:7:2'], ['h2:3'], ['h1:8']]);
		expect(groups[0].grams).toBeCloseTo(100.3);
	});

	it('counts the parts Spoolman already has in the total, and lists a print only while something is left to do', () => {
		const items = [
			{ id: 'h1:7:1', history_id: 'h1', spool_id: 7, part: 1, grams: 50, status: 'sent' },
			{ id: 'h1:7:2', history_id: 'h1', spool_id: 7, part: 2, grams: 50, status: 'failed' },
			{ id: 'h1:7', history_id: 'h1', spool_id: 7, grams: 10, status: 'pending' },
			{ id: 'h2:3:1', history_id: 'h2', spool_id: 3, part: 1, grams: 40, status: 'sent' },
			{ id: 'h2:3', history_id: 'h2', spool_id: 3, grams: 5, status: 'sent' }
		];
		const groups = ledgerShown(items);
		expect(groups.map((g) => g.key)).toEqual(['h1:7']);
		expect(groups[0].grams).toBeCloseTo(110);
	});

	it('shows a part Spoolman has when a corrected link asks to check it, and leaves out what was moved', () => {
		const items = [
			{ id: 'h1:1:1', history_id: 'h1', spool_id: 1, part: 1, grams: 59.7, status: 'sent', check: '59.7 g went to spool #1 …' },
			{ id: 'h1:1:2', history_id: 'h1', spool_id: 1, part: 2, grams: 50, status: 'discarded', last_error: 'Moved to spool #2: the link was corrected', moved_to: 2 },
			{ id: 'h1:1:2>2', history_id: 'h1', spool_id: 2, part: 2, grams: 50, status: 'sent' }
		];
		const groups = ledgerShown(items);
		expect(groups.map((g) => [g.key, g.grams])).toEqual([['h1:1', 59.7]]);
		expect(ledgerStatusText({ status: 'sent' }, 0)).toBe('In Spoolman');
	});
});

describe('discardWarns', () => {
	it('warns before throwing away filament Spoolman has not been told about', () => {
		expect(discardWarns({ status: 'pending' } as LedgerItem)).toBe(true);
		expect(discardWarns({ status: 'failed' } as LedgerItem)).toBe(true);
	});
	it('does not warn when the entry is only being cleared off the list', () => {
		expect(discardWarns({ status: 'sent', check: '20 g went to spool #1…' } as LedgerItem)).toBe(false);
		expect(discardWarns({ status: 'discarded' } as LedgerItem)).toBe(false);
	});
});
