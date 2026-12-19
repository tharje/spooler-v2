import { describe, expect, it } from 'vitest';
import type { Printer, Spool } from './types';
import { ago, cameraSrc, doneAt, readyText, duration, timeLeft, paceText, effectiveSpeed, filament, fullName, isActive, isPaused, isPrinting, isStale, lastPrint, model, needsMidPrintChoice, offlineText, pauses, powerButtonHint, reasonText, shortName, singleSpool, slots, speed, speedPicked, stateOf, swatchInk, type LastPrintEntry } from './view';

// A printer as Spooler's to_dict() sends it, with only what a test changes given.
const printer = (over: Partial<Printer> = {}): Printer => ({
	id: 'p1',
	name: 'CC2',
	printer_type: 'cc2',
	connected: true,
	state: 'idle',
	firmware_version: 'V1.1.25',
	attrs: { MachineName: 'Centauri Carbon 2' },
	camera_url: 'http://192.0.2.10:8080/mjpeg',
	camera_connected: null,
	filename: '',
	progress: 0,
	layer: 0,
	total_layer: 0,
	time_remaining: 0,
	time_elapsed: 0,
	server_time: 1_800_000_000,
	filament_g: 0,
	filament_planned_g: null,
	gcode_pauses: [],
	nozzle_temp: 0,
	nozzle_target: 0,
	bed_temp: 0,
	bed_target: 0,
	chamber_temp: 0,
	chamber_target: 0,
	tray_slots: 0,
	canvas: null,
	tray_spools: [],
	status: {},
	...over
});

const spool = (over: Partial<Spool> = {}): Spool => ({
	id: 1,
	location: null,
	remaining_weight: 650,
	initial_weight: 1000,
	filament: { name: 'PETG Rapid Black', material: 'PETG', color_hex: '3f3f46', vendor: { name: 'Elegoo' } },
	...over
});

describe('state', () => {
	it('labels a known state, and falls back to Unknown', () => {
		expect(stateOf(printer({ state: 'printing' })).label).toBe('Printing');
		expect(stateOf(printer({ state: 'something-new' })).label).toBe('Unknown');
	});

	it('says why a printer is offline, and falls back to plain offline', () => {
		expect(offlineText(printer({ connected: false, offline_reason: 'refused' }))).toBe(
			'Printer offline — connection refused'
		);
		expect(offlineText(printer({ connected: false, offline_reason: 'silent' }))).toBe(
			'Printer offline — stopped reporting'
		);
		expect(offlineText(printer({ connected: false, offline_reason: 'something-new' }))).toBe('Printer offline');
		expect(offlineText(printer({ connected: false }))).toBe('Printer offline');
		expect(offlineText(printer({ connected: true, offline_reason: 'refused' }))).toBe('');
	});

	it('counts a pause as an active print, but not as printing', () => {
		const p = printer({ state: 'paused' });
		expect(isActive(p)).toBe(true);
		expect(isPaused(p)).toBe(true);
		expect(isPrinting(p)).toBe(false);
	});

	it('does not count a finished print as active', () => {
		for (const state of ['complete', 'cancelled', 'error', 'idle', 'offline']) expect(isActive(printer({ state }))).toBe(false);
	});

	it('asks only when a different spool is linked to the active tray during a print', () => {
		const p = printer({ state: 'printing', canvas: { active_tray: 0, trays: [] } });
		expect(needsMidPrintChoice(p, 0, 1, 2)).toBe(true);
		expect(needsMidPrintChoice(p, 0, 1, 1)).toBe(false);
		expect(needsMidPrintChoice(p, 1, 1, 2)).toBe(false);
		expect(needsMidPrintChoice(p, 0, null, 2)).toBe(false);
		expect(needsMidPrintChoice(printer({ state: 'idle', canvas: { active_tray: 0, trays: [] } }), 0, 1, 2)).toBe(false);
	});
});

describe('the power button', () => {
	it('explains auto-off when enabled, pending, or locked during a print', () => {
		expect(powerButtonHint('on', null, false, null, false)).toBe('on');
		expect(powerButtonHint('on', null, true, 5, false)).toBe('on · switches off 5 min after the nozzle cools');
		expect(powerButtonHint('unknown', 'armed', true, 8, false)).toBe('state unknown · will switch off once the nozzle has cooled');
		expect(powerButtonHint('on', 'cooling', true, 8, false)).toBe('on · switching off after the cooldown');
		expect(powerButtonHint('on', 'switching_off', true, 8, false)).toBe('on · switching off now');
		expect(powerButtonHint('printing', null, true, 5, true)).toBe('printing · stop the print before switching the power off');
	});
});

describe('duration', () => {
	it.each([
		[0, '0m'],
		[59, '<1m'],
		[300, '5m'],
		[4980, '1h 23m'],
		[null, '0m'],
		[-5, '0m']
	])('%s s is %s', (s, out) => expect(duration(s as number | null)).toBe(out));
});

describe('doneAt', () => {
	it('counts from when Spooler sent the payload, not from now', () => {
		const p = printer({ state: 'printing', server_time: 1_800_000_000, time_remaining: 3600 });
		const expected = new Date((1_800_000_000 + 3600) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('says nothing when nothing is printing or no estimate is known', () => {
		expect(doneAt(printer({ state: 'complete', time_remaining: 60 }))).toBeNull();
		expect(doneAt(printer({ state: 'printing', time_remaining: 0 }))).toBeNull();
	});
});

describe('the time to get ready (#315)', () => {
	const warmup = { levelled: 510, plain: 100, any: 480, left_s: 300, finish_in_s: 3300 };

	it('counts the rest of the warm-up and the whole print while it gets ready', () => {
		expect(timeLeft(printer({ state: 'preparing', time_remaining: 3000, warmup }))).toBe(3300);
		const p = printer({ state: 'preparing', server_time: 1_800_000_000, time_remaining: 3000, warmup });
		const expected = new Date((1_800_000_000 + 3300) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('leaves the time alone once the printer’s clock runs', () => {
		const printing = { ...warmup, left_s: null, finish_in_s: null };
		expect(timeLeft(printer({ state: 'printing', time_remaining: 3000, warmup: printing }))).toBe(3000);
	});

	it('tells the start dialog what getting ready adds, with or without levelling', () => {
		expect(readyText(printer({ warmup }), true)).toBe('+ ~9m to get ready');
		expect(readyText(printer({ warmup }), false)).toBe('+ ~2m to get ready');
		// A kind with too few prints says nothing: it never borrows the other kind's time (#325).
		expect(readyText(printer({ warmup: { ...warmup, plain: null } }), false)).toBeNull();
		expect(readyText(printer({ warmup: { ...warmup, levelled: null } }), true)).toBeNull();
		// A learned 0 is a time, not "unknown".
		expect(readyText(printer({ warmup: { ...warmup, plain: 0 } }), false)).toBe('+ under a minute to get ready');
		expect(readyText(printer({ warmup: { levelled: null, plain: null, any: null, left_s: null, finish_in_s: null } }), true)).toBeNull();
		expect(readyText(printer({}), true)).toBeNull();
	});
});

describe('the file-based time left (#158)', () => {
	const eta = { remaining_s: 1200, pace: 1.08, pause_in_s: { '95': 500 } };

	it('prefers the file’s figure over the printer’s, which can jump', () => {
		expect(timeLeft(printer({ state: 'printing', time_remaining: 4000, eta }))).toBe(1200);
		expect(timeLeft(printer({ state: 'printing', time_remaining: 4000, eta: null }))).toBe(4000);
	});

	it('finishes by the file’s figure', () => {
		const p = printer({ state: 'printing', server_time: 1_800_000_000, time_remaining: 4000, eta });
		const expected = new Date((1_800_000_000 + 1200) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(doneAt(p, 1_800_000_000)).toBe(`Done ~${expected}`);
	});

	it('words the pace against the slicer’s plan', () => {
		expect(paceText(printer({ eta }))).toBe('8 % behind');
		expect(paceText(printer({ eta: { ...eta, pace: 0.9 } }))).toBe('10 % ahead');
		expect(paceText(printer({ eta: { ...eta, pace: 1.03 } }))).toBe('on schedule');
		expect(paceText(printer({ eta: null }))).toBeNull();
	});

	it('times the next pause by the file’s figure', () => {
		const p = printer({ total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }],
			state: 'printing', layer: 20, progress: 30, time_remaining: 7000, eta });
		expect(pauses(p).next).toMatchObject({ layer: 96, eta: 500, z: null });
	});
});

describe('model and camera', () => {
	it('names the machine and its firmware', () => {
		expect(model(printer())).toBe('Centauri Carbon 2');   // the firmware only shows untested
		expect(model(printer({ attrs: { Model: 'Centauri Carbon 2' } }))).toBe('Centauri Carbon 2');
		expect(fullName(printer())).toBe('Elegoo Centauri Carbon 2');
		expect(fullName(printer({ attrs: {} }))).toBe('CC2');   // no vendor on a bare type fallback
		expect(fullName(printer({ attrs: { Model: 'Voron 2.4' }, printer_type: 'moonraker' }))).toBe('Voron 2.4');
		expect(shortName(printer())).toBe('CC2');
		expect(shortName(printer({ attrs: { Model: 'Voron 2.4' }, printer_type: 'moonraker' }))).toBe('Voron 2.4');
		expect(model(printer({ attrs: {}, firmware_version: null }))).toBe('CC2');
	});

	it('goes through Spooler for the camera, only while it can work', () => {
		expect(cameraSrc(printer({ id: 'a b' }))).toBe('/api/camera/a%20b');
		expect(cameraSrc(printer({ connected: false }))).toBeNull();
		expect(cameraSrc(printer({ camera_connected: false }))).toBeNull();
		expect(cameraSrc(printer({ camera_url: null }))).toBeNull();
	});
});

describe('filament and speed', () => {
	it('shows used against planned when the slicer planned it', () => {
		expect(filament(printer({ filament_g: 10.64, filament_planned_g: 25.6 }))).toBe('10.6 / 25.6 g');
		expect(filament(printer({ filament_g: 3 }))).toBe('~3.0 g');
		expect(filament(printer({ filament_g: 10.64, filament_planned_g: 25.6, filament_mm: 3560 }))).toBe('3.56 m · 10.6 / 25.6 g');
		expect(filament(printer())).toBeNull();
	});

	it('marks an estimate, for a printer that reports no extrusion counter', () => {
		expect(filament(printer({ filament_g: 14.94, filament_planned_g: 122.8, filament_mm: 4950, filament_estimated: true }))).toBe('~4.95 m · ~14.9 / 122.8 g');
	});

	it('reads the speed where each printer type reports it', () => {
		expect(speed(printer({ printer_type: 'cc2', status: { SpeedFactor: 130 } }))).toBe(130);
		expect(speed(printer({ printer_type: 'cc1', status: { PrintInfo: { PrintSpeedPct: 50 } } }))).toBe(50);
		expect(speed(printer({ status: {} }))).toBe(100);
	});

	it('applies the speed factor to the move speed the printer reports', () => {
		// The firmware's PrintSpeed is the move's feed before the factor: 80 mm/s at 160 % is 128.
		expect(effectiveSpeed(printer({ printer_type: 'cc2', status: { PrintSpeed: 80, SpeedFactor: 160 } }))).toBe(128);
		expect(effectiveSpeed(printer({ printer_type: 'cc2', status: { PrintSpeed: 80, SpeedFactor: 75 } }))).toBe(60);
		expect(effectiveSpeed(printer({ printer_type: 'cc2', status: { SpeedFactor: 100 } }))).toBeNull();
	});

	it('sends a speed only for a stop the user moved to', () => {
		// A click on the thumb commits the stop it already showed; a keyboard step has no start.
		expect(speedPicked(1, 1)).toBe(false);
		expect(speedPicked(1, 2)).toBe(true);
		expect(speedPicked(null, 1)).toBe(true);
	});
});

describe('Canvas slots', () => {
	const canvas = {
		active_tray: 2,
		trays: [
			{ id: 0, status: 1, material: 'PETG', name: null, brand: null, color: '#000000' },
			{ id: 2, status: 2, material: 'PLA', name: null, brand: null, color: '#ff0000' },
			{ id: 3, status: 0, material: '', name: null, brand: null, color: null }
		]
	};
	const linked = [{ tray_id: 0, spool_id: 8, name: 'Elegoo PETG Purple', vendor: 'Elegoo', material: 'PETG', color_hex: '#603BA0', remaining_g: 291.4, total_g: 1000, remaining_pct: 29, link_status: 'ok' }];

	it('joins every slot with its linked spool, and marks the active one', () => {
		const s = slots(printer({ tray_slots: 4, canvas, tray_spools: linked }));
		expect(s).toHaveLength(4);
		expect(s[0]).toMatchObject({ n: 1, material: 'PETG', grams: 291, pct: 29, color: '#000000', active: false, empty: false });
		expect(s[2]).toMatchObject({ n: 3, material: 'PLA', name: 'No spool linked', unlinked: true, active: true, empty: false });
		expect(s[3]).toMatchObject({ n: 4, name: 'Empty', empty: true, color: null });
		expect(s[2].color).toBe('#ff0000');
	});

	it('shows the printer\'s material and color on a linked slot, and the spool\'s when offline', () => {
		// The linked spool is purple; the printer reports the slot as black (a preset color).
		// What is in the slot is the printer's record; the link only says which spool it is.
		expect(slots(printer({ tray_slots: 4, canvas, tray_spools: linked }))[0]).toMatchObject({ material: 'PETG', color: '#000000' });
		// No Canvas report: the link is what is left, so its own values stand in.
		expect(slots(printer({ connected: false, tray_slots: 4, canvas: null, tray_spools: linked }))[0]).toMatchObject({ material: 'PETG', color: '#603BA0' });
	});

	it('keeps the slots from the links while the printer is offline', () => {
		const s = slots(printer({ connected: false, tray_slots: 4, canvas: null, tray_spools: linked }));
		expect(s).toHaveLength(4);
		expect(s[0].material).toBe('PETG');
		// Without a Canvas report, an unlinked slot is unknown, not empty.
		expect(s[1]).toMatchObject({ name: 'Not linked', empty: false });
	});

	it('asks on a slot that several spools match, with the slot\'s own color', () => {
		const s = slots(printer({ tray_slots: 4, canvas, tray_spools: linked, tray_choices: { '0': [8, 12] } }));
		// The linked spool's grams stay: it may well be one of the candidates.
		expect(s[0]).toMatchObject({ n: 1, material: 'PETG', grams: 291, color: '#000000', name: 'Which spool?', ask: [8, 12] });
		expect(s[2].ask).toBeUndefined();
	});

	it('flags a loaded slot with no spool linked, but not an empty or unreported one', () => {
		const unloaded = { ...canvas, trays: canvas.trays.map((t) => (t.id === 2 ? { ...t, status: 0 } : t)) };
		const s = slots(printer({ tray_slots: 4, canvas: unloaded, tray_spools: linked }));
		expect(s[2]).toMatchObject({ name: 'Empty', empty: true });
		expect(s[2].unlinked).toBeUndefined();
		expect(s[1].unlinked).toBeUndefined();
		expect(s[0].unlinked).toBeUndefined();
	});

	it('shows an empty slot as empty, even when a spool is still linked', () => {
		// The printer keeps the last slot record after a spool is pulled; the link is
		// bookkeeping for the deduction, not proof that the spool is there.
		const emptied = { ...canvas, trays: canvas.trays.map((t) => (t.id === 0 ? { ...t, status: 0 } : t)) };
		const s = slots(printer({ tray_slots: 4, canvas: emptied, tray_spools: linked }));
		expect(s[0]).toMatchObject({ n: 1, material: '', name: 'Empty', empty: true, color: null });
		expect(s[0].grams).toBeNull();
	});

	it('shows no slots on a printer without a Canvas', () => {
		expect(slots(printer({ tray_slots: 4, canvas: null, tray_spools: [] }))).toEqual([]);
		expect(slots(printer({ tray_slots: 0 }))).toEqual([]);
	});
});

describe('singleSpool', () => {
	it("finds the Spoolman spool located at the printer, by name or id", () => {
		expect(singleSpool(printer({ name: 'CC1' }), [spool({ location: 'CC1' })])).toMatchObject({
			material: 'PETG',
			grams: 650,
			pct: 65,
			color: '#3f3f46',
			name: 'Elegoo PETG Rapid Black'
		});
		expect(singleSpool(printer({ id: 'p9' }), [spool({ location: 'p9' })])).not.toBeNull();
	});

	it('skips archived spools and spools elsewhere', () => {
		expect(singleSpool(printer({ name: 'CC1' }), [spool({ location: 'CC1', archived: true }), spool({ location: 'Shelf' })])).toBeNull();
	});
});

describe('reasonText', () => {
	it('names a pause the file planned, without "not yet identified"', () => {
		const r = reasonText({ kind: 'pause', initiated_by: 'gcode', category: 'unknown' });
		expect(r).toEqual({ title: 'Paused', by: 'planned in the g-code', detail: '' });
	});

	it('still says "not yet identified" when the source is unknown', () => {
		const r = reasonText({ kind: 'pause', initiated_by: 'unknown', category: 'unknown' });
		expect(r.by).toBe('from printer screen, app, or unknown source');
		expect(r.detail).toBe('Reason not yet identified');
	});
});

describe('pauses', () => {
	// The file from #168: 150 layers, slow first layers, so a pause after layer 18
	// is at 29 % of the time (the slicer's M73 P) but only 12 % of the layers.
	const file = { total_layer: 150, gcode_pauses: [{ layer: 18, pct: 29 }, { layer: 95, pct: 72 }] };

	it('places the marks by the slicer’s time position when the file has one', () => {
		expect(pauses(printer({ ...file, state: 'printing', layer: 5, progress: 10, time_remaining: 3600 })).ticks.map((t) => t.at)).toEqual([29, 72]);
	});

	it('finds the next pause by time, and shares the time left by time position', () => {
		const pz = pauses(printer({ ...file, state: 'printing', layer: 20, progress: 30, time_remaining: 7000 }));
		expect(pz.next).toMatchObject({ layer: 96, eta: 4200, z: null }); // 7000 × (72 − 30) / (100 − 30)
	});

	it('falls back to the layer share when the file has no time position', () => {
		const pz = pauses(printer({ total_layer: 200, gcode_pauses: [{ layer: 50 }], state: 'printing', layer: 10, progress: 4, time_remaining: 1900 }));
		expect(pz.ticks.map((t) => t.at)).toEqual([25]);
		expect(pz.next).toMatchObject({ layer: 51, eta: 400, z: null }); // 1900 × (50 − 10) / (200 − 10)
	});

	it('treats a pct the server sent as null as no time position', () => {
		const pz = pauses(printer({ total_layer: 200, gcode_pauses: [{ layer: 50, z: null, pct: null }], state: 'printing', layer: 10, progress: 4, time_remaining: 1900 }));
		expect(pz.ticks.map((t) => t.at)).toEqual([25]);
	});

	// #303: the time mark is the slicer's estimate; the printer pauses when it
	// reaches the layer. gcode_pauses count from 0, the printer's layer from 1.
	it('keeps the next pause past its time mark until the printer reaches its layer', () => {
		const pz = pauses(printer({ ...file, state: 'printing', layer: 18, progress: 31, time_remaining: 6900 }));
		expect(pz.next).toMatchObject({ layer: 19, eta: 0 });
	});

	it('moves on to the next pause once the printer is on the paused layer', () => {
		expect(pauses(printer({ ...file, state: 'paused', layer: 19, progress: 31, time_remaining: 6900 })).next).toMatchObject({ layer: 96 });
	});

	it('says when the next pause is on the clock, from the server’s time', () => {
		const now = 1_800_000_000;
		const pz = pauses(printer({ ...file, state: 'printing', layer: 20, progress: 30, time_remaining: 7000, server_time: now }), now);
		const at = new Date((now + 4200) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(pz.next?.at).toBe(at);
	});

	it('has no next pause once the last one is behind', () => {
		expect(pauses(printer({ ...file, state: 'printing', layer: 120, progress: 80, time_remaining: 900 })).next).toBeNull();
	});
});

describe('stale data', () => {
	// last_seen and the clock are the server's: a browser clock that is off must not matter.
	const now = 1_800_000_000;
	it('flags a printing printer that has been quiet for over 30 s', () => {
		expect(isStale(printer({ state: 'printing', last_seen: now - 31 }), now)).toBe(true);
		expect(isStale(printer({ state: 'printing', last_seen: now - 5 }), now)).toBe(false);
	});
	it('gives an idle printer 2 minutes', () => {
		expect(isStale(printer({ state: 'idle', last_seen: now - 100 }), now)).toBe(false);
		expect(isStale(printer({ state: 'idle', last_seen: now - 200 }), now)).toBe(true);
	});
	it('is never stale when the printer is not connected or has no last_seen', () => {
		expect(isStale(printer({ connected: false, last_seen: now - 9999 }), now)).toBe(false);
		expect(isStale(printer({ last_seen: undefined }), now)).toBe(false);
	});
	it('says how long ago in s, m and h', () => {
		expect([ago(5), ago(200), ago(7200), ago(-4)]).toEqual(['5s ago', '3m ago', '2h ago', '0s ago']);
	});
});

describe('lastPrint', () => {
	// The idle card shows the newest finished print for its printer, in the running card's slots.
	const now = new Date(2026, 11, 14, 15, 30);
	const entry = (over: Partial<LastPrintEntry> = {}): LastPrintEntry => ({
		printer_id: 'cc2-1',
		filename: 'dragon.gcode',
		timestamp: '2026-12-14T09:40:00',
		end_state: 'complete',
		print_time_s: 5400,
		current_layer: 120,
		total_layers: 120,
		filament_g: 42.25,
		...over
	});

	it('is null when the printer has no history', () => {
		expect(lastPrint([], 'cc2-1', now)).toBeNull();
		expect(lastPrint([entry({ printer_id: 'other' })], 'cc2-1', now)).toBeNull();
	});

	it('takes the newest entry for its own printer (history is newest first)', () => {
		const older = entry({ filename: 'older.gcode', timestamp: '2026-12-13T10:00:00' });
		const other = entry({ printer_id: 'p2', filename: 'elsewhere.gcode' });
		expect(lastPrint([entry(), older, other], 'cc2-1', now)?.filename).toBe('dragon.gcode');
	});

	it('fills the three slots and the filament row', () => {
		// The time is local, so it is built the same way the card does (as doneAt's test).
		const time = new Date(2026, 11, 14, 9, 40).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
		expect(lastPrint([entry()], 'cc2-1', now)).toEqual({
			filename: 'dragon.gcode',
			result: 'Completed',
			when: time,
			elapsed: '1h 30m',
			layers: '120 / 120',
			filament: '42.3 g'
		});
	});

	it('shows the day rather than the time for an older print', () => {
		const day = new Date(2026, 11, 2).toLocaleDateString([], { month: 'short', day: 'numeric' });
		expect(lastPrint([entry({ timestamp: '2026-12-02T21:40:00' })], 'cc2-1', now)?.when).toBe(day);
	});

	it('names a cancelled or failed finish, and falls back to completed for old entries', () => {
		expect(lastPrint([entry({ end_state: 'cancelled' })], 'cc2-1', now)?.result).toBe('Cancelled');
		expect(lastPrint([entry({ end_state: 'error' })], 'cc2-1', now)?.result).toBe('Error');
		expect(lastPrint([entry({ end_state: null, completed: true })], 'cc2-1', now)?.result).toBe('Completed');
		expect(lastPrint([entry({ end_state: null, completed: false })], 'cc2-1', now)?.result).toBe('');
	});

	it('leaves slots empty instead of inventing zeros', () => {
		const bare = lastPrint([entry({ print_time_s: 0, current_layer: null, total_layers: null, filament_g: 0, timestamp: undefined })], 'cc2-1', now);
		expect(bare).toMatchObject({ elapsed: null, layers: null, filament: null, when: null, filename: 'dragon.gcode' });
	});
});

describe('text on a filament swatch', () => {
	it('writes white on a dark colour and black on a light one', () => {
		expect(swatchInk('000000')).toBe('#fff');
		expect(swatchInk('#1a1a1a')).toBe('#fff');
		expect(swatchInk('ffffff')).toBe('#000');
		expect(swatchInk('#f5d33f')).toBe('#000');
	});
	it('goes by luminance, not by hue', () => {
		expect(swatchInk('#0000ff')).toBe('#fff');
		expect(swatchInk('#00ff00')).toBe('#000');
	});
	it('has no opinion on a missing or malformed colour', () => {
		expect(swatchInk(null)).toBeNull();
		expect(swatchInk('')).toBeNull();
		expect(swatchInk('blue')).toBeNull();
	});
});

describe('what a spool has left during a print (#148)', () => {
	const canvas = { active_tray: 0, trays: [{ id: 0, status: 2, material: 'PETG', name: null, brand: null, color: '#000000' }] };
	const linked = [{ tray_id: 0, spool_id: 8, name: 'Elegoo PETG Purple', vendor: 'Elegoo', material: 'PETG', color_hex: '#603BA0', remaining_g: 291.4, total_g: 1000, remaining_pct: 29, link_status: 'ok' }];

	it('shows the estimate on a Canvas slot, marked as one', () => {
		const s = slots(printer({ tray_slots: 1, canvas, tray_spools: linked, spool_estimates: { '8': 211 } }))[0];
		expect(s).toMatchObject({ grams: 211, pct: 21, estimated: true });
	});

	it.each([null, {}])("shows Spoolman's weight when there is no estimate (%o)", (spool_estimates) => {
		const s = slots(printer({ tray_slots: 1, canvas, tray_spools: linked, spool_estimates }))[0];
		expect(s).toMatchObject({ grams: 291, pct: 29 });
		expect(s.estimated).toBeFalsy();
	});

	it('shows the estimate on the one spool of a printer without a Canvas, with its Low tag', () => {
		const s = singleSpool(printer({ name: 'CC1', spool_estimates: { '1': 80 } }), [spool({ location: 'CC1' })]);
		expect(s).toMatchObject({ grams: 80, pct: 8, estimated: true, low: true, none: false });
	});
});
