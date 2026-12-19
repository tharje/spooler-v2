import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const read = (path: string) => readFileSync(resolve(import.meta.dirname, path), 'utf8');

describe('pills and badges use sentence case', () => {
	it('capitalises the printer header pills', () => {
		const card = read('./PrinterCard.svelte');
		expect(card).toContain('Service due');
		expect(card).toContain('<span class="sm:hidden">Untested</span>');
		expect(card).toContain('fw {p.firmware_version} untested</span>');
		expect(card).not.toMatch(/>service due</);
		expect(card).not.toContain('</span>Untested');
	});

	it('has no lowercase static badge labels in settings', () => {
		const files = [
			'../../routes/settings/users/+page.svelte',
			'../../routes/settings/notifications/+page.svelte',
			'../../routes/settings/features/+page.svelte',
			'../../routes/settings/buttons/+page.svelte',
			'../../routes/settings/forensics/+page.svelte',
			'../../routes/settings/integrations/+page.svelte'
		];
		const source = files.map((path) => read(path)).join('\n');
		for (const old of [
			'Badge variant="secondary">full access', 'Badge variant="secondary">built-in',
			": 'none on'", ": 'power' : name(b.placement)", ": 'on' : 'off'",
			": 'recording' : 'saved'", "from environment variable", "ui: 'custom'"
		]) {
			expect(source).not.toContain(old);
		}
		expect(source).toContain('Full access');
		expect(source).toContain('Built-in');
		expect(source).toContain('None on');
		expect(source).toContain("'Power' : name(b.placement)");
		expect(source).toContain("'On' : 'Off'");
		expect(source).toContain("'Recording' : 'Saved'");
		expect(source).toContain('From environment variable');
		expect(source).toContain("ui: 'Custom'");
	});
});
