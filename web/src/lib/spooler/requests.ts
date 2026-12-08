// Print requests as the queue's Inbox shows them, like public/app-requests.js:
// whoever handles requests meets the new and approved ones there, beside the
// files sent from a slicer. Pure, so it is tested on its own.
import type { PrintRequest, QueueJob } from './types';

export const IMAGE = /\.(png|jpe?g|webp)$/i;

/** The new and approved requests, for whoever may handle them (/api/requests says "manage"). */
export const inboxRequests = (reqs: PrintRequest[], manage: boolean) => (manage ? reqs.filter((r) => r.stage === 'new' || r.stage === 'approved') : []);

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
