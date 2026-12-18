// Plugin UI (#182, contract 1): what plugins put on Spooler's pages, as plain
// data the server has already validated and filtered for this user
// (plugins/ui.py, GET /api/ui and the ui_update message). The frontend draws
// it with its own components and never as HTML. What this build does not
// know (another contract, a new slot, component, icon or tone) is skipped, so
// a newer server cannot break the page.
// The settings form (§7, GET /api/plugins/<id>/settings) is here too.
// These shapes are written by hand until the API types are generated (#184).

import { actionBody, isSlot, slotComponents, type Slot } from './plugin-slots';

export { actionBody };
export const CONTRACT = 1;

export type { Slot } from './plugin-slots';

export type Tone = 'neutral' | 'info' | 'success' | 'warning' | 'danger';

export type UIComponent =
	| { component: 'text'; data: { text: string; tone?: Tone; icon?: string; href?: string } }
	| { component: 'badge'; data: { text: string; tone?: Tone; icon?: string } }
	| { component: 'kv'; data: { rows: { label: string; value: string }[] } }
	| { component: 'table'; data: { columns: string[]; rows: string[][] } }
	| { component: 'progress'; data: { percent: number; label?: string; text?: string } }
	| { component: 'button'; data: { label: string; action: string; icon?: string; confirm?: string } };

export type UIItem = {
	slot: Slot;
	plugin_id: string;
	/** "main", a printer id or a print id, by slot. */
	key: string;
	permission: string;
	/** nav.page only: the menu entry. */
	label?: string;
	icon?: string;
	components: UIComponent[];
};

const TONES = new Set<string>(['neutral', 'info', 'success', 'warning', 'danger']);

/** How a tone looks: as text, and as a badge. Plugin items and plugin states share them. */
export const TONE_TEXT: Record<Tone, string> = {
	neutral: 'text-foreground',
	info: 'text-info',
	success: 'text-success',
	warning: 'text-warning',
	danger: 'text-danger'
};
export const TONE_BADGE: Record<Tone, string> = {
	neutral: 'bg-secondary text-secondary-foreground',
	info: 'bg-info/15 text-info',
	success: 'bg-success/15 text-success',
	warning: 'bg-warning/15 text-warning',
	danger: 'bg-danger/15 text-danger'
};

// plugins/ui.py ICONS; plugin-icons.ts draws them.
export const ICONS = [
	'activity', 'bell', 'bug', 'camera', 'check', 'circle-alert', 'clock', 'cog',
	'droplet', 'external-link', 'file-text', 'film', 'flame', 'folder-open', 'gauge',
	'image', 'info', 'layers', 'lightbulb', 'link', 'minus', 'package', 'pause',
	'play', 'plug', 'power', 'refresh-cw', 'search', 'shield', 'sliders-horizontal',
	'sparkles', 'square', 'thermometer', 'timer', 'trash-2', 'triangle-alert', 'upload',
	'video', 'wind', 'wrench', 'zap'
] as const;
const ICON_SET = new Set<string>(ICONS);

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

function component(raw: unknown, allowed: readonly string[]): UIComponent | null {
	if (!isRecord(raw) || typeof raw.component !== 'string' || !allowed.includes(raw.component) || !isRecord(raw.data)) return null;
	const data: Record<string, unknown> = { ...raw.data };
	if ('icon' in data && !ICON_SET.has(String(data.icon))) delete data.icon;
	if ('tone' in data && !TONES.has(String(data.tone))) delete data.tone;
	return { component: raw.component, data } as UIComponent;
}

/** The items of a /api/ui answer or a ui_update message this build can draw. */
export function parseSnapshot(raw: unknown): UIItem[] {
	if (!isRecord(raw) || raw.contract !== CONTRACT || !Array.isArray(raw.slots)) return [];
	const items: UIItem[] = [];
	for (const s of raw.slots) {
		if (!isRecord(s) || typeof s.slot !== 'string' || !isSlot(s.slot)) continue;
		if (typeof s.plugin_id !== 'string' || typeof s.key !== 'string') continue;
		const slot = s.slot;
		const components = (Array.isArray(s.components) ? s.components : [])
			.map((c) => component(c, slotComponents(slot)))
			.filter((c): c is UIComponent => c !== null);
		const item: UIItem = { slot, plugin_id: s.plugin_id, key: s.key, permission: String(s.permission ?? ''), components };
		if (typeof s.label === 'string') item.label = s.label;
		if (typeof s.icon === 'string' && ICON_SET.has(s.icon)) item.icon = s.icon;
		items.push(item);
	}
	return items;
}

/** The items of one slot, for one printer or print when key is given. */
export function itemsFor(items: UIItem[], slot: Slot, key?: string): UIItem[] {
	return items.filter((i) => i.slot === slot && (key === undefined || i.key === key));
}

/** The rows of every kv component in the items, in order (print facts). */
export function kvRows(items: UIItem[]): { label: string; value: string }[] {
	return items.flatMap((item) =>
		item.components.flatMap((c) => (c.component === 'kv' ? c.data.rows : []))
	);
}

/** A link a plugin gives: http(s) opens outside Spooler, a /path inside it. */
export function isExternal(href: string): boolean {
	return /^https?:\/\//i.test(href);
}

// ── the settings form (§7) ───────────────────────────────────────────────────

export type FieldType = 'string' | 'url' | 'int' | 'float' | 'bool' | 'choice' | 'password';
export type Condition = { field: string; equals?: unknown; in?: unknown[] };
export type Value = string | number | boolean | null;

export type SettingsField = {
	key: string;
	label: string;
	type: FieldType;
	help: string;
	placeholder: string;
	required: boolean;
	group: string | null;
	visible_if: Condition[];
	choices?: string[];
	min?: number;
	max?: number;
	default?: Value;
	/** A public field's value (stored, else its default). */
	value?: Value;
	/** A password field: whether a secret is saved, never the secret. */
	set?: boolean;
	error?: string | null;
	min_length?: number;
	max_length?: number;
};

export type PluginView = {
	id: string;
	name: string;
	version: string;
	state: string;
	error: string | null;
	schema: number | null;
	groups: { key: string; label: string; description: string }[];
	fields: SettingsField[];
	actions: { key: string; label: string; fields: string[] }[];
	notify?: {
		enabled: boolean;
		burst: number;
		per_hour: number;
		templates: { id: string; event: string; label: string; description: string; priority: string }[];
	} | null;
};

export type RefusedPlugin = { directory: string; state: string; error: string };

/** visible_if: every condition must hold against the form's current values,
 *  read as their fields' types (a number input gives "5", the manifest says 5). */
export function fieldVisible(field: SettingsField, values: Record<string, unknown>, fields: SettingsField[] = []): boolean {
	const valueOf = (key: string) => {
		const other = fields.find((x) => x.key === key);
		return other ? typed(other, values[key]) : values[key];
	};
	return field.visible_if.every((c) => (c.in ? c.in.includes(valueOf(c.field)) : valueOf(c.field) === c.equals));
}

/** A form value as the field's type: inputs give strings, the server wants numbers.
 *  A switch never touched has no value (null), like an empty field. */
export function typed(field: SettingsField, v: unknown): Value {
	if (field.type === 'bool') return v === null || v === undefined ? null : Boolean(v);
	if (field.type === 'int' || field.type === 'float') {
		if (v === '' || v === null || v === undefined) return null;
		const n = Number(v);
		return Number.isFinite(n) ? n : (v as string);
	}
	// the form shows an unset choice as '': that is no value, never an empty choice
	if (field.type === 'choice' && v === '') return null;
	return v === undefined ? null : (v as Value);
}

/** The PATCH body: changed public values, typed passwords, and the keys to clear.
 *  A blank password means "leave it as it is"; a password typed after Clear is the
 *  new one, so it is sent and not cleared. A stored value emptied in the form (an
 *  optional choice set to —, a number deleted) is cleared, never sent as null. */
export function settingsPatch(fields: SettingsField[], form: Record<string, unknown>, clear: string[]): { values: Record<string, Value>; clear: string[] } {
	const values: Record<string, Value> = {};
	const emptied: string[] = [];
	const typedSecret = (key: string) => typeof form[key] === 'string' && form[key] !== '';
	for (const field of fields) {
		if (!(field.key in form)) continue;
		if (field.type === 'password') {
			if (typedSecret(field.key)) values[field.key] = form[field.key] as string;
			continue;
		}
		if (clear.includes(field.key)) continue;
		const v = typed(field, form[field.key]);
		if (v === (field.value ?? null)) continue;
		if (v === null) emptied.push(field.key);
		else values[field.key] = v;
	}
	return { values, clear: [...new Set([...clear, ...emptied])].filter((key) => !(key in values)) };
}

/** The values a settings action is run with: the form as it stands (saved or
 *  not), for the fields the action names. A blank password means the saved one;
 *  any other empty field has no value and passes null (guide/docs/plugins.md §7). */
export function actionValues(fields: SettingsField[], form: Record<string, unknown>, action: { fields: string[] }): Record<string, Value> {
	const out: Record<string, Value> = {};
	for (const key of action.fields) {
		const field = fields.find((x) => x.key === key);
		if (!field || !(key in form)) continue;
		const v = field.type === 'password' ? String(form[key] ?? '') : typed(field, form[key]);
		out[key] = v === '' && field.type !== 'password' ? null : v;
	}
	return out;
}
