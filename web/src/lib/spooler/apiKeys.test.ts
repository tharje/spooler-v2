import { describe, expect, it } from 'vitest';
import { canRotate, rotatedTokens, type ApiKey } from './apiKeys';

const key = (id: string, expires_at?: string | null): ApiKey => ({
	id,
	name: id,
	scope: 'read',
	hint: 'spl_k…',
	created: '2026-12-17T10:00:00',
	expires_at
});

describe('rotatedTokens', () => {
	it('replaces the old key in place with its expiring record and appends the replacement', () => {
		const old = key('a');
		const other = key('b');
		const previous = key('a', '2026-12-18T10:00:00');
		const replacement = key('c', null);

		const result = rotatedTokens([old, other], 'a', previous, replacement);

		expect(result.map((t) => t.id)).toEqual(['a', 'b', 'c']);
		expect(result[0].expires_at).toBe('2026-12-18T10:00:00');
		expect(result[2].expires_at).toBeNull();
		expect(old.expires_at).toBeUndefined();
	});
});

describe('canRotate', () => {
	it('hides Rotate once a key is in its overlap window', () => {
		expect(canRotate(key('a', null))).toBe(true);
		expect(canRotate(key('a', '2026-12-18T10:00:00Z'))).toBe(false);
	});
});
