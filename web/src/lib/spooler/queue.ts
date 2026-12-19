// The queue page's logic, as the previous interface had it: the schedule, the
// filters, the texts on a job card, and how jobs split into the list's
// sections and the board's columns. Pure, so it is tested on its own.
import type { QueueJob, QueueTool } from './types';
import { formatClock, printTime } from './planned';

/** Only what the queue reads from a printer. */
export type QueuePrinter = {
	id: string;
	name?: string;
	printer_type?: string;
	state?: string;
	connected?: boolean;
	time_remaining?: number;
	/** How long it takes to get ready before its own clock starts (#315), and
	 *  how far its prints usually run over the slicer's estimate (#308). */
	warmup?: { any: number | null; finish_in_s: number | null; overrun_pct?: number | null } | null;
};
type Printers = Record<string, QueuePrinter>;

export const STATUS_LABEL: Record<string, string> = {
	queued: 'In queue',
	assigned: 'Ready',
	printing: 'Printing',
	done: 'Done',
	error: 'Error',
	stopped: 'Stopped',
	cancelled: 'Cancelled'
};
export const FINISHED = ['done', 'error', 'stopped', 'cancelled'];
export const isWaiting = (j: QueueJob) => j.status === 'queued' || j.status === 'assigned';

// ── Priority and due date ────────────────────────────────────────────────────

/** How urgent a job is; higher goes sooner. Normal (0) shows no badge. */
export const PRIORITIES: [number, string][] = [
	[2, 'Urgent'],
	[1, 'High'],
	[0, 'Normal'],
	[-1, 'Low']
];
export function priorityLevel(n: unknown): number {
	const v = Number(n) || 0;
	return v >= 2 ? 2 : v <= -1 ? -1 : v;
}
export function priorityLabel(j: QueueJob): string | null {
	const lvl = priorityLevel(j.priority);
	if (!lvl || !isWaiting(j)) return null;
	return PRIORITIES.find(([v]) => v === lvl)![1];
}

/** Times are epoch seconds on the server, "YYYY-MM-DDTHH:MM" local time in an input. */
export function timeToInput(sec: number | null | undefined): string {
	if (!sec) return '';
	const d = new Date(sec * 1000);
	const p = (n: number) => String(n).padStart(2, '0');
	return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
export function timeFromInput(v: string): number | null {
	const t = v ? new Date(v).getTime() : NaN;
	return isNaN(t) ? null : Math.round(t / 1000);
}
/** How long this printer takes to get ready, or 0 before it learned one. */
export function warmupSeconds(p?: QueuePrinter | null): number {
	return Math.max(0, p?.warmup?.any ?? 0);
}

/** How long this job occupies its printer: every copy's slicer estimate plus
 *  the printer's usual overrun (#308) and learned warm-up (#315, #327). */
export function jobSeconds(j: QueueJob, p?: QueuePrinter | null): number {
	const print = j.print_info?.print_time || 0;
	const takes = print ? printTime(print, p?.warmup?.overrun_pct) : 0;
	return (takes + warmupSeconds(p)) * Math.max(1, j.quantity || 1);
}

/** Earliest epoch the queue may hand this job to this printer: not_before, or
 *  finish_by less the print time and learned warm-up; with both, the later. */
export function jobStartAfter(j: QueueJob, p?: QueuePrinter | null): number | null {
	const bounds: number[] = [];
	if (j.not_before != null) bounds.push(j.not_before);
	if (j.finish_by != null) bounds.push(j.finish_by - jobSeconds(j, p));
	return bounds.length ? Math.max(...bounds) : null;
}

function printerForJob(j: QueueJob, printers: Printers): QueuePrinter | undefined {
	if (j.assigned_printer_id) return printers[j.assigned_printer_id];
	if (j.printer_id) return printers[j.printer_id];
	const fits = Object.values(printers).filter((p) => !j.printer_type || p.printer_type === j.printer_type);
	return fits.sort((a, b) => warmupSeconds(a) - warmupSeconds(b))[0];
}

/** Selected clock bounds, in the planned-start wording: "Starts 05:42 · done ~16:00". */
export function timeBoundsText(notBefore?: number | null, finishBy?: number | null, now = Date.now() / 1000): string | null {
	const bits: string[] = [];
	if (notBefore != null) bits.push(`Starts ${formatClock(notBefore, now)}`);
	if (finishBy != null) bits.push(`done ~${formatClock(finishBy, now)}`);
	return bits.length ? bits.join(' · ') : null;
}

/** The queue card's time line for not_before/finish_by (#327), in the same
 *  wording as the planned-start line; "Late · …" once a waiting job's latest
 *  start for finish_by has passed. */
export function jobTimeText(j: QueueJob, printers: Printers, now = Date.now() / 1000): { text: string; late: boolean } | null {
	if (j.not_before == null && j.finish_by == null) return null;
	const p = printerForJob(j, printers);
	const start = jobStartAfter(j, p);
	const bits: string[] = [];
	if (start != null) bits.push(`Starts ${formatClock(start, now)}`);
	if (j.finish_by != null) bits.push(`done ~${formatClock(j.finish_by, now)}`);
	const late = j.finish_by != null && j.status === 'queued' && start != null && now > start;
	return { text: `${late ? 'Late · ' : ''}${bits.join(' · ')}`, late };
}

/** "Due Tue 8 Dec, 14:30", and whether it is late. */
export function dueText(j: QueueJob, now = Date.now()): { text: string; late: boolean } | null {
	if (!j.due) return null;
	const d = new Date(j.due * 1000);
	const when = d.toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
	const late = ['queued', 'assigned', 'printing'].includes(j.status) && d.getTime() < now;
	return { text: `${late ? 'Late · ' : ''}Due ${when}`, late };
}

// ── The schedule ─────────────────────────────────────────────────────────────

export type Schedule = {
	jobs: Record<string, { printer: string; end: number | null }>;
	printers: Record<string, { count: number; secs: number; end: number; unsure: boolean }>;
};
const BUSY = ['preparing', 'printing', 'pausing', 'paused', 'stopping'];

/** When each job still in the queue should be done, if the printers work
 *  through it in order with no time between prints but each one's warm-up. A busy printer is free
 *  when its print is; a job several printers could take goes to the one free
 *  first; offline printers take nothing. Times in ms. A job with no print
 *  time has no end, and every job after it on that printer is unsure. */
export function queueSchedule(jobs: QueueJob[], printers: Printers, now: number): Schedule {
	const free: Record<string, number> = {};
	const out: Schedule = { jobs: {}, printers: {} };
	for (const p of Object.values(printers)) {
		if (p.connected === false || p.state === 'offline') continue;
		// Still getting ready: the rest of that and the whole print (#315).
		const left = BUSY.includes(p.state ?? '') ? (p.warmup?.finish_in_s ?? p.time_remaining ?? 0) : 0;
		free[p.id] = now + left * 1000;
		out.printers[p.id] = { count: 0, secs: 0, end: free[p.id], unsure: false };
	}
	for (const j of jobs) {
		const pid = j.assigned_printer_id;
		if (j.status === 'printing' && pid && free[pid] != null) out.jobs[j.id] = { printer: pid, end: free[pid] };
	}
	for (const j of jobs) {
		if (!isWaiting(j) || j.inbox) continue; // the inbox isn't in line yet
		const ids =
			j.status === 'assigned'
				? [j.assigned_printer_id ?? '']
				: Object.keys(free).filter((id) => (!j.printer_id || id === j.printer_id) && (!j.printer_type || printers[id]?.printer_type === j.printer_type));
		const usable = ids.filter((id) => free[id] != null);
		if (!usable.length) continue;
		const begin = (id: string) => Math.max(free[id], (jobStartAfter(j, printers[id]) ?? -Infinity) * 1000);
		const pid = usable.reduce((a, b) => (begin(b) < begin(a) ? b : a));
		// Each copy also waits for the printer to get ready; which levelling a later
		// start will ask for is not known yet, so all its prints count (#315).
		const print = j.print_info?.print_time || 0;
		const secs = print ? jobSeconds(j, printers[pid]) : 0;
		const sum = out.printers[pid];
		sum.count += 1;
		if (!secs) sum.unsure = true;
		sum.secs += secs;
		free[pid] = begin(pid) + secs * 1000;
		sum.end = free[pid];
		out.jobs[j.id] = { printer: pid, end: sum.unsure ? null : free[pid] };
	}
	return out;
}

// ── Filters ──────────────────────────────────────────────────────────────────

/** The filaments the slice uses: a project's filament with 0 g isn't printed. */
export const usedTools = (j: QueueJob): QueueTool[] => (j.print_info?.color_map ?? []).filter((t) => t.g == null || t.g > 0);

/** The filament types a job uses: its own requirement, else what the slicer wrote. */
export function jobMaterials(j: QueueJob): string[] {
	if (j.material) return [j.material.trim().toUpperCase()];
	const used = usedTools(j).map((t) => (t.name || '').trim().toUpperCase()).filter(Boolean);
	if (used.length) return [...new Set(used)];
	return j.gcode_filament_type ? [j.gcode_filament_type.trim().toUpperCase()] : [];
}

/** Whether a job belongs with this printer: on it, ready on it, tied to it, or
 *  still free for any printer of its type. */
export function jobForPrinter(j: QueueJob, pid: string, printers: Printers): boolean {
	if (j.assigned_printer_id) return j.assigned_printer_id === pid;
	if (j.printer_id) return j.printer_id === pid;
	if (j.status !== 'queued') return false;
	const p = printers[pid];
	return !j.printer_type || (!!p && p.printer_type === j.printer_type);
}

/** The free printer a waiting job can start on now: the server's ready_on (the
 *  same check as the start, model included), if that printer still has a job
 *  ready on it. Starting there sends the ready one back to waiting. */
export function readyPrinterFor(j: QueueJob, jobs: QueueJob[]): string | null {
	if (j.status !== 'queued' || !j.ready_on) return null;
	return jobs.some((x) => x.status === 'assigned' && x.assigned_printer_id === j.ready_on) ? j.ready_on : null;
}

export function queueFiltered(jobs: QueueJob[], printers: Printers, project: string | null, material: string, printerId: string): QueueJob[] {
	return jobs.filter(
		(j) => (!project || j.project === project) && (!material || jobMaterials(j).includes(material)) && (!printerId || jobForPrinter(j, printerId, printers))
	);
}

/** The projects in use, most used first. */
export function queueProjects(jobs: QueueJob[]): string[] {
	const count: Record<string, number> = {};
	for (const j of jobs) if (j.project) count[j.project] = (count[j.project] || 0) + 1;
	return Object.keys(count).sort((a, b) => count[b] - count[a] || a.localeCompare(b));
}

/** The projects still in play (a job waiting, in the inbox or printing), and
 *  those whose jobs are all finished, each most used first. */
export function projectsByState(jobs: QueueJob[]): { active: string[]; done: string[] } {
	const all = queueProjects(jobs);
	const live = new Set(jobs.filter((j) => j.project && !FINISHED.includes(j.status)).map((j) => j.project!));
	return { active: all.filter((p) => live.has(p)), done: all.filter((p) => !live.has(p)) };
}

// ── Texts on a job card ──────────────────────────────────────────────────────

export const printerName = (id: string | null | undefined, printers: Printers) => (id ? printers[id]?.name || id : '');

/** "CC1 · PETG · Black · ×3", or "Any printer". */
export function requirementsText(j: QueueJob, printers: Printers): string {
	const bits: string[] = [];
	if (j.printer_id) bits.push(printerName(j.printer_id, printers));
	else if (j.printer_type) bits.push(j.printer_type.toUpperCase());
	if (j.material) bits.push(j.material);
	if (j.colour) bits.push(j.colour);
	if ((j.quantity ?? 1) > 1) bits.push(`×${j.quantity}`);
	return bits.join(' · ') || 'Any printer';
}

/** What the slicer wrote: "55m · 27.0 g · 9.02 m · PETG · 200 layers · 0.20 mm". */
export function infoText(j: QueueJob): string {
	const pi = j.print_info ?? {};
	const bits: string[] = [];
	if (pi.print_time) {
		const h = Math.floor(pi.print_time / 3600);
		const m = Math.round((pi.print_time % 3600) / 60);
		bits.push(h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`);
	}
	if (pi.filament_g != null) bits.push(`${Number(pi.filament_g).toFixed(1)} g`);
	if (pi.filament_m != null) bits.push(`${Number(pi.filament_m).toFixed(2)} m`);
	const types = [...new Set(usedTools(j).map((t) => t.name).filter(Boolean))];
	if (types.length) bits.push(types.join(' + '));
	if (pi.layers) bits.push(`${pi.layers} layers`);
	if (pi.layer_height) bits.push(`${Number(pi.layer_height).toFixed(2)} mm`);
	return bits.join(' · ');
}

/** "Added by anna · 16.11.2026, 20:23". The owner is empty when login is off. */
export function addedText(j: QueueJob): string {
	const d = new Date(j.added_at ?? '');
	const when = isNaN(d.getTime()) ? '' : d.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
	if (j.owner) {
		const by = j.via ? `${j.owner} via ${j.via}` : j.owner;
		return when ? `Added by ${by} · ${when}` : `Added by ${by}`;
	}
	return when ? `Added ${when}` : '';
}

/** The job's note may be written by whoever may cancel it, or manage the queue
 *  (the server checks the same). With login off everybody may. */
export function canWriteNote(j: QueueJob, user: string | null | undefined, perms: string[]): boolean {
	if (!user) return true;
	return perms.includes('queue.manage') || perms.includes('job.cancel_any') || (perms.includes('job.cancel_own') && j.owner === user);
}

/** From the print's start its record owns the labels; before that the job does.
 *  The card then follows the print side's rule (`history.edit` and printer
 *  visibility), not its own owner/queue.manage rule. The print id arrives with
 *  `print_started`, the history id when the finished row exists. */
export function labelsFollowPrint(j: QueueJob): boolean {
	return !!j.history_id || !!j.print_id;
}

/** Who may edit a card's labels: once the print owns them, `history.edit` and a
 *  printer the user can still see (the server refuses a hidden printer's print
 *  with 404); before the start, the queue's own rule. */
export function canEditLabels(
	j: QueueJob,
	user: string | null | undefined,
	perms: string[],
	printerVisible: boolean
): boolean {
	if (labelsFollowPrint(j) || j.status === 'printing') return perms.includes('history.edit') && printerVisible;
	return canWriteNote(j, user, perms);
}

/** Whether a linked job's print can still be placed for this user. A cancel
 *  clears the job's `assigned_printer_id` while the print keeps its own, so an
 *  empty id on a linked job is unknown, not "any printer"; the server checks
 *  the print's own printer and would answer 404. */
export function linkedPrinterVisible(j: QueueJob, printers: Printers): boolean {
	if (!labelsFollowPrint(j)) return true;
	return !!j.assigned_printer_id && !!printers[j.assigned_printer_id];
}

// ── The list and the board ───────────────────────────────────────────────────

/** The list: the Inbox, what is printing, what waits (in the server's order), and what is finished. */
export function listSections(jobs: QueueJob[]) {
	return {
		inbox: jobs.filter((j) => j.status === 'queued' && j.inbox),
		printing: jobs.filter((j) => j.status === 'printing'),
		active: jobs.filter((j) => isWaiting(j) && !j.inbox),
		finished: jobs.filter((j) => FINISHED.includes(j.status))
	};
}

/** The board: Inbox → Waiting (ready on a printer first) → Printing (per printer)
 *  → Check it (printed, no verdict yet) → Finished. */
export function boardColumns(jobs: QueueJob[]) {
	return {
		inbox: jobs.filter((j) => j.status === 'queued' && j.inbox),
		waiting: [...jobs.filter((j) => j.status === 'assigned'), ...jobs.filter((j) => j.status === 'queued' && !j.inbox)],
		check: jobs.filter((j) => ['done', 'error', 'stopped'].includes(j.status) && !j.result),
		finished: jobs.filter((j) => j.status === 'cancelled' || (FINISHED.includes(j.status) && !!j.result))
	};
}

// ── Colours and times ────────────────────────────────────────────────────────

export const CHART_COLOURS = 8;

/** A project's own colour: one of the theme's chart colours (--chart-1 … 8),
 *  picked from the name, so the same project tends to look the same. */
export function projectChart(name: string): number {
	let h = 0;
	for (const ch of name.toLowerCase()) h = (h * 31 + ch.codePointAt(0)!) % 360;
	return (h % CHART_COLOURS) + 1;
}

/** The colour of each project in use, all different while there are no more
 *  projects than colours: each gets its own colour from the name, or the next
 *  free one when that is taken. Names go in alphabetical order, so a project
 *  keeps its colour when one later in the alphabet comes or goes. */
export function projectColours(names: string[]): Record<string, number> {
	const out: Record<string, number> = {};
	const taken = new Set<number>();
	for (const name of [...new Set(names)].sort((a, b) => a.localeCompare(b))) {
		let c = projectChart(name);
		for (let i = 0; i < CHART_COLOURS && taken.has(c); i++) c = (c % CHART_COLOURS) + 1;
		taken.add(c);
		out[name] = c;
	}
	return out;
}

/** "Done ~14:30", "Done tomorrow 02:10" or "Done Dec 9, 08:10" for a time in ms,
 *  at least a minute ahead, like formatFinishAt() in the previous interface. */
export function finishAt(ms: number, now = Date.now()): string {
	const at = new Date(Math.max(ms, now + 60_000));
	const time = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
	const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
	const ahead = Math.round((day(at) - day(new Date(now))) / 86_400_000);
	if (ahead <= 0) return `Done ~${time}`;
	if (ahead === 1) return `Done tomorrow ${time}`;
	return `Done ${at.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}, ${time}`;
}

/** A printer's share of the queue: "4h 05m", or "52:00" under an hour, like formatTime(). */
export function queueLength(secs: number): string {
	if (!secs || secs < 0) return '--:--';
	const s = Math.round(secs);
	const h = Math.floor(s / 3600);
	const m = Math.floor((s % 3600) / 60);
	if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
	return `${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}
