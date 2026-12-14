import type { Printer } from './types';

/** The advanced-control panel needs the feature, the permission, and a
 * printer that reports a control capability (the server computes
 * `control_available` from the capability registry). */
export function controlAvailable(p: Printer, enabled: boolean, perms: string[]): boolean {
	return enabled && perms.includes('printer.advanced') && p.control_available === true;
}
