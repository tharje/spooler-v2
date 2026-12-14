// Print requests as the queue's Inbox shows them, like the previous interface:
// whoever handles requests meets the new and approved ones there, beside the
// files sent from a slicer. Pure, so it is tested on its own.
import type { PrintRequest, QueueJob } from './types';

export const IMAGE = /\.(png|jpe?g|webp)$/i;

/** The new and approved requests, for whoever may handle them (/api/requests says "manage"). */
export const inboxRequests = (reqs: PrintRequest[], manage: boolean) => (manage ? reqs.filter((r) => r.stage === 'new' || r.stage === 'approved') : []);

/** What the Inbox holds in all: requests to decide on plus slicer files to sort. */
export const inboxCount = (files: number, reqs: PrintRequest[], manage: boolean) => files + inboxRequests(reqs, manage).length;

/** Queue jobs a request can be linked to: still to print, not a re-run, not linked yet. */
export function linkableJobs(reqs: PrintRequest[], jobs: QueueJob[]): QueueJob[] {
	const linked = new Set(reqs.map((r) => r.job_id).filter(Boolean));
	return jobs.filter((j) => !j.run_of && !linked.has(j.id) && ['queued', 'assigned', 'printing'].includes(j.status));
}

/** What the Inbox holds, for its heading. */
export function inboxWhat(files: number, reqs: number): string {
	if (reqs && files) return 'requests to decide on, and files from a slicer to sort';
	return reqs ? 'requests to decide on, then give them their g-code' : "sent from a slicer, sort before it's queued";
}

/** Who asked: a Spooler user, or a name given on the request page outside. */
export const requestWho = (r: PrintRequest) => r.owner || (r.name ? `${r.name} (outside)` : 'someone');

export function requestHost(link: string): string {
	try {
		return new URL(link).hostname.replace(/^www\./, '');
	} catch {
		return link;
	}
}

export function requestWhen(iso: string): string {
	const d = new Date(iso);
	return isNaN(d.getTime()) ? '' : d.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
}

const day = (sec: number, withTime: boolean) =>
	new Date(sec * 1000).toLocaleString([], withTime ? { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' } : { weekday: 'short', day: 'numeric', month: 'short' });

/** When it's needed, and when the queue's schedule says it will be printed. */
export function requestDates(r: PrintRequest, now = Date.now()): { text: string; late: boolean }[] {
	const out: { text: string; late: boolean }[] = [];
	const e = r.estimate;
	if (r.stage === 'printing' && e?.end) out.push({ text: `Printing, done about ${day(e.end, true)}`, late: false });
	else if (r.stage === 'queued' && e) {
		const text = e.start && e.end ? `Should be printed ${day(e.start, true)}, done about ${day(e.end, true)}` : e.start ? `Should start about ${day(e.start, true)}` : 'No time estimate yet';
		out.push({ text, late: false });
	}
	if (r.needed_by) {
		const late = !['done', 'declined'].includes(r.stage) && (e?.end ? e.end > r.needed_by : r.needed_by * 1000 < now);
		out.push({ text: `Needed by ${day(r.needed_by, false)}`, late });
	}
	return out;
}

export type Step = { label: string; at: 'past' | 'now' | 'next' | 'declined' };

const STAGES: [string, string][] = [
	['new', 'New'],
	['approved', 'Approved'],
	['queued', 'In queue'],
	['printing', 'Printing'],
	['done', 'Done']
];

/** Where a request is on its way to done: the stages passed, the one it is at, those still to come. */
export function requestSteps(stage: string): Step[] {
	if (stage === 'declined') return [{ label: 'Declined', at: 'declined' }];
	const now = STAGES.findIndex(([key]) => key === stage);
	return STAGES.map(([, label], i) => ({ label, at: i < now ? 'past' : i === now ? 'now' : 'next' }));
}

export type RequestAction = 'withdraw' | 'remove' | 'inbox' | 'approve' | 'decline' | 'done' | 'unlink' | 'reopen' | 'delete';

/**
 * The buttons a request gets, like the previous interface. "mine" is whoever
 * asked; "list" is whoever handles requests while the queue is on (new and
 * approved ones are handled in its Inbox); "board" is the same while the
 * queue is off, so approving and declining happen here.
 */
export function requestActions(r: PrintRequest, view: 'mine' | 'list' | 'board'): RequestAction[] {
	const s = r.stage;
	if (view === 'mine') return s === 'new' ? ['withdraw'] : s === 'declined' ? ['remove'] : [];
	const out: RequestAction[] = [];
	if (view === 'list' && (s === 'new' || s === 'approved')) out.push('inbox');
	if (view === 'board' && s === 'new') out.push('approve', 'decline');
	if (s === 'approved') out.push('done');
	if (view === 'board' && s === 'approved') out.push('decline');
	if (s === 'queued' || s === 'printing') out.push('unlink');
	if (s === 'done' || s === 'declined') out.push('reopen');
	if (s !== 'queued' && s !== 'printing') out.push('delete');
	return out;
}

// Done and declined cards pile up; the board shows the newest few.
const BOARD_TAIL = 12;

export type BoardColumn = { stage: string; label: string; count: number; cards: PrintRequest[]; older: number };

/** The board's columns, one per stage; the list comes newest first from /api/requests. */
export function requestBoard(reqs: PrintRequest[]): BoardColumn[] {
	return [...STAGES, ['declined', 'Declined']].map(([stage, label]) => {
		const all = reqs.filter((r) => r.stage === stage);
		const cards = stage === 'done' || stage === 'declined' ? all.slice(0, BOARD_TAIL) : all;
		return { stage, label, count: all.length, cards, older: all.length - cards.length };
	});
}

/** The "Ask for a print" form as typed. */
export type AskForm = { title: string; link: string; colour: string; material: string; quantity: string; neededBy: string; note: string; notify: boolean };

/** Why the form can't be sent yet, or null. */
export const askProblem = (f: AskForm) => (f.title.trim() ? null : "Say what you'd like first.");

/** What POST /api/requests gets. "Needed by" a day is the end of it, here, not where the server is. */
export function askBody(f: AskForm) {
	return {
		title: f.title.trim(),
		link: f.link.trim(),
		colour: f.colour.trim(),
		material: f.material.trim(),
		quantity: Number(f.quantity) || 1,
		note: f.note.trim(),
		notify: f.notify,
		needed_by: f.neededBy ? Math.round(new Date(`${f.neededBy}T23:59`).getTime() / 1000) : null
	};
}

/** The number on the menu: new requests, for whoever handles them. */
export const requestsBadge = (reqs: PrintRequest[], manage: boolean) => (manage ? reqs.filter((r) => r.stage === 'new').length : 0);

/** The form starts open for someone who hasn't asked for anything yet, closed otherwise. */
export const formStartsOpen = (manage: boolean, count: number) => !manage && count === 0;
