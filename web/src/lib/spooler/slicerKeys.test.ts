import { describe, expect, it } from 'vitest';
import type { Printer } from './types';
import { cameraUrls, isMoonrakerKey, printerChoices } from './slicerKeys';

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

	it('lets a reading key cover all printers or just one, for a camera (#149)', () => {
		for (const scope of ['read', 'write'])
			expect(printerChoices(printers, scope)).toEqual([
				{ id: '', name: 'All printers', disabled: false },
				{ id: 'a', name: 'CC2', disabled: false },
				{ id: 'b', name: 'Plugin printer', disabled: false }
			]);
	});

	it('offers no printer for a request key', () => {
		expect(printerChoices(printers, 'requests')).toEqual([]);
	});
});

describe('cameraUrls', () => {
	const origin = 'https://spooler.local';
	it('gives the camera address of each printer a reading key covers', () => {
		expect(cameraUrls(origin, { scope: 'read', printers: ['a'] }, printers)).toEqual([
			{ name: 'CC2', url: 'https://spooler.local/api/camera/a' }
		]);
		expect(cameraUrls(origin, { scope: 'write', printers: '*' }, printers).map((c) => c.name)).toEqual(['CC2', 'Plugin printer']);
	});

	it('gives none for a key that cannot read cameras', () => {
		expect(cameraUrls(origin, { scope: 'upload', printers: ['a'] }, printers)).toEqual([]);
	});

	it('escapes a printer id in the address', () => {
		const odd = { 'x y': printer('x y', 'Odd', []) };
		expect(cameraUrls(origin, { scope: 'read', printers: ['x y'] }, odd)[0].url).toBe('https://spooler.local/api/camera/x%20y');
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
