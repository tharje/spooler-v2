import { describe, expect, it } from 'vitest';
import {
	categoryName, codeIssueUrl, dueCount, everyText, filterCodes, kindLabel, partLeft, partStatus, partTone, printerErrors, printerParts,
	serviceTab, urgent, type Part, type ServiceBook
} from './service';

const part = (over: Partial<Part>): Part =>
	({ id: 't', printer_id: 'cc2', name: 'Clean the nozzle', kind: 'nozzle', unit: 'hours', interval: 100, since: 0, remaining: 100, due: false, last_done: null, ...over }) as Part;

describe('partLeft', () => {
	it('is the share of the interval still to go, as a whole percent', () => {
		expect(partLeft(part({ since: 0 }))).toBe(100);
		expect(partLeft(part({ since: 85 }))).toBe(15);
		expect(partLeft(part({ interval: 180, since: 47 }))).toBe(74);
	});

	it('stays between 0 and 100 when the part is overdue', () => {
		expect(partLeft(part({ since: 104.2, due: true }))).toBe(0);
	});
});

describe('partTone and urgent', () => {
	it('is danger when due or at 10% or less, warning at 30% or less, else success', () => {
		expect(partTone(part({ since: 104, due: true }))).toBe('danger');
		expect(partTone(part({ since: 90 }))).toBe('danger');
		expect(partTone(part({ since: 85 }))).toBe('warning');
		expect(partTone(part({ since: 70 }))).toBe('warning');
		expect(partTone(part({ since: 69 }))).toBe('success');
	});

	it('urgent (Reset stands out) once due or at 30% or less', () => {
		expect(urgent(part({ since: 70 }))).toBe(true);
		expect(urgent(part({ since: 69 }))).toBe(false);
		expect(urgent(part({ since: 120, due: true }))).toBe(true);
	});
});

describe('partStatus and everyText', () => {
	it('says Due, or what is left in the part’s own unit', () => {
		expect(partStatus(part({ since: 104.2, due: true, remaining: -4.2 }))).toBe('Due');
		expect(partStatus(part({ remaining: 29 }))).toBe('29 h left');
		expect(partStatus(part({ unit: 'days', interval: 180, since: 47, remaining: 133 }))).toBe('133 days left');
	});

	it('names the interval', () => {
		expect(everyText(part({}))).toBe('every 100 print hours');
		expect(everyText(part({ unit: 'days', interval: 180 }))).toBe('every 180 days');
	});
});

describe('kindLabel', () => {
	it('reads the stored kind as words', () => {
		expect(kindLabel('part_replaced')).toBe('Part replaced');
		expect(kindLabel('lubrication')).toBe('Lubrication');
		expect(kindLabel(undefined)).toBe('Other');
	});
});

const book: ServiceBook = {
	kinds: ['nozzle', 'other'],
	printers: [{ id: 'cc2', name: 'CC2', type: 'cc2', hours: 412.6 }, { id: 'cc1', name: 'CC1', type: 'cc1', hours: 1288.3 }],
	tasks: [
		part({ id: 'a', since: 10 }),
		part({ id: 'b', since: 104, due: true }),
		part({ id: 'c', since: 60 }),
		part({ id: 'd', printer_id: 'cc1', since: 99 })
	],
	log: [],
	errors: [
		{ timestamp: '2026-12-08T17:02:00', printer_id: 'cc2', error_code: 'E0105', error_message: 'Nozzle temperature error' },
		{ timestamp: '2026-11-21T09:44:00', printer_id: 'cc1', error_code: 'E0301', error_message: 'Filament runout' }
	],
	error_code_reference: {}
};

describe('categoryName', () => {
	it('names every category the reference uses, the new ones too', () => {
		expect(categoryName('filament_feed')).toBe('Filament feed');
		expect(categoryName('cloud')).toBe('Cloud');
		expect(categoryName(undefined)).toBe('Unknown');
	});
});

describe('printerParts, dueCount, printerErrors', () => {
	it('lists one printer’s parts, the most urgent first', () => {
		expect(printerParts(book, 'cc2').map((t) => t.id)).toEqual(['b', 'c', 'a']);
	});

	it('counts what is due, for one printer or all', () => {
		expect(dueCount(book)).toBe(1);
		expect(dueCount(book, 'cc1')).toBe(0);
	});

	it('keeps only that printer’s errors', () => {
		expect(printerErrors(book, 'cc1').map((e) => e.error_code)).toEqual(['E0301']);
	});
});

describe('filterCodes', () => {
	const codes = [{ code: 'E0101' }, { code: 105 }, { code: 'E0301' }];

	it('matches on the code number, ignoring spaces around it', () => {
		expect(filterCodes(codes, ' 01 ').map((c) => c.code)).toEqual(['E0101', 'E0301']);
		expect(filterCodes(codes, '105').map((c) => c.code)).toEqual([105]);
	});

	it('keeps all of them without a search', () => {
		expect(filterCodes(codes, '')).toHaveLength(3);
	});
});

describe('codeIssueUrl', () => {
	it('opens a new GitHub issue with the code, the type and the current text', () => {
		const u = new URL(codeIssueUrl({ code: 'E0105', message: 'Nozzle too cold', action: 'Check the heater' }, 'cc2'));
		expect(u.origin + u.pathname).toBe('https://github.com/spooler-v2/spooler-v2/issues/new');
		expect(u.searchParams.get('title')).toBe('Error code E0105 (cc2): more detail wanted');
		expect(u.searchParams.get('body')).toContain('Current short text: Nozzle too cold\nCurrent tip: Check the heater');
	});

	it('says unknown when the type is not known', () => {
		const u = new URL(codeIssueUrl({ code: 7 }, undefined));
		expect(u.searchParams.get('title')).toBe('Error code 7 (?): more detail wanted');
		expect(u.searchParams.get('body')).toContain('Current short text: (none)');
	});
});

describe('serviceTab', () => {
	it('opens the error codes when a code is asked for, and parts otherwise', () => {
		expect(serviceTab(new URLSearchParams('id=cc2'))).toBe('parts');
		expect(serviceTab(new URLSearchParams('id=cc2&tab=logbook'))).toBe('logbook');
		expect(serviceTab(new URLSearchParams('id=cc2&code=E0105'))).toBe('errors');
		expect(serviceTab(new URLSearchParams('id=cc2&tab=nonsense'))).toBe('parts');
	});
});
