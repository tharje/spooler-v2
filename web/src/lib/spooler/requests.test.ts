import { describe, expect, it } from 'vitest';
import type { PrintRequest, QueueJob } from './types';
import { inboxRequests, inboxWhat, linkableJobs, requestDates, requestHost, requestWho } from './requests';

const req = (over: Partial<PrintRequest> & { id: string }): PrintRequest => ({ title: 'A thing', stage: 'new', created_at: '2026-12-08T09:00:00', quantity: 1, files: [], ...over });
const job = (id: string, status: string, over: Partial<QueueJob> = {}): QueueJob => ({ id, status, filename: `${id}.gcode`, ...over });

describe('print requests in the queue Inbox', () => {
	const list = [req({ id: 'a' }), req({ id: 'b', stage: 'approved' }), req({ id: 'c', stage: 'queued' }), req({ id: 'd', stage: 'declined' })];

	it('shows the new and approved ones to whoever handles requests', () => {
		expect(inboxRequests(list, true).map((r) => r.id)).toEqual(['a', 'b']);
		expect(inboxRequests(list, false)).toEqual([]);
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
