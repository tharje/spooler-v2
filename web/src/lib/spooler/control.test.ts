import { describe, expect, it } from 'vitest';
import { controlAvailable } from './control';
import type { Printer } from './types';

const printer = (capabilities: string[], control_available: boolean) =>
	({ capabilities, control_available }) as unknown as Printer;

describe('controlAvailable', () => {
	it('a printer with only upload and layer gets no control panel', () => {
		expect(controlAvailable(printer(['upload', 'layer'], false), true, ['printer.advanced'])).toBe(false);
	});

	it('a printer with a control capability opens it', () => {
		expect(controlAvailable(printer(['upload', 'temp_nozzle'], true), true, ['printer.advanced'])).toBe(true);
	});

	it('needs the feature and the permission', () => {
		expect(controlAvailable(printer(['temp_nozzle'], true), false, ['printer.advanced'])).toBe(false);
		expect(controlAvailable(printer(['temp_nozzle'], true), true, [])).toBe(false);
	});
});
