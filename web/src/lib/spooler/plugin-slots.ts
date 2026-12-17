// The plugin slot registry (#182, docs/frontend-compatibility.md §1): the one place
// that says, for each slot name, which components it may hold, where Spooler shows
// it, and what a button in it is pressed for. Nothing else maps a slot name: the
// parser asks here what a slot may hold, the store asks what a press carries, and
// the menu and the plugin page ask here where a plugin's page lives.
import type { UIComponent, UIItem } from './plugin-ui';

type Entry = {
	/** The components the slot may hold (guide/docs/plugins.md, "UI slots"). */
	components: readonly UIComponent['component'][];
	/** Where Spooler shows it. */
	shown: string;
	/** The context a button in it is pressed with, from the item's key. */
	context: (key: string) => Record<string, string>;
};

const none = () => ({});

export const SLOTS = {
	'settings.plugin': { components: ['kv', 'table', 'button'], shown: 'Settings → Plugins, under the plugin (PluginSettings)', context: none },
	'nav.page': { components: ['kv', 'table', 'button', 'progress', 'text'], shown: 'a menu entry, and its page at /plugin?id=<plugin>', context: none },
	// Drawn once the printer card and print page are on v3 (after the next dev→v3 merge, #182).
	'printer.card.actions': { components: ['button'], shown: 'the printer card, next to its buttons', context: (key) => ({ printer_id: key }) },
	'printer.card.status': { components: ['badge', 'text'], shown: 'the printer card, under the status', context: (key) => ({ printer_id: key }) },
	'print.page.facts': { components: ['kv'], shown: "a print's page, with its facts", context: (key) => ({ print_id: key }) },
	'print.page.section': { components: ['kv', 'table', 'button', 'progress', 'text'], shown: "a print's page, as a section of its own", context: (key) => ({ print_id: key }) }
} satisfies Record<string, Entry>;

export type Slot = keyof typeof SLOTS;

export function isSlot(name: string): name is Slot {
	return Object.hasOwn(SLOTS, name);
}

/** The components a slot may hold; anything else in it is skipped. */
export function slotComponents(slot: Slot): readonly string[] {
	return SLOTS[slot].components;
}

/** The body of POST /api/plugins/<id>/actions/<key> for a button in this item. */
export function actionBody(item: Pick<UIItem, 'slot' | 'key'>): Record<string, string> {
	return SLOTS[item.slot].context(item.key);
}

// nav.page: where a plugin's own page lives. The route is resolved by the caller.
export const PLUGIN_PAGE_ROUTE = '/plugin';
export const pluginPageQuery = (pluginId: string) => `?id=${encodeURIComponent(pluginId)}`;
export const pluginOfPage = (url: { searchParams: { get(name: string): string | null } }): string | null => url.searchParams.get('id');
