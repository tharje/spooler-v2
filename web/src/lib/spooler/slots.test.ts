import { describe, expect, it } from 'vitest';
import { slotWarnings } from './slots';

const tray = (tray_id: number, type: string, color: string) => ({ canvas_id: 0, tray_id, type, color });
const trays = [tray(0, 'PLA', '#2563EB'), tray(1, 'PLA', '#DC2626'), tray(2, 'PETG', '#B91C1C')];

describe('the print dialog checks the slot chosen for each colour (#160)', () => {
	it('warns when a tool is mapped to a slot of another colour, in words', () => {
		const tools = [{ t: 0, color: '#EF4444', name: 'PLA' }];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 0 }], trays)).toEqual(['T1 is red, slot 1 holds blue.']);
	});

	it('lets a shade of the same colour through', () => {
		const tools = [{ t: 0, color: '#EF4444', name: 'PETG' }];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 2 }], trays)).toEqual([]);
	});

	it('says nothing about colour when either side has none', () => {
		const tools = [{ t: 0, color: '', name: 'PLA' }];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 0 }], trays)).toEqual([]);
		expect(slotWarnings([{ t: 0, color: '#EF4444', name: 'PLA' }], [{ t: 0, canvas_id: 0, tray_id: 3 }], [...trays, tray(3, 'PLA', '')])).toEqual([]);
	});

	it('still warns about a shared slot and a different material', () => {
		const tools = [
			{ t: 0, color: '#DC2626', name: 'PLA' },
			{ t: 1, color: '#B91C1C', name: 'PLA' }
		];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 1 }, { t: 1, canvas_id: 0, tray_id: 1 }], trays)).toEqual(['Slot 2 is used for more than one colour.']);
		expect(slotWarnings([tools[0]], [{ t: 0, canvas_id: 0, tray_id: 2 }], trays)).toEqual(['T1 wants PLA, slot 3 holds PETG.']);
	});

	it('tells black from dark grey only as far as a person would', () => {
		const tools = [{ t: 0, color: '#000000', name: 'PLA' }];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 0 }], [tray(0, 'PLA', '#3F3F46')])).toEqual([]);
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 0 }], [tray(0, 'PLA', '#FFFFFF')])).toEqual(['T1 is black, slot 1 holds white.']);
	});
});
