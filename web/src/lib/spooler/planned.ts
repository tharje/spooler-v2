// Planned starts (#313): start a print at a set time, or so it finishes by one.
// The server (planned.py) keeps a plan's start; the "finish by" arithmetic is
// here, where the print's time and the printer's warm-up (#315) are known.
import type { Printer } from './types';

export type When = 'now' | 'at' | 'by';

/** "05:42" as the next moment the clock shows it (epoch seconds): today while it
 *  is still to come, else tomorrow. Null for anything that isn't a time. */
export function nextClock(hhmm: string, now: number): number | null {
	const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm.trim());
	if (!m || +m[1] > 23 || +m[2] > 59) return null;
	const d = new Date(now * 1000);
	d.setHours(+m[1], +m[2], 0, 0);
	if (d.getTime() / 1000 <= now) d.setDate(d.getDate() + 1);
	return d.getTime() / 1000;
}

export type PlanTimes = { start_at: number; finish_at: number | null } | { error: string };

/** When it starts and should be done. "at": the clock is the start; "by": the
 *  clock is the finish, less the print's time and getting ready. */
export function planTimes(when: 'at' | 'by', hhmm: string, now: number, printS?: number | null, readyS?: number | null): PlanTimes {
	const clock = nextClock(hhmm, now);
	if (clock == null) return { error: 'Pick a time.' };
	const ready = readyS ?? 0;
	if (when === 'at') return { start_at: clock, finish_at: printS ? clock + ready + printS : null };
	if (!printS) return { error: 'This file has no time estimate, so it can’t be planned to finish by a time.' };
	const start = clock - printS - ready;
	if (start < now + 60) return { error: 'Too soon: the print takes longer than that. Start it now, or pick a later time.' };
	return { start_at: start, finish_at: clock };
}

function clock(s: number, now: number): string {
	const d = new Date(s * 1000);
	const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
	const ahead = Math.round((day(d) - day(new Date(now * 1000))) / 86_400_000);
	const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
	if (ahead <= 0) return time;
	if (ahead === 1) return `tomorrow ${time}`;
	return `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${time}`;
}

/** The card's line for a waiting plan: "Starts 05:42 · done ~16:00". */
export function plannedText(p: Printer, now = Date.now() / 1000): string | null {
	const plan = p.planned;
	if (!plan) return null;
	const done = plan.finish_at ? ` · done ~${clock(plan.finish_at, now)}` : '';
	return `Starts ${clock(plan.start_at, now)}${done}`;
}
