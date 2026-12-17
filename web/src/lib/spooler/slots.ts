// Checks for the print dialog's Canvas mapping (tool in the G-code -> slot).
// Pure, so the dialog and its tests share them.

export type SlotTray = { canvas_id: number; tray_id: number; type: string; color: string };
export type SlotTool = { t: number; color: string; name: string };
export type SlotChoice = { t: number; canvas_id: number; tray_id: number };

export function rgb(hex: string): [number, number, number] | null {
	const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
	if (!m) return null;
	const n = parseInt(m[1], 16);
	return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

export function colourDistance(a: string, b: string): number {
	const x = rgb(a), y = rgb(b);
	return x && y ? Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]) : 1e6;
}

/** The plain name a person would give a colour: black, white, grey or a hue. */
export function colourName(hex: string): string | null {
	const c = rgb(hex);
	if (!c) return null;
	const [r, g, b] = c.map((v) => v / 255);
	const max = Math.max(r, g, b), min = Math.min(r, g, b);
	const l = (max + min) / 2;
	const s = max === min ? 0 : (max - min) / (1 - Math.abs(2 * l - 1));
	if (l < 0.12) return 'black';
	if (l > 0.92) return 'white';
	if (s < 0.15) return 'grey';
	let h = 0;
	if (max === r) h = ((g - b) / (max - min) + 6) % 6;
	else if (max === g) h = (b - r) / (max - min) + 2;
	else h = (r - g) / (max - min) + 4;
	h *= 60;
	if (h < 15 || h >= 345) return 'red';
	if (h < 45) return l < 0.35 ? 'brown' : 'orange';
	if (h < 70) return 'yellow';
	if (h < 170) return 'green';
	if (h < 200) return 'cyan';
	if (h < 255) return 'blue';
	if (h < 290) return 'purple';
	return 'pink';
}

// Below this RGB distance two colours pass even if their names differ
// (black next to a dark grey, an orange-red next to a red).
const CLOSE_ENOUGH = 150;

/** What looks wrong in a full mapping: a slot used twice, a different
 * material, or a clearly different colour. */
export function slotWarnings(tools: SlotTool[], map: SlotChoice[], trays: SlotTray[]): string[] {
	const msgs: string[] = [];
	const seen = new Set<number>();
	map.forEach((c, i) => {
		const tr = trays.find((x) => x.canvas_id === c.canvas_id && x.tray_id === c.tray_id);
		if (seen.has(c.tray_id)) msgs.push(`Slot ${c.tray_id + 1} is used for more than one colour.`);
		seen.add(c.tray_id);
		const tool = tools[i];
		if (!tr || !tool) return;
		if (tool.name && tr.type && tool.name !== tr.type) msgs.push(`T${c.t + 1} wants ${tool.name}, slot ${c.tray_id + 1} holds ${tr.type}.`);
		const want = colourName(tool.color), has = colourName(tr.color);
		if (want && has && want !== has && colourDistance(tool.color, tr.color) > CLOSE_ENOUGH)
			msgs.push(`T${c.t + 1} is ${want}, slot ${c.tray_id + 1} holds ${has}.`);
	});
	return msgs;
}
