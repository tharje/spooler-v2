import { describe, expect, it } from 'vitest';
import type { QueueJob } from './types';
import {
	canEditLabels,
	addedText,
	boardColumns,
	canWriteNote,
	timeFromInput,
	timeToInput,
	infoText,
	jobMaterials,
	jobSeconds,
	jobStartAfter,
	jobTimeText,
	labelsFollowPrint,
	linkedPrinterVisible,
	timeBoundsText,
	listSections,
	finishAt,
	priorityLevel,
	projectChart,
	projectColours,
	projectsByState,
	queueFiltered,
	queueLength,
	queueProjects,
	queueSchedule,
	readyPrinterFor,
	requirementsText
} from './queue';

// A job as /api/queue sends it, with only what a test needs.
const job = (over: Partial<QueueJob> & { id: string }): QueueJob => ({
	status: 'queued',
	filename: `${over.id}.gcode`,
	printer_type: 'cc1',
	printer_id: null,
	assigned_printer_id: null,
	quantity: 1,
	priority: 0,
	...over
});
const timed = (id: string, secs: number, over: Partial<QueueJob> = {}) => job({ id, print_info: { print_time: secs }, ...over });

// The same cases as tests/test_job_queue.py once ran against queueSchedule() in the previous interface.
describe('queueSchedule', () => {
	it('runs the queue after the print on now', () => {
		const printers = { cc1: { id: 'cc1', printer_type: 'cc1', state: 'printing', time_remaining: 600 } };
		const jobs = [timed('p', 3600, { status: 'printing', assigned_printer_id: 'cc1' }), timed('a', 1000), timed('b', 2000, { quantity: 2 })];
		const r = queueSchedule(jobs, printers, 0);
		expect(r.jobs.p.end).toBe(600_000);
		expect(r.jobs.a.end).toBe(1_600_000);
		expect(r.jobs.b.end).toBe(5_600_000);
		expect(r.printers.cc1).toEqual({ count: 2, secs: 5000, end: 5_600_000, unsure: false });
	});

	it('gives a job any printer can take to the one free first, and skips offline printers', () => {
		const printers = {
			x: { id: 'x', printer_type: 'cc1', state: 'printing', time_remaining: 3000 },
			y: { id: 'y', printer_type: 'cc1', state: 'idle' },
			z: { id: 'z', printer_type: 'cc2', state: 'idle' },
			off: { id: 'off', printer_type: 'cc1', state: 'offline', connected: false }
		};
		const jobs = [timed('a', 1000), timed('b', 1000), timed('c', 1000, { printer_id: 'off' }), timed('d', 500, { printer_type: 'cc2' })];
		const r = queueSchedule(jobs, printers, 0);
		expect(r.jobs.a).toEqual({ printer: 'y', end: 1_000_000 });
		expect(r.jobs.b).toEqual({ printer: 'y', end: 2_000_000 });
		expect(r.jobs.c).toBeUndefined();
		expect(r.jobs.d).toEqual({ printer: 'z', end: 500_000 });
	});

	it('marks a printer unsure after a job with no print time', () => {
		const printers = { cc1: { id: 'cc1', printer_type: 'cc1', state: 'idle' } };
		const r = queueSchedule([timed('a', 0), timed('b', 100)], printers, 0);
		expect(r.jobs.b.end).toBeNull();
		expect(r.printers.cc1.unsure).toBe(true);
		expect(r.printers.cc1.secs).toBe(100);
	});

	it("counts each copy's warm-up on the printer, and a printer still getting ready (#315)", () => {
		const warmup = { levelled: 500, plain: 100, any: 300, left_s: 200, finish_in_s: 800 };
		const printers = { cc1: { id: 'cc1', printer_type: 'cc1', state: 'preparing', time_remaining: 0, warmup } };
		const r = queueSchedule([timed('a', 1000, { quantity: 2 })], printers, 0);
		expect(r.printers.cc1.secs).toBe(2 * (1000 + 300));
		expect(r.jobs.a.end).toBe((800 + 2 * 1300) * 1000);
	});

	it('adds no warm-up for a printer that has not learned one yet', () => {
		const printers = { cc1: { id: 'cc1', printer_type: 'cc1', state: 'idle', warmup: { levelled: null, plain: null, any: null, left_s: null, finish_in_s: null } } };
		expect(queueSchedule([timed('a', 1000)], printers, 0).jobs.a.end).toBe(1_000_000);
	});

	it('leaves the inbox out of the line', () => {
		const printers = { cc1: { id: 'cc1', printer_type: 'cc1', state: 'idle' } };
		expect(queueSchedule([timed('a', 100, { inbox: true })], printers, 0).jobs.a).toBeUndefined();
	});
});

// The same cases as test_the_queue_filters_by_filament_printer_and_project.
describe('queueFiltered', () => {
	const jobs = [
		job({ id: 'a', material: 'petg', printer_type: 'cc1', project: 'Garmin' }),
		job({ id: 'b', material: null, printer_type: null, printer_id: 'cc2', print_info: { color_map: [{ name: 'PLA', g: 5 }, { name: 'TPU', g: 0 }] } }),
		job({ id: 'c', status: 'printing', material: null, gcode_filament_type: 'PETG', printer_type: 'cc1', assigned_printer_id: 'cc1' }),
		job({ id: 'd', status: 'done', material: 'PLA', printer_type: null, assigned_printer_id: 'cc2' })
	];
	const printers = { cc1: { id: 'cc1', printer_type: 'cc1' }, cc2: { id: 'cc2', printer_type: 'cc2' } };
	const ids = (project: string | null, material: string, printerId: string) =>
		queueFiltered(jobs, printers, project, material, printerId).map((j) => j.id).join('');

	it('filters by filament, printer and project', () => {
		expect([ids(null, 'PETG', ''), ids(null, 'PLA', ''), ids(null, 'TPU', ''), ids(null, '', 'cc1'), ids(null, '', 'cc2'), ids('Garmin', 'PETG', 'cc1'), ids(null, 'PLA', 'cc1')]).toEqual(['ac', 'bd', '', 'ac', 'bd', 'a', '']);
	});

	it('reads the filament from the requirement, the slice, or the file', () => {
		expect(jobMaterials(jobs[0])).toEqual(['PETG']);
		expect(jobMaterials(jobs[1])).toEqual(['PLA']);
		expect(jobMaterials(jobs[2])).toEqual(['PETG']);
	});
});

describe('the job texts', () => {
	it('says what a job needs', () => {
		const printers = { cc2: { id: 'cc2', name: 'Bench CC2', printer_type: 'cc2' } };
		expect(requirementsText(job({ id: 'a', printer_type: null }), printers)).toBe('Any printer');
		expect(requirementsText(job({ id: 'a', material: 'PETG', colour: 'Black', quantity: 3 }), printers)).toBe('CC1 · PETG · Black · ×3');
		expect(requirementsText(job({ id: 'a', printer_id: 'cc2' }), printers)).toBe('Bench CC2');
	});

	it('says what the slicer wrote', () => {
		const j = job({ id: 'a', print_info: { print_time: 3300, filament_g: 27, filament_m: 9.024, layers: 200, layer_height: 0.2, color_map: [{ name: 'PETG' }] } });
		expect(infoText(j)).toBe('55m · 27.0 g · 9.02 m · PETG · 200 layers · 0.20 mm');
		expect(infoText(job({ id: 'b', print_info: { print_time: 7500 } }))).toBe('2h 05m');
	});

	it('says who added it', () => {
		expect(addedText(job({ id: 'a', owner: 'anna', added_at: 'not a date' }))).toBe('Added by anna');
		expect(addedText(job({ id: 'a', owner: 'anna', via: 'Home dashboard', added_at: 'not a date' })))
			.toBe('Added by anna via Home dashboard');
		expect(addedText(job({ id: 'a', added_at: '' }))).toBe('');
	});
});

describe('priority and due date', () => {
	it('folds any number into the four levels', () => {
		expect([5, 2, 1, 0, -1, -7, NaN].map(priorityLevel)).toEqual([2, 2, 1, 0, -1, -1, 0]);
	});

	it('turns a time into the input and back', () => {
		const sec = Math.round(new Date(2026, 11, 8, 14, 30).getTime() / 1000);
		expect(timeToInput(sec)).toBe('2026-12-08T14:30');
		expect(timeFromInput('2026-12-08T14:30')).toBe(sec);
		expect(timeToInput(null)).toBe('');
		expect(timeFromInput('')).toBeNull();
	});
});

describe('who may write a job note', () => {
	const mine = job({ id: 'a', owner: 'anna' });
	it('lets everybody when login is off', () => expect(canWriteNote(mine, null, [])).toBe(true));
	it('lets the owner with job.cancel_own', () => expect(canWriteNote(mine, 'anna', ['job.cancel_own'])).toBe(true));
	it('not someone else with job.cancel_own', () => expect(canWriteNote(mine, 'bob', ['job.cancel_own'])).toBe(false));
	it('lets queue.manage', () => expect(canWriteNote(mine, 'bob', ['queue.manage'])).toBe(true));
});

describe('when the labels follow the print', () => {
	it('is true once the job is linked to its print', () =>
		expect(labelsFollowPrint(job({ id: 'a', status: 'done', history_id: 'h1' }))).toBe(true));
	it('is true from the start event, before the row exists', () =>
		expect(labelsFollowPrint(job({ id: 'a', status: 'printing', print_id: 'p9' }))).toBe(true));
	it('stays with the job until the printer reports the start', () => {
		expect(labelsFollowPrint(job({ id: 'q', status: 'queued' }))).toBe(false);
		expect(labelsFollowPrint(job({ id: 'p', status: 'printing' }))).toBe(false);
		expect(labelsFollowPrint(job({ id: 'c', status: 'cancelled' }))).toBe(false);
	});
});

describe('who may edit a card’s labels', () => {
	const printing = job({ id: 'p', status: 'printing', assigned_printer_id: 'p1', print_id: 'x1' });
	const queued = job({ id: 'q', status: 'queued', owner: 'anna' });
	it('lets history.edit once the print owns the labels, even if not the owner', () =>
		expect(canEditLabels(printing, 'bob', ['history.edit'], true)).toBe(true));
	it('refuses a user without history.edit', () =>
		expect(canEditLabels(printing, 'bob', ['view'], true)).toBe(false));
	it('refuses when the printer is hidden from them', () =>
		expect(canEditLabels(printing, 'bob', ['history.edit'], false)).toBe(false));
	it('keeps the queue’s own rule before the print starts', () => {
		expect(canEditLabels(queued, 'anna', ['job.cancel_own'], true)).toBe(true);
		expect(canEditLabels(queued, 'bob', ['history.edit'], true)).toBe(false);
	});
});

describe('which printer a linked job shows for', () => {
	const printers = { cc1: { id: 'cc1' } };
	it('lets a job that has not started yet', () =>
		expect(linkedPrinterVisible(job({ id: 'q' }), printers)).toBe(true));
	it('checks the printer of a printing or finished print', () =>
		expect(linkedPrinterVisible(job({ id: 'p', status: 'printing', assigned_printer_id: 'cc1' }), printers)).toBe(true));
	it('treats a linked job with no printer — a cancel — as unknown', () =>
		expect(linkedPrinterVisible(job({ id: 'c', status: 'cancelled', history_id: 'h1' }), printers)).toBe(false));
	it('treats a printer this user cannot see as unknown', () =>
		expect(linkedPrinterVisible(job({ id: 'd', status: 'done', history_id: 'h2', assigned_printer_id: 'gone' }), printers)).toBe(false));
});

describe('the list and the board', () => {
	const jobs = [
		job({ id: 'p', status: 'printing', assigned_printer_id: 'cc1' }),
		job({ id: 'r', status: 'assigned', assigned_printer_id: 'cc1' }),
		job({ id: 'q', status: 'queued' }),
		job({ id: 'i', status: 'queued', inbox: true }),
		job({ id: 'd', status: 'done' }),
		job({ id: 'ok', status: 'done', result: 'ok' }),
		job({ id: 'x', status: 'cancelled' })
	];
	const ids = (list: QueueJob[]) => list.map((j) => j.id).join(',');

	it('splits the list into inbox, printing, in queue and finished', () => {
		const s = listSections(jobs);
		expect([ids(s.inbox), ids(s.printing), ids(s.active), ids(s.finished)]).toEqual(['i', 'p', 'r,q', 'd,ok,x']);
	});

	it('puts a printed job without a verdict in Check it, and the ready one first in Waiting', () => {
		const b = boardColumns([job({ id: 'q2', status: 'queued' }), ...jobs]);
		expect([ids(b.inbox), ids(b.waiting), ids(b.check), ids(b.finished)]).toEqual(['i', 'r,q2,q', 'd', 'ok,x']);
	});

	it('splits the projects into active ones and those that are all done', () => {
		const list = [
			job({ id: 'a', project: 'Garden', status: 'done' }),
			job({ id: 'b', project: 'Garden', status: 'queued' }),
			job({ id: 'c', project: 'Calibration', status: 'done' }),
			job({ id: 'd', project: 'Calibration', status: 'cancelled' }),
			job({ id: 'e', project: 'Inbox', status: 'queued', inbox: true }),
			job({ id: 'f', project: 'Old', status: 'error' })
		];
		const p = projectsByState(list);
		expect(p.active.sort()).toEqual(['Garden', 'Inbox']);
		expect(p.done.sort()).toEqual(['Calibration', 'Old']);
	});

	it('lists the projects, most used first', () => {
		const list = [job({ id: 'a', project: 'B' }), job({ id: 'b', project: 'A' }), job({ id: 'c', project: 'B' })];
		expect(queueProjects(list)).toEqual(['B', 'A']);
	});
});

describe('project colours and times', () => {
	it('gives a project one of the five chart colours, the same every time', () => {
		const c = projectChart('Drawer inserts');
		expect(c).toBeGreaterThanOrEqual(1);
		expect(c).toBeLessThanOrEqual(8);
		expect(projectChart('drawer inserts')).toBe(c);
		expect(new Set(['A', 'B', 'C', 'Garden', 'Calibration', 'Drawer inserts'].map(projectChart)).size).toBeGreaterThan(1);
	});

	it('gives every project in use its own colour, up to eight', () => {
		const names = ['Drawer inserts', 'Calibration', 'Garden', 'A', 'B', 'C', 'D', 'E'];
		const c = projectColours(names);
		expect(new Set(names.map((n) => c[n])).size).toBe(8);
		for (const n of names) expect(c[n]).toBeGreaterThanOrEqual(1), expect(c[n]).toBeLessThanOrEqual(8);
	});

	it('keeps a project on its own colour when another project comes or goes', () => {
		const before = projectColours(['Garden', 'Calibration']);
		const after = projectColours(['Garden', 'Calibration', 'Zebra']);
		expect(after.Garden).toBe(before.Garden);
		expect(after.Calibration).toBe(before.Calibration);
	});

	it('says when it is done, like formatFinishAt()', () => {
		const now = new Date(2026, 11, 8, 10, 0).getTime();
		expect(finishAt(new Date(2026, 11, 8, 14, 30).getTime(), now)).toBe('Done ~14:30');
		expect(finishAt(new Date(2026, 11, 9, 2, 10).getTime(), now)).toBe('Done tomorrow 02:10');
		expect(finishAt(now - 1000, now)).toBe('Done ~10:01');
	});

	it('sums the queue time like formatTime()', () => {
		expect(queueLength(14700)).toBe('4h 05m');
		expect(queueLength(3120)).toBe('52:00');
		expect(queueLength(0)).toBe('--:--');
	});
});

describe('readyPrinterFor', () => {
	const ready = job({ id: 'r', status: 'assigned', assigned_printer_id: 'cc1' });

	it("uses the server's free printer while a job is still ready there", () => {
		expect(readyPrinterFor(job({ id: 'b', ready_on: 'cc1' }), [ready])).toBe('cc1');
	});
	it('is null without a ready_on, or when that printer has no job ready any more', () => {
		expect(readyPrinterFor(job({ id: 'b' }), [ready])).toBeNull();
		expect(readyPrinterFor(job({ id: 'b', ready_on: 'cc1' }), [job({ id: 'p', status: 'printing', assigned_printer_id: 'cc1' })])).toBeNull();
	});
	it('is null for a job that is not waiting', () => {
		expect(readyPrinterFor({ ...ready, ready_on: 'cc1' }, [ready])).toBeNull();
	});
});


describe('queue job time bounds (#327)', () => {
	const at = (h: number, m: number, dayOffset = 0) => new Date(2026, 11, 16 + dayOffset, h, m, 0, 0).getTime() / 1000;
	const now = at(14, 0);
	const clock = (s: number) => new Date(s * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
	const printers = { cc1: { id: 'cc1', printer_type: 'cc1', warmup: { any: 300, finish_in_s: null } } };
	const timed = (over: Partial<QueueJob> = {}) => job({ id: 'a', print_info: { print_time: 3600 }, ...over });

	it('holds a job until not_before, and after that shows when it starts', () => {
		const j = timed({ not_before: at(16, 30) });
		expect(jobTimeText(j, printers, now)).toEqual({ text: `Starts ${clock(at(16, 30))}`, late: false });
		expect(jobTimeText(timed({ not_before: at(16, 30, 1) }), printers, now)).toEqual({
			text: `Starts tomorrow ${clock(at(16, 30, 1))}`, late: false
		});
	});

	it('works finish_by back through the print and the printer warm-up, in the planned-start wording', () => {
		const finish = at(16, 0);
		const j = timed({ finish_by: finish });
		const start = finish - 3600 - 300;
		expect(jobStartAfter(j, printers.cc1)).toBe(start);
		expect(jobTimeText(j, printers, now)).toEqual({
			text: `Starts ${clock(start)} · done ~${clock(finish)}`, late: false
		});
		expect(jobTimeText(j, printers, start + 1)).toEqual({
			text: `Late · Starts ${clock(start)} · done ~${clock(finish)}`, late: true
		});
	});

	it('takes the later of both bounds and counts every copy', () => {
		const finish = at(16, 0);
		const j = timed({ finish_by: finish, quantity: 2 });
		expect(jobSeconds(j, printers.cc1)).toBe(2 * (3600 + 300));
		expect(jobStartAfter(j, printers.cc1)).toBe(finish - 2 * 3900);
		const both = timed({ not_before: at(15, 0), finish_by: finish });
		expect(jobStartAfter(both, printers.cc1)).toBe(at(15, 0));
		expect(timeBoundsText(at(15, 0), finish, now)).toBe(`Starts ${clock(at(15, 0))} · done ~${clock(finish)}`);
	});

	it('counts the printer’s usual overrun, like the planned-start dialog', () => {
		const finish = at(16, 0);
		const running = { cc1: { ...printers.cc1, warmup: { any: 300, finish_in_s: null, overrun_pct: 10 } } };
		const j = timed({ finish_by: finish });
		// 1 h + 10 % = 66 min, plus 5 min getting ready.
		expect(jobSeconds(j, running.cc1)).toBe(3960 + 300);
		expect(jobStartAfter(j, running.cc1)).toBe(finish - 4260);
		expect(jobTimeText(j, running, now)).toEqual({
			text: `Starts ${clock(finish - 4260)} · done ~${clock(finish)}`, late: false
		});
		// A printer that usually finishes early adds nothing.
		const fast = { cc1: { ...printers.cc1, warmup: { any: 300, finish_in_s: null, overrun_pct: -8 } } };
		expect(jobSeconds(j, fast.cc1)).toBe(3900);
	});

	it('marks a job late only while it is still queued after its latest start', () => {
		const finish = at(16, 0);
		const start = finish - 3600 - 300;
		const queued = timed({ finish_by: finish });
		expect(jobTimeText(queued, printers, start + 1)?.late).toBe(true);
		const assigned = timed({ finish_by: finish, status: 'assigned', assigned_printer_id: 'cc1' });
		expect(jobTimeText(assigned, printers, start + 1)).toEqual({
			text: `Starts ${clock(start)} · done ~${clock(finish)}`, late: false
		});
	});

	it('shows the chosen bounds in the add-to-queue dialog without a file estimate', () => {
		expect(timeBoundsText(at(5, 42, 1), null, now)).toBe(`Starts tomorrow ${clock(at(5, 42, 1))}`);
		expect(timeBoundsText(null, at(16, 0), now)).toBe(`done ~${clock(at(16, 0))}`);
		expect(timeBoundsText(null, null, now)).toBeNull();
	});

	it('delays the queue schedule until not_before or the latest finish_by start', () => {
		const nowMs = 2_000_000_000_000;
		const nowS = nowMs / 1000;
		const held = timed({ not_before: nowS + 100 });
		const r = queueSchedule([held], printers, nowMs);
		expect(r.jobs.a.end).toBe((nowS + 100 + 3600 + 300) * 1000);

		const finish = nowS + 5000;
		const by = timed({ finish_by: finish });
		const r2 = queueSchedule([by], printers, nowMs);
		expect(r2.jobs.a.end).toBe(finish * 1000);
	});

	it('uses the same duration helper with overrun and a clamped quantity', () => {
		const nowMs = 2_000_000_000_000;
		const nowS = nowMs / 1000;
		const running = { cc1: { ...printers.cc1, warmup: { any: 100, finish_in_s: null, overrun_pct: 10 } } };
		const j = timed({ id: 'a', quantity: 0, not_before: nowS + 100 });
		// quantity 0 is treated as one copy: 3600 s + 10 % = 3960 s, plus 100 s warm-up.
		const r = queueSchedule([j], running, nowMs);
		expect(r.jobs.a.end).toBe((nowS + 100 + 3960 + 100) * 1000);
	});
});
