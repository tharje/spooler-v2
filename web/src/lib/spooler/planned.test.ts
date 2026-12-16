import { describe, it, expect } from 'vitest';
import { nextClock, overrunText, planTimes, plannedText } from './planned';
import type { Printer } from './types';

// Local times, built the way the code reads them.
const at = (h: number, m: number, dayOffset = 0) => {
	const d = new Date(2026, 11, 16 + dayOffset, h, m, 0, 0);
	return d.getTime() / 1000;
};
const NOW = at(14, 0);

describe('the next time a clock shows', () => {
	it('is today when it is still to come, else tomorrow', () => {
		expect(nextClock('16:30', NOW)).toBe(at(16, 30));
		expect(nextClock('06:00', NOW)).toBe(at(6, 0, 1));
		expect(nextClock('14:00', NOW)).toBe(at(14, 0, 1));
	});
	it('is nothing for a broken value', () => {
		expect(nextClock('', NOW)).toBeNull();
		expect(nextClock('25:00', NOW)).toBeNull();
	});
});

describe('planning a start', () => {
	it('starts at the time and finishes after getting ready and printing', () => {
		expect(planTimes('at', '06:00', NOW, 3600, 510)).toEqual({ start_at: at(6, 0, 1), finish_at: at(6, 0, 1) + 510 + 3600 });
	});
	it('works a finish-by time back to its start', () => {
		expect(planTimes('by', '16:00', NOW - 6 * 3600, 3600, 510)).toEqual({ start_at: at(16, 0) - 3600 - 510, finish_at: at(16, 0) });
	});
	it('has no finish without the print’s time, and cannot finish by without it', () => {
		expect(planTimes('at', '06:00', NOW, undefined, 510)).toEqual({ start_at: at(6, 0, 1), finish_at: null });
		expect(planTimes('by', '16:00', NOW, undefined, 510)).toEqual({ error: 'This file has no time estimate, so it can’t be planned to finish by a time.' });
	});
	it('says so when a finish-by time is too soon for the print', () => {
		expect(planTimes('by', '14:30', NOW, 3600, 0)).toEqual({ error: 'Too soon: the print takes longer than that. Start it now, or pick a later time.' });
	});
	it('counts no warm-up before the printer has learned one', () => {
		expect(planTimes('by', '16:00', NOW, 3600, null)).toEqual({ start_at: at(16, 0) - 3600, finish_at: at(16, 0) });
	});
});

describe('a printer whose prints run over the slicer’s estimate (#308)', () => {
	it('starts a finish-by plan that much earlier, so it is done in time', () => {
		// 1 h print, +10 %: 66 min of printing after 510 s getting ready
		expect(planTimes('by', '16:00', NOW, 3600, 510, 10)).toEqual({ start_at: at(16, 0) - 3960 - 510, finish_at: at(16, 0) });
	});
	it('expects a start-at plan to be done that much later', () => {
		expect(planTimes('at', '06:00', NOW, 3600, 510, 10)).toEqual({ start_at: at(6, 0, 1), finish_at: at(6, 0, 1) + 510 + 3960 });
	});
	it('never plans later for a printer whose prints finish early', () => {
		expect(planTimes('by', '16:00', NOW, 3600, 510, -8)).toEqual({ start_at: at(16, 0) - 3600 - 510, finish_at: at(16, 0) });
	});
	it('can make a finish-by time too soon once the overrun is counted', () => {
		// 1 h 50 min left: an hour plus 100 % does not fit
		expect('error' in planTimes('by', '15:50', NOW, 3600, 0, 100)).toBe(true);
		expect('error' in planTimes('by', '15:50', NOW, 3600, 0)).toBe(false);
	});
	it('says how much extra it allows, only when it allows some', () => {
		expect(overrunText(10)).toBe('Allows 10 % more than the slicer’s time: this printer’s prints usually run that much over.');
		expect(overrunText(0.4)).toBeNull();
		expect(overrunText(-5)).toBeNull();
		expect(overrunText(null)).toBeNull();
	});
});

describe('the card’s line', () => {
	const p = (planned: Printer['planned']) => ({ planned }) as Printer;
	it('says when it starts and when it should be done', () => {
		const t = (s: number) => new Date(s * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(plannedText(p({ start_at: at(15, 42), finish_at: at(17, 0), filename: 'a.gcode' }), NOW))
			.toBe(`Starts ${t(at(15, 42))} · done ~${t(at(17, 0))}`);
		expect(plannedText(p({ start_at: at(5, 42, 1), finish_at: null, filename: 'a.gcode' }), NOW))
			.toBe(`Starts tomorrow ${t(at(5, 42, 1))}`);
		expect(plannedText(p(null), NOW)).toBeNull();
	});
});
