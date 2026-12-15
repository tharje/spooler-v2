// Keys for a slicer (#145): a queue key ('upload') works on the OctoPrint
// address for any printer, or as a Moonraker printer when it is bound to one;
// a direct key ('print.start') is always bound to one printer that can take
// files. The printer comes from the key because Orca's filament sync drops
// any path in the address.
import type { Printer } from './types';

export type PrinterChoice = { id: string; name: string; disabled: boolean };

export function printerChoices(printers: Record<string, Printer>, scope: string): PrinterChoice[] {
	if (scope !== 'upload' && scope !== 'print.start') return [];
	const choices = Object.values(printers).map((p) => {
		const canTake = (p.capabilities ?? []).includes('upload');
		const disabled = scope === 'print.start' && !canTake;
		return { id: p.id, name: disabled ? `${p.name} (can’t receive files)` : p.name, disabled };
	});
	return scope === 'upload' ? [{ id: '', name: 'Any printer (OctoPrint address)', disabled: false }, ...choices] : choices;
}

export function isMoonrakerKey(t: { scope: string; printers?: string[] | '*' | null }): boolean {
	return (t.scope === 'upload' || t.scope === 'print.start') && Array.isArray(t.printers) && t.printers.length === 1;
}
