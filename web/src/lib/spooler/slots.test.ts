import { describe, expect, it } from 'vitest';
import { colourDistance, colourName, noColourChoices, normColour, slotChoices, slotFit, slotWarnings } from './slots';

const tray = (tray_id: number, type: string, color: string, canvas_id = 0) => ({ canvas_id, tray_id, type, color });
const trays = [tray(0, 'PLA', '#2563EB'), tray(1, 'PLA', '#DC2626'), tray(2, 'PETG', '#B91C1C')];
const one = (color: string, slotColour: string, name = 'PLA') =>
	slotWarnings([{ t: 0, color, name }], [{ t: 0, canvas_id: 0, tray_id: 0 }], [tray(0, name, slotColour)]);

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
		expect(one('', '#2563EB')).toEqual([]);
		expect(one('#EF4444', '')).toEqual([]);
	});

	it('still warns about a shared slot and a different material', () => {
		const tools = [
			{ t: 0, color: '#DC2626', name: 'PLA' },
			{ t: 1, color: '#B91C1C', name: 'PLA' }
		];
		expect(slotWarnings(tools, [{ t: 0, canvas_id: 0, tray_id: 1 }, { t: 1, canvas_id: 0, tray_id: 1 }], trays)).toEqual(['Slot 2 is used for more than one colour.']);
		expect(slotWarnings([tools[0]], [{ t: 0, canvas_id: 0, tray_id: 2 }], trays)).toEqual(['T1 wants PLA, slot 3 holds PETG.']);
	});

	it('tells grey filament from a white slot (the CC2 PETG preset)', () => {
		expect(one('#BCBCBC', '#FFFFFF')).toEqual(['T1 is grey, slot 1 holds white.']);
		expect(one('#000000', '#FFFFFF')).toEqual(['T1 is black, slot 1 holds white.']);
		expect(one('#000000', '#161616')).toEqual([]);
	});

	it('names light and dark shades apart when they are far apart', () => {
		expect(one('#1E3A8A', '#93C5FD')).toEqual(['T1 is dark blue, slot 1 holds light blue.']);
	});

	it('reads colours with an alpha byte or in short form', () => {
		expect(normColour('#EF4444FF')).toBe('#EF4444');
		expect(normColour('f00')).toBe('#FF0000');
		expect(normColour('red')).toBeNull();
		expect(one('#EF4444FF', '#2563EB')).toEqual(['T1 is red, slot 1 holds blue.']);
	});

	it('keeps two Canvas units apart and pairs each choice with its own tool', () => {
		const two = [tray(0, 'PLA', '#DC2626', 0), tray(0, 'PLA', '#2563EB', 1)];
		const tools = [
			{ t: 1, color: '#2563EB', name: 'PLA' },
			{ t: 0, color: '#DC2626', name: 'PLA' }
		];
		const map = [{ t: 0, canvas_id: 0, tray_id: 0 }, { t: 1, canvas_id: 1, tray_id: 0 }];
		expect(slotWarnings(tools, map, two)).toEqual([]);
	});

	it('measures colour like the backend does (CIE76), for the slot choice too', () => {
		expect(colourDistance('#898989', '#808080')).toBeCloseTo(3.5, 0);
		expect(colourDistance('#EF4444', 'nope')).toBe(Infinity);
		const named = { '#FF0000': 'red', '#B91C1C': 'red', '#FF8C00': 'orange', '#78350F': 'brown', '#FACC15': 'yellow', '#22C55E': 'green', '#06B6D4': 'cyan', '#2563EB': 'blue', '#9333EA': 'purple', '#EC4899': 'pink', '#898989': 'grey', '#FFFFF0': 'white', '#111111': 'black' };
		for (const [hex, name] of Object.entries(named)) expect([hex, colourName(hex)]).toEqual([hex, name]);
	});

	it('ranks slots for the automatic choice by the same measure, material first', () => {
		const red = { t: 0, color: '#EF4444', name: 'PLA' };
		const order = (ts: ReturnType<typeof tray>[]) => [...ts].sort((a, b) => slotFit(red, a) - slotFit(red, b)).map((x) => x.tray_id);
		expect(order(trays)).toEqual([1, 0, 2]);                        // red PLA, blue PLA, red PETG
		expect(Number.isFinite(slotFit({ t: 0, color: '', name: '' }, tray(0, 'PLA', '')))).toBe(true);
	});
});

describe('slotChoices keeps a manual slot mapping across status refreshes', () => {
	const two = [tray(0, 'PLA', '#F6F6F6'), tray(1, 'PLA', '#000000')];
	const tools = [
		{ t: 0, color: '#F6F6F6', name: 'PLA' },
		{ t: 1, color: '#000000', name: 'PLA' }
	];

	it('auto-picks distinct matching slots when nothing is chosen', () => {
		expect(slotChoices(tools, two, {})).toEqual(['0:0', '0:1']);
	});

	it('keeps a manual swap and gives the other tool the remaining slot', () => {
		// T0 manually moved to slot 2; T1 must not stay on slot 2 too.
		expect(slotChoices(tools, two, { '0': '0:1' })).toEqual(['0:1', '0:0']);
		expect(slotChoices(tools, two, { '0': '0:1', '1': '0:0' })).toEqual(['0:1', '0:0']);
	});

	it('allows a manual shared slot (warnings decide), and explicit auto stays auto', () => {
		expect(slotChoices(tools, two, { '0': '0:1', '1': '0:1' })).toEqual(['0:1', '0:1']);
		expect(slotChoices(tools, two, { '0': 'auto' })).toEqual(['auto', '0:1']);
	});

	it('falls back to auto when a saved slot is no longer loaded', () => {
		expect(slotChoices(tools, [two[0]], { '0': '0:1' })).toEqual(['0:0', '0:0']);
	});
});

describe('slot choice for a file with no parsed colours (#381)', () => {
	const only = [tray(2, 'PETG', '#D3EFFF')];
	const two = [tray(0, 'PLA', '#F6F6F6'), tray(1, 'PLA', '#000000')];

	it('selects the only loaded tray instead of staying on auto', () => {
		expect(noColourChoices(only, {})).toEqual(['0:2']);
	});

	it('keeps a manual pick on the no-colour path across refreshes', () => {
		expect(noColourChoices(two, { '0': '0:1' })).toEqual(['0:1']);
		expect(noColourChoices(only, { '0': '0:2' })).toEqual(['0:2']);
	});

	it('leaves several loaded trays on auto until one is picked', () => {
		expect(noColourChoices(two, {})).toEqual(['auto']);
		expect(noColourChoices(two, { '0': 'auto' })).toEqual(['auto']);
		expect(noColourChoices([], {})).toEqual(['auto']);
	});
});
