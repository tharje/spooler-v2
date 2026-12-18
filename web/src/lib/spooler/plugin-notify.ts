// Plugin notifications metadata and event maps for Settings → Notifications
// (#144 §8): the shapes GET /api/notification-settings and
// GET /api/my-notifications return, and what each save posts back.

export type PluginTemplate = {
	id: string;
	event: string;
	label: string;
	description: string;
	priority: string;
	enabled: boolean;
};

export type PluginNotify = {
	id: string;
	name: string;
	version: string;
	state: string;
	consent: boolean;
	burst: number;
	per_hour: number;
	ceiling: number;
	over_ceiling: boolean;
	templates: PluginTemplate[];
};

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** Normalise the `plugin_notifications` list from either settings response. */
export function normalizePluginNotifications(raw: unknown): PluginNotify[] {
	const list = Array.isArray(raw) ? raw.filter(isRecord) : [];
	return list.map((p) => ({
		id: String(p.id ?? ''),
		name: String(p.name ?? ''),
		version: String(p.version ?? ''),
		state: typeof p.state === 'string' ? p.state : '',
		consent: !!p.consent,
		burst: Number(p.burst ?? 0),
		per_hour: Number(p.per_hour ?? 0),
		ceiling: Number(p.ceiling ?? 0),
		over_ceiling: !!p.over_ceiling,
		templates: (Array.isArray(p.templates) ? p.templates.filter(isRecord) : [])
			.filter((t) => typeof t.id === 'string' && t.id && typeof t.event === 'string' && t.event)
			.map((t) => ({
				id: t.id as string,
				event: t.event as string,
				label: String(t.label ?? ''),
				description: typeof t.description === 'string' ? t.description : '',
				priority: typeof t.priority === 'string' ? t.priority : 'default',
				enabled: !!t.enabled
			}))
	}));
}

export function consentedPluginCount(plugins: PluginNotify[]): number {
	return plugins.filter((p) => p.consent).length;
}

/** The shared notification-settings body: core events plus one `{enabled}` per plugin template. */
export function notificationSettingsBody<T>(core: Record<string, T>, plugins: PluginNotify[]): Record<string, T | { enabled: boolean }> {
	return {
		...core,
		...Object.fromEntries(plugins.flatMap((p) => p.templates.map((t) => [t.event, { enabled: !!t.enabled }])))
	};
}

/** A user's own event choices: core booleans plus plugin template booleans. */
export function userNotificationEvents(core: Record<string, boolean>, plugins: PluginNotify[]): Record<string, boolean> {
	return {
		...core,
		...Object.fromEntries(plugins.flatMap((p) => p.templates.map((t) => [t.event, !!t.enabled])))
	};
}
