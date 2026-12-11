import { describe, expect, it } from 'vitest';
import type { PrintRequest, QueueJob } from './types';
import { askBody, askProblem, requestBoard, formStartsOpen, inboxCount, inboxRequests, inboxWhat, linkableJobs, requestActions, requestDates, requestHost, requestSteps, requestsBadge, requestWho } from './requests';

const req = (over: Partial<PrintRequest> & { id: string }): PrintRequest => ({ title: 'A thing', stage: 'new', created_at: '2026-12-08T09:00:00', quantity: 1, files: [], ...over });
const job = (id: string, status: string, over: Partial<QueueJob> = {}): QueueJob => ({ id, status, filename: `${id}.gcode`, ...over });

describe('print requests in the queue Inbox', () => {
	const list = [req({ id: 'a' }), req({ id: 'b', stage: 'approved' }), req({ id: 'c', stage: 'queued' }), req({ id: 'd', stage: 'declined' })];

	it('shows the new and approved ones to whoever handles requests', () => {
		expect(inboxRequests(list, true).map((r) => r.id)).toEqual(['a', 'b']);
		expect(inboxRequests(list, false)).toEqual([]);
	});

	it('counts requests and slicer files together, as the Inbox lists them', () => {
		expect(inboxCount(2, list, true)).toBe(4);
		expect(inboxCount(0, list, true)).toBe(2);
		expect(inboxCount(1, list, false)).toBe(1);
	});

	it('offers only jobs still to print that no request has yet', () => {
		const jobs = [job('q', 'queued'), job('p', 'printing'), job('x', 'done'), job('linked', 'queued'), job('again', 'queued', { run_of: 'q' })];
		expect(linkableJobs([req({ id: 'r', job_id: 'linked' })], jobs).map((j) => j.id)).toEqual(['q', 'p']);
	});

	it('says what the Inbox holds', () => {
		expect(inboxWhat(1, 1)).toBe('requests to decide on, and files from a slicer to sort');
		expect(inboxWhat(0, 2)).toBe('requests to decide on, then give them their g-code');
		expect(inboxWhat(3, 0)).toBe("sent from a slicer, sort before it's queued");
	});
});

describe('the texts on a request', () => {
	it('names who asked', () => {
		expect(requestWho(req({ id: 'a', owner: 'anna' }))).toBe('anna');
		expect(requestWho(req({ id: 'a', name: 'Bob' }))).toBe('Bob (outside)');
		expect(requestWho(req({ id: 'a' }))).toBe('someone');
	});

	it('shows a link by its host', () => {
		expect(requestHost('https://www.printables.com/model/1')).toBe('printables.com');
		expect(requestHost('not a url')).toBe('not a url');
	});

	it('says when it is needed, and whether that is late', () => {
		const now = new Date(2026, 11, 8, 12).getTime();
		const tomorrow = Math.round(new Date(2026, 11, 9, 12).getTime() / 1000);
		const yesterday = Math.round(new Date(2026, 11, 7, 12).getTime() / 1000);
		expect(requestDates(req({ id: 'a', needed_by: tomorrow }), now)[0].late).toBe(false);
		expect(requestDates(req({ id: 'a', needed_by: yesterday }), now)[0].late).toBe(true);
		expect(requestDates(req({ id: 'a', stage: 'done', needed_by: yesterday }), now)[0].late).toBe(false);
		const queued = requestDates(req({ id: 'a', stage: 'queued', estimate: { start: null, end: null } }), now);
		expect(queued[0].text).toBe('No time estimate yet');
	});
});

describe('where a request is on its way', () => {
	it('marks the stages it has passed, the one it is at and those still to come', () => {
		expect(requestSteps('queued')).toEqual([
			{ label: 'New', at: 'past' },
			{ label: 'Approved', at: 'past' },
			{ label: 'In queue', at: 'now' },
			{ label: 'Printing', at: 'next' },
			{ label: 'Done', at: 'next' }
		]);
		expect(requestSteps('new')[0]).toEqual({ label: 'New', at: 'now' });
		expect(requestSteps('done').map((s) => s.at)).toEqual(['past', 'past', 'past', 'past', 'now']);
	});

	it('shows a declined request as declined only', () => {
		expect(requestSteps('declined')).toEqual([{ label: 'Declined', at: 'declined' }]);
	});
});

describe('what can be done with a request', () => {
	const acts = (stage: string, view: 'mine' | 'list' | 'board') => requestActions(req({ id: 'a', stage }), view);

	it('lets whoever asked withdraw it while it is new, and remove it once declined', () => {
		expect(acts('new', 'mine')).toEqual(['withdraw']);
		expect(acts('approved', 'mine')).toEqual([]);
		expect(acts('printing', 'mine')).toEqual([]);
		expect(acts('declined', 'mine')).toEqual(['remove']);
	});

	it('sends new and approved ones to the Inbox when the queue is on', () => {
		expect(acts('new', 'list')).toEqual(['inbox', 'delete']);
		expect(acts('approved', 'list')).toEqual(['inbox', 'done', 'delete']);
		expect(acts('queued', 'list')).toEqual(['unlink']);
		expect(acts('printing', 'list')).toEqual(['unlink']);
		expect(acts('done', 'list')).toEqual(['reopen', 'delete']);
		expect(acts('declined', 'list')).toEqual(['reopen', 'delete']);
	});

	it('approves and declines on the board when the queue is off', () => {
		expect(acts('new', 'board')).toEqual(['approve', 'decline', 'delete']);
		expect(acts('approved', 'board')).toEqual(['done', 'decline', 'delete']);
		expect(acts('queued', 'board')).toEqual(['unlink']);
		expect(acts('done', 'board')).toEqual(['reopen', 'delete']);
	});
});

describe('the board, when the queue is off', () => {
	it('has a column per stage, in order, with the count of each', () => {
		const cols = requestBoard([req({ id: 'a' }), req({ id: 'b', stage: 'printing' }), req({ id: 'c' })]);
		expect(cols.map((c) => c.label)).toEqual(['New', 'Approved', 'In queue', 'Printing', 'Done', 'Declined']);
		expect(cols[0]).toMatchObject({ count: 2, older: 0 });
		expect(cols[0].cards.map((r) => r.id)).toEqual(['a', 'c']);
		expect(cols[3].count).toBe(1);
	});

	it('shows the 12 newest done and declined ones, and how many older', () => {
		const done = Array.from({ length: 15 }, (_, i) => req({ id: `d${i}`, stage: 'done' }));
		const col = requestBoard(done)[4];
		expect(col.count).toBe(15);
		expect(col.cards.map((r) => r.id)).toEqual(done.slice(0, 12).map((r) => r.id));
		expect(col.older).toBe(3);
	});

	it('keeps every new one, however many', () => {
		const many = Array.from({ length: 20 }, (_, i) => req({ id: `n${i}` }));
		expect(requestBoard(many)[0].cards).toHaveLength(20);
	});
});

describe('asking for a print', () => {
	const form = { title: '  Dragon ', link: ' https://example.com/m/1 ', colour: 'Red', material: '', quantity: '', neededBy: '', note: ' big ', notify: true };

	it('sends the fields trimmed, and one when no number is given', () => {
		expect(askBody(form)).toEqual({ title: 'Dragon', link: 'https://example.com/m/1', colour: 'Red', material: '', quantity: 1, note: 'big', notify: true, needed_by: null });
		expect(askBody({ ...form, quantity: '4' }).quantity).toBe(4);
	});

	it('takes "needed by" as the end of that day where the asker is', () => {
		const endOfDay = Math.round(new Date(2026, 11, 12, 23, 59).getTime() / 1000);
		expect(askBody({ ...form, neededBy: '2026-12-12' }).needed_by).toBe(endOfDay);
	});

	it('refuses a request that does not say what it is for', () => {
		expect(askProblem({ ...form, title: '   ' })).toBe("Say what you'd like first.");
		expect(askProblem(form)).toBeNull();
	});
});

describe('the Requests page as a whole', () => {
	const list = [req({ id: 'a' }), req({ id: 'b' }), req({ id: 'c', stage: 'approved' })];

	it('counts the new requests in the menu for whoever handles them, and nothing for the others', () => {
		expect(requestsBadge(list, true)).toBe(2);
		expect(requestsBadge(list, false)).toBe(0);
	});

	it('opens the form for someone who has not asked for anything yet', () => {
		expect(formStartsOpen(false, 0)).toBe(true);
		expect(formStartsOpen(false, 3)).toBe(false);
		expect(formStartsOpen(true, 0)).toBe(false);
	});
});
