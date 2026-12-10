// The service logbook (/api/service, service.py): parts that count down by
// print hours or days, what was done, and the printer's error codes. Pure
// logic for the Service page, as public/app-service.js does it.

import { NEW_ISSUE_URL } from './project';

export type Part = {
	id: string;
	printer_id: string;
	name: string;
	kind?: string;
	unit: 'hours' | 'days';
	interval: number;
	since: number;
	remaining: number;
	due: boolean;
	last_done?: string | null;
};
export type LogEntry = { id: string; printer_id: string; kind?: string; note?: string; date: string; hours: number };
export type ErrorEntry = { timestamp?: string | null; printer_id: string; printer_name?: string; filename?: string | null; error_code?: string | number | null; error_message?: string | null };
export type ErrorCode = { code: string | number; category?: string; message?: string; action?: string };
export type ServicePrinter = { id: string; name: string; type?: string | null; hours: number };
export type ServiceBook = {
	kinds: string[];
	printers: ServicePrinter[];
	tasks: Part[];
	log: LogEntry[];
	errors: ErrorEntry[];
	error_code_reference: Record<string, ErrorCode[]>;
};
export type Tone = 'success' | 'warning' | 'danger';
export type ServiceTab = 'parts' | 'logbook' | 'errors';

// Ready-made parts for the "Add part" dialog.
export const PRESETS = [
	{ name: 'Lubricate Z rods', kind: 'lubrication', hours: 200 },
	{ name: 'Clean the nozzle', kind: 'nozzle', hours: 100 },
	{ name: 'Check the belts', kind: 'belt', hours: 300 },
	{ name: 'Clean the plate', kind: 'cleaning', hours: 50 },
	{ name: 'Clean or replace the filter', kind: 'cleaning', hours: 300 }
] as const;

// A stored key as words: "part_replaced" → "Part replaced".
const words = (k: string) => {
	const s = k.replace(/_/g, ' ');
	return s.charAt(0).toUpperCase() + s.slice(1);
};
export const kindLabel = (k: string | undefined) => words(k || 'other');
export const categoryName = (c: string | undefined) => words(c || 'unknown');

// A part counts down like a consumable: what is left until it is due.
export const partLeft = (t: Part) => Math.max(0, Math.min(100, Math.round(100 * (1 - t.since / t.interval))));

export function partTone(t: Part): Tone {
	const left = partLeft(t);
	return t.due || left <= 10 ? 'danger' : left <= 30 ? 'warning' : 'success';
}

// Reset stands out once the part is due or nearly so.
export const urgent = (t: Part) => t.due || partLeft(t) <= 30;

const unitShort = (t: Part) => (t.unit === 'days' ? 'days' : 'h');
export const partStatus = (t: Part) => (t.due ? 'Due' : `${t.remaining} ${unitShort(t)} left`);
export const everyText = (t: Part) => `every ${t.interval} ${t.unit === 'days' ? 'days' : 'print hours'}`;

export const printerParts = (d: ServiceBook, printerId: string) =>
	d.tasks.filter((t) => t.printer_id === printerId).sort((a, b) => partLeft(a) - partLeft(b));

export const dueCount = (d: ServiceBook, printerId?: string) =>
	d.tasks.filter((t) => t.due && (printerId === undefined || t.printer_id === printerId)).length;

export const printerErrors = (d: ServiceBook, printerId: string) => d.errors.filter((e) => e.printer_id === printerId);

export function filterCodes<T extends { code: string | number }>(codes: T[], search: string): T[] {
	const q = search.trim();
	return q ? codes.filter((c) => String(c.code).includes(q)) : codes;
}

// Where to ask when a code has nothing (or little) written about it yet.
export function codeIssueUrl(c: ErrorCode, printerType: string | null | undefined) {
	const type = printerType || '?';
	const title = `Error code ${c.code} (${type}): more detail wanted`;
	const body =
		`I'd like a more thorough description / fix for this error code.\n\n` +
		`Printer type: ${printerType || 'unknown'}\nCode: ${c.code}\n` +
		`Current short text: ${c.message || '(none)'}${c.action ? `\nCurrent tip: ${c.action}` : ''}\n\n` +
		`What happened when you saw it, and what fixed it (if anything):\n`;
	return `${NEW_ISSUE_URL}?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
}

// /service/printer?id=…&tab=…&code=…: a code asked for opens the error codes.
export function serviceTab(q: Pick<URLSearchParams, 'get'>): ServiceTab {
	if (q.get('code')) return 'errors';
	const t = q.get('tab');
	return t === 'logbook' || t === 'errors' ? t : 'parts';
}
