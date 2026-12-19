import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const controls = readFileSync(resolve(import.meta.dirname, 'Controls.svelte'), 'utf8');

describe('the printer card power button', () => {
	it('is muted and disabled while a print is active', () => {
		expect(controls).toContain('const powerLocked = $derived(isActive(p));');
		expect(controls).toMatch(/disabled=\{powerLocked\}/);
	});

	it('shows a timer badge whenever auto-off is enabled, and highlights a pending switch-off', () => {
		expect(controls).toContain('const autoOffEnabled = $derived(!!power?.auto_off);');
		expect(controls).toMatch(/\{#if autoOffEnabled \|\| autoOff\}/);
		expect(controls).toContain("autoOff ? 'bg-warning text-background' : 'bg-muted text-muted-foreground'");
	});
});
