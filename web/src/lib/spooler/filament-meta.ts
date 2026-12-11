export type FilamentMeta = { brands: string[]; materials: { name: string; density: number }[] };

// The brands and materials Spoolman's catalogue knows. The server answers 403 while the
// Spoolman feature is off, so we do not ask then (that 403 showed up as a console error).
export async function loadFilamentMeta(spoolmanOn: boolean, fetcher: typeof fetch = fetch): Promise<FilamentMeta | null> {
	if (!spoolmanOn) return null;
	const r = await fetcher('/api/filament-meta').catch(() => null);
	if (!r?.ok) return null;
	const d = await r.json().catch(() => ({}));
	return { brands: d.brands ?? [], materials: d.materials ?? [] };
}
