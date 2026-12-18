// Checks for the print dialog's Canvas mapping (tool in the G-code -> slot).
// Pure, so the dialog and its tests share them. Colour closeness is CIE76,
// the same measure the backend's Canvas auto-link uses (canvas_autolink.py).

export type SlotTray = { canvas_id: number; tray_id: number; type: string; color: string };
export type SlotTool = { t: number; color: string; name: string };
export type SlotChoice = { t: number; canvas_id: number; tray_id: number };

/** '#5b4bb0', '5B4BB0FF' (alpha dropped), 'f00' -> '#RRGGBB'; anything else -> null. */
export function normColour(value: string | null | undefined): string | null {
	const h = (value ?? '').trim().replace(/^#/, '').toUpperCase();
	if (/^[0-9A-F]{3}$/.test(h)) return `#${[...h].map((c) => c + c).join('')}`;
	if (/^[0-9A-F]{6}([0-9A-F]{2})?$/.test(h)) return `#${h.slice(0, 6)}`;
	return null;
}

type Lab = [number, number, number];

function lab(colour: string): Lab | null {
	const c = normColour(colour);
	if (!c) return null;
	const lin = [1, 3, 5]
		.map((i) => parseInt(c.slice(i, i + 2), 16) / 255)
		.map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
	const [r, g, b] = lin;
	const xyz = [(r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047, r * 0.2126 + g * 0.7152 + b * 0.0722, (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883];
	const [fx, fy, fz] = xyz.map((t) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116));
	return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}

/** CIE76 difference (0 = the same); Infinity when either colour can't be read. */
export function colourDistance(a: string, b: string): number {
	const x = lab(a), y = lab(b);
	return x && y ? Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]) : Infinity;
}

/** The plain name a person would give a colour: black, white or grey when it
 * has little colour (CIE76 chroma), else a hue named by the familiar HSL wheel. */
export function colourName(colour: string): string | null {
	const c = normColour(colour), l = lab(colour);
	if (!c || !l) return null;
	const [L, a, b] = l;
	if (Math.hypot(a, b) < 12) return L < 20 ? 'black' : L > 90 ? 'white' : 'grey';
	const [r, g, bl] = [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16) / 255);
	const max = Math.max(r, g, bl), min = Math.min(r, g, bl), d = max - min;
	const light = (max + min) / 2;
	let h = max === r ? ((g - bl) / d + 6) % 6 : max === g ? (bl - r) / d + 2 : (r - g) / d + 4;
	h *= 60;
	if (h < 15 || h >= 345) return 'red';
	if (h < 45) return light < 0.35 ? 'brown' : 'orange';
	if (h < 70) return 'yellow';
	if (h < 170) return 'green';
	if (h < 200) return 'cyan';
	if (h < 255) return 'blue';
	if (h < 290) return 'purple';
	return 'pink';
}

// More than this apart (CIE76) is a clearly different colour: grey #BCBCBC
// against white is about 24, black against #161616 about 8, two reds 10-15.
export const CLEARLY_DIFFERENT = 20;

// A missing or unreadable colour ranks after any real one, but stays a number
// so slots can still be sorted.
const UNKNOWN_COLOUR = 500;
const OTHER_MATERIAL = 1000;

/** How badly a slot fits a tool, for the dialog's automatic choice (lower is
 * better): a different material first, then the colour, by the measure the
 * warnings use. */
export function slotFit(tool: SlotTool, tray: SlotTray): number {
	const d = colourDistance(tool.color, tray.color);
	return (Number.isFinite(d) ? d : UNKNOWN_COLOUR) + (tool.name && tray.type && tool.name !== tray.type ? OTHER_MATERIAL : 0);
}

function names(want: string, has: string): [string, string] | null {
	const a = colourName(want), b = colourName(has);
	if (!a || !b) return null;
	if (a !== b) return [a, b];
	const la = lab(want)![0], lb = lab(has)![0];
	return la < lb ? [`dark ${a}`, `light ${b}`] : [`light ${a}`, `dark ${b}`];
}

/** What looks wrong in a full mapping: a slot used twice, a different
 * material, or a clearly different colour. */
export function slotWarnings(tools: SlotTool[], map: SlotChoice[], trays: SlotTray[]): string[] {
	const msgs: string[] = [];
	const seen = new Set<string>();
	for (const c of map) {
		const key = `${c.canvas_id}:${c.tray_id}`;
		if (seen.has(key)) msgs.push(`Slot ${c.tray_id + 1} is used for more than one colour.`);
		seen.add(key);
		const tr = trays.find((x) => x.canvas_id === c.canvas_id && x.tray_id === c.tray_id);
		const tool = tools.find((x) => x.t === c.t);
		if (!tr || !tool) continue;
		if (tool.name && tr.type && tool.name !== tr.type) msgs.push(`T${c.t + 1} wants ${tool.name}, slot ${c.tray_id + 1} holds ${tr.type}.`);
		if (colourDistance(tool.color, tr.color) > CLEARLY_DIFFERENT) {
			const n = names(tool.color, tr.color);
			if (n) msgs.push(`T${c.t + 1} is ${n[0]}, slot ${c.tray_id + 1} holds ${n[1]}.`);
		}
	}
	return msgs;
}

/** Pick a Canvas slot string ("canvas:tray" or "auto") per tool.
 *
 * `manual` holds the user's explicit picks by tool number ("auto" included);
 * everything else is auto-ranked. Manual picks are reserved first so an
 * automatic choice for another tool never steals a slot the user picked.
 * Recompute this when trays/file info change without losing manual choices. */
export function slotChoices(tools: SlotTool[], trays: SlotTray[], manual: Record<string, string> = {}): string[] {
	const valid = new Set(trays.map((tr) => `${tr.canvas_id}:${tr.tray_id}`));
	const out = tools.map((tool) => {
		const saved = manual[String(tool.t)];
		if (saved === 'auto') return 'auto';
		return saved && valid.has(saved) ? saved : '';
	});
	const used = new Set(out.filter((v) => v && v !== 'auto'));
	tools.forEach((tool, i) => {
		if (out[i]) return;
		const ranked = trays.map((tr) => ({ tr, d: slotFit(tool, tr) })).sort((a, b) => a.d - b.d);
		const pick = (ranked.find((r) => !used.has(`${r.tr.canvas_id}:${r.tr.tray_id}`)) ?? ranked[0])?.tr;
		if (pick) {
			const key = `${pick.canvas_id}:${pick.tray_id}`;
			out[i] = key;
			used.add(key);
		} else out[i] = 'auto';
	});
	return out;
}

/**
 * The choices the print dialog shows.
 *
 * A file with no colour map still gets one row, and a slot picked on it by hand
 * has to survive the dialog rebuilding its choices as the printer's status
 * arrives, the same way a pick on a mapped tool does. That row stays on Auto
 * until then: picking a slot for a colourless file by itself is the Auto
 * handling left open in #380, not part of this fix. */
export function printChoices(tools: SlotTool[], trays: SlotTray[], manual: Record<string, string> = {}, noColours = false): string[] {
	if (!noColours) return slotChoices(tools, trays, manual);
	const valid = new Set(trays.map((tr) => `${tr.canvas_id}:${tr.tray_id}`));
	return tools.map((tool) => {
		const saved = manual[String(tool.t)];
		return saved && saved !== 'auto' && valid.has(saved) ? saved : 'auto';
	});
}
