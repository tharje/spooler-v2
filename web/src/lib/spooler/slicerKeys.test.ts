import { describe, expect, it } from 'vitest';
import type { Printer } from './types';
import { isMoonrakerKey, printerChoices } from './slicerKeys';

const printer = (id: string, name: string, capabilities: string[]) => ({ id, name, capabilities }) as unknown as Printer;
const printers = { a: printer('a', 'CC2', ['upload', 'canvas_records']), b: printer('b', 'Plugin printer', []) };

describe('printerChoices', () => {
	it('lets a queue key pick any printer, or none for the OctoPrint address', () => {
		expect(printerChoices(printers, 'upload')).toEqual([
			{ id: '', name: 'Any printer (OctoPrint address)', disabled: false },
			{ id: 'a', name: 'CC2', disabled: false },
			{ id: 'b', name: 'Plugin printer', disabled: false }
		]);
	});

	it('makes a direct key pick one printer that can take files', () => {
		expect(printerChoices(printers, 'print.start')).toEqual([
			{ id: 'a', name: 'CC2', disabled: false },
			{ id: 'b', name: 'Plugin printer (can’t receive files)', disabled: true }
		]);
	});

	it('offers no printer for other keys', () => {
		expect(printerChoices(printers, 'read')).toEqual([]);
	});
});

describe('isMoonrakerKey', () => {
	it('is a slicer key bound to one printer', () => {
		expect(isMoonrakerKey({ scope: 'upload', printers: ['a'] })).toBe(true);
		expect(isMoonrakerKey({ scope: 'print.start', printers: ['a'] })).toBe(true);
		expect(isMoonrakerKey({ scope: 'upload', printers: '*' })).toBe(false);
		expect(isMoonrakerKey({ scope: 'read', printers: ['a'] })).toBe(false);
	});
});
