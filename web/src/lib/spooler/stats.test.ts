import { describe, expect, it } from 'vitest';
import {
	applyHistoryMessage, axis, bucketLabel, bucketTitle, endStateOf, estimateText, filterPrints, layerText, pctText, people, printsSummary,
	statsPeriod, statsQuery, stopCause, weight, type HistoryEntry
} from './stats';

const entry = (over: Partial<HistoryEntry>): HistoryEntry => ({ id: 'x', timestamp: '2026-12-08T10:00:00', ...over }) as HistoryEntry;

describe('statsPeriod', () => {
	const today = new Date(2026, 11, 9, 15, 30); // Wed 9 Dec 2026, local time

	it('7 and 30 days end today and include today', () => {
		expect(statsPeriod('7', null, today)).toEqual({ from: '2026-12-03', to: '2026-12-09' });
		expect(statsPeriod('30', null, today)).toEqual({ from: '2026-11-10', to: '2026-12-09' });
	});

	it('12 months starts on the first of the month eleven months back', () => {
		expect(statsPeriod('365', null, today)).toEqual({ from: '2026-01-01', to: '2026-12-09' });
	});

	it('all has no bounds, and custom takes the dates as given', () => {
		expect(statsPeriod('all', null, today)).toEqual({ from: '', to: '' });
		expect(statsPeriod('custom', { from: '2026-10-01', to: '2026-10-31' }, today)).toEqual({ from: '2026-10-01', to: '2026-10-31' });
	});
});

describe('statsQuery', () => {
	it('leaves out what is empty', () => {
		expect(statsQuery({ from: '', to: '' }, '')).toBe('');
		expect(statsQuery({ from: '2026-12-03', to: '2026-12-09' }, 'cc2-1')).toBe('from=2026-12-03&to=2026-12-09&printer=cc2-1');
	});
});

describe('endStateOf', () => {
	it('uses end_state, and falls back to completed for old entries', () => {
		expect(endStateOf(entry({ end_state: 'error' }))).toBe('error');
		expect(endStateOf(entry({ completed: true }))).toBe('complete');
		expect(endStateOf(entry({ completed: false }))).toBe('cancelled');
	});
});

describe('filterPrints', () => {
	const h = [
		entry({ id: 'a', timestamp: '2026-12-09T08:14:00', printer_id: 'p1', filename: 'dragon.gcode', reference: '042' }),
		entry({ id: 'b', timestamp: '2026-12-02T21:40:00', printer_id: 'p2', filename: 'hook.gcode', project: 'Shed' }),
		entry({ id: 'c', timestamp: '2026-11-01T10:00:00', printer_id: 'p1', filename: 'knob.gcode', note: 'For the oven' })
	];

	it('keeps the days in the period, both ends included', () => {
		expect(filterPrints(h, { from: '2026-12-02', to: '2026-12-09' }, '', '').map((e) => e.id)).toEqual(['a', 'b']);
	});

	it('filters by printer', () => {
		expect(filterPrints(h, { from: '', to: '' }, 'p1', '').map((e) => e.id)).toEqual(['a', 'c']);
	});

	it('searches file, reference, project and note, ignoring case', () => {
		const ids = (q: string) => filterPrints(h, { from: '', to: '' }, '', q).map((e) => e.id);
		expect(ids('DRAGON')).toEqual(['a']);
		expect(ids('042')).toEqual(['a']);
		expect(ids('shed')).toEqual(['b']);
		expect(ids(' oven ')).toEqual(['c']);
	});
});

describe('layerText', () => {
	it('a finished print shows every layer; a stopped one where it got to', () => {
		expect(layerText(entry({ end_state: 'complete', current_layer: 410, total_layers: 412 }))).toBe('412/412');
		expect(layerText(entry({ end_state: 'error', current_layer: 61, total_layers: 190 }))).toBe('61/190');
	});

	it('nothing without a layer count; an unknown layer is a dash, not 0', () => {
		expect(layerText(entry({ end_state: 'complete' }))).toBeNull();
		expect(layerText(entry({ end_state: 'cancelled', current_layer: null, total_layers: 150 }))).toBe('—/150');
	});
});

describe('axis', () => {
	it('picks a round step and a top at or above the largest value', () => {
		expect(axis(148)).toEqual({ step: 50, top: 150, ticks: [0, 50, 100, 150] });
		expect(axis(3)).toEqual({ step: 1, top: 3, ticks: [0, 1, 2, 3] });
	});

	it('an empty series still has an axis', () => {
		expect(axis(0)).toEqual({ step: 1, top: 1, ticks: [0, 1] });
	});
});

// Dates and numbers follow the browser's locale; the tests pin one.
describe('bucket labels', () => {
	it('short labels for the axis', () => {
		expect(bucketLabel('2026-12-07', 'day', 'en-US')).toBe('Dec 7');
		expect(bucketLabel('2026-12', 'month', 'en-US')).toBe('Dec 26');
	});

	it('long titles for the tooltip and the table', () => {
		expect(bucketTitle('2026-12-07', 'day', 'en-US')).toBe('Mon, Dec 7, 2026');
		expect(bucketTitle('2026-12-07', 'week', 'en-US')).toBe('Week of Dec 7, 2026');
		expect(bucketTitle('2026-12', 'month', 'en-US')).toBe('December 2026');
	});
});

describe('summaries', () => {
	it('counts the prints and their filament', () => {
		expect(printsSummary([entry({ filament_g: 1200.4 }), entry({ filament_g: 10 })], 'en-US')).toBe('2 prints · 1,210 g');
		expect(printsSummary([entry({ filament_g: 5 })], 'en-US')).toBe('1 print · 5 g');
	});

	it('weight switches to kg from 1000 g', () => {
		expect(weight(640, 'en-US')).toBe('640 g');
		expect(weight(2410, 'en-US')).toBe('2.41 kg');
	});
});

describe('stopCause', () => {
	it('names why a print did not finish, with the code and who stopped it', () => {
		expect(stopCause(entry({ end_state: 'error', error_message: 'Nozzle temperature error', error_code: 'E0105', initiated_by: 'printer' })))
			.toBe('Nozzle temperature error · code E0105 (reported by printer)');
		expect(stopCause(entry({ end_state: 'cancelled', stop_reason: 'filament_runout' }))).toBe('Filament runout');
		expect(stopCause(entry({ end_state: 'cancelled' }))).toBe('Cause not known');
	});

	it('a finished print has no cause', () => {
		expect(stopCause(entry({ end_state: 'complete' }))).toBeNull();
	});
});

describe('applyHistoryMessage', () => {
	const h = [entry({ id: 'b' }), entry({ id: 'a' })];

	it('a new print goes first', () => {
		expect(applyHistoryMessage(h, { type: 'history_entry', entry: entry({ id: 'c' }) }).map((e) => e.id)).toEqual(['c', 'b', 'a']);
	});

	it('an edit and a new picture change only that print', () => {
		const edited = applyHistoryMessage(h, { type: 'history_update', id: 'a', fields: { reference: '7' } });
		expect(edited[1].reference).toBe('7');
		expect(edited[0]).toBe(h[0]);
		expect(applyHistoryMessage(h, { type: 'history_snapshot', id: 'b' })[0].snapshot).toBe(true);
	});

	it('a message about an unknown print leaves the list as it is', () => {
		expect(applyHistoryMessage(h, { type: 'history_update', id: 'zz', fields: { reference: '1' } })).toBe(h);
	});
});

describe('people: who added a print and who started it', () => {
	it('names both when someone else pressed start on a queued job', () => {
		expect(people(entry({ owner: 'claude', started_by: 'polly', queue_job_id: 'j1' }))).toEqual([
			['Added by', 'claude'],
			['Started by', 'polly']
		]);
	});

	it('gives one line when the same person queued and started it', () => {
		expect(people(entry({ owner: 'polly', started_by: 'polly', queue_job_id: 'j1' }))).toEqual([['Started by', 'polly']]);
	});

	it('says "Added by" for a queued print from before the starter was kept', () => {
		expect(people(entry({ owner: 'claude', queue_job_id: 'j1' }))).toEqual([['Added by', 'claude']]);
	});

	it('says "Started by" for a print started directly', () => {
		expect(people(entry({ owner: 'polly' }))).toEqual([['Started by', 'polly']]);
	});

	it('names who started it even when nobody is on record for queueing it', () => {
		expect(people(entry({ started_by: 'polly', queue_job_id: 'j1' }))).toEqual([['Started by', 'polly']]);
	});

	it('labels the API key a print came through with via <key name>', () => {
		expect(people(entry({ owner: 'claude', started_by: 'polly', queue_job_id: 'j1', via: 'Home dashboard' }))).toEqual([
			['Added by', 'claude via Home dashboard'],
			['Started by', 'polly']
		]);
		expect(people(entry({ owner: 'sam', queue_job_id: 'j1', via: 'Home dashboard' }))).toEqual([
			['Added by', 'sam via Home dashboard']
		]);
		expect(people(entry({ owner: 'sam', via: 'Home dashboard' }))).toEqual([
			['Started by', 'sam via Home dashboard']
		]);
	});

	it('has nothing to say with login off', () => {
		expect(people(entry({}))).toEqual([]);
	});
});

describe('the slicer’s estimate against the print (#157)', () => {
	const done = { end_state: 'complete', estimated_time_s: 26940, print_time_s: 28200 }; // 7h 29m, took 7h 50m

	it('says what the slicer said, what it took and by how much', () => {
		expect(estimateText(entry(done))).toBe('Slicer said 7h 29m, took 7h 50m (+5 %)');
		expect(estimateText(entry({ ...done, print_time_s: 25000 }))).toBe('Slicer said 7h 29m, took 6h 56m (−7 %)');
	});

	it('only gives the estimate when there is nothing fair to compare', () => {
		expect(estimateText(entry({ ...done, end_state: 'cancelled' }))).toBe('Slicer said 7h 29m');
		expect(estimateText(entry({ ...done, pauses: [{ duration_s: 600 }] }))).toBe('Slicer said 7h 29m');
	});

	it('has nothing to say without an estimate', () => {
		expect(estimateText(entry({ end_state: 'complete', print_time_s: 600 }))).toBeNull();
	});

	it('words a difference in percent', () => {
		expect(pctText(4.6)).toBe('+5 %');
		expect(pctText(-12.2)).toBe('−12 %');
		expect(pctText(0.3)).toBe('on the estimate');
	});
});
