import { describe, expect, it } from 'vitest';
import { gridMin } from './printer-layout';

describe('gridMin', () => {
	it('keeps wide cards for up to three printers', () => {
		expect(gridMin(0)).toBe(560);
		expect(gridMin(1)).toBe(560);
		expect(gridMin(3)).toBe(560);
	});

	it('narrows to four per row at four or more printers', () => {
		expect(gridMin(4)).toBe(420);
		expect(gridMin(6)).toBe(420);
	});
});
