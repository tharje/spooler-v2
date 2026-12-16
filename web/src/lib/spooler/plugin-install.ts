// Plugin install from a .zip (#324): the check/preview response and the words
// the Settings → Plugins page shows before the admin confirms.

export type InstallManifest = {
	id: string;
	name: string;
	version: string;
	api_version: number;
	requires: string[];
	entry: string;
	has_settings: boolean;
	checks: string[];
};

export type InstallUIEntry = {
	slot: string;
	label: string;
	permission: string;
	action?: string;
	when?: string;
	icon?: string;
	confirm?: string;
};

export type InstallActivation = {
	supported: string[];
	unsupported: { printer_id: string; missing: string[] }[];
	none: boolean;
};

export type InstallAsks = {
	capabilities: string[];
	plugin_requires: string[];
	activation: InstallActivation;
	ui: InstallUIEntry[];
	permissions: string[];
};

export type InstallPreview = {
	token: string;
	manifest: InstallManifest;
	asks: InstallAsks;
	upgrade_from: string | null;
	downgrade: boolean;
	reinstall: boolean;
	expires_in_s: number;
};

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);

/** Validate enough of `POST /api/plugins/install` for the confirm dialog. */
export function parseInstallPreview(raw: unknown): InstallPreview | null {
	if (!isRecord(raw) || typeof raw.token !== 'string' || !isRecord(raw.manifest) || !isRecord(raw.asks)) return null;
	const m = raw.manifest;
	const a = raw.asks;
	if (typeof m.id !== 'string' || typeof m.name !== 'string' || typeof m.version !== 'string' || typeof m.api_version !== 'number') return null;
	const activation = isRecord(a.activation) ? a.activation : {};
	const unsupported: { printer_id: string; missing: string[] }[] = [];
	if (Array.isArray(activation.unsupported)) {
		for (const item of activation.unsupported) {
			if (isRecord(item) && typeof item.printer_id === 'string') unsupported.push({ printer_id: item.printer_id, missing: strings(item.missing) });
		}
	}
	const ui: InstallUIEntry[] = [];
	if (Array.isArray(a.ui)) {
		for (const item of a.ui) {
			if (!isRecord(item) || typeof item.slot !== 'string' || typeof item.label !== 'string' || typeof item.permission !== 'string') continue;
			const entry: InstallUIEntry = { slot: item.slot, label: item.label, permission: item.permission };
			for (const key of ['action', 'when', 'icon', 'confirm'] as const) if (typeof item[key] === 'string') entry[key] = item[key] as string;
			ui.push(entry);
		}
	}
	return {
		token: raw.token,
		manifest: {
			id: m.id, name: m.name, version: m.version, api_version: m.api_version,
			requires: strings(m.requires), entry: typeof m.entry === 'string' ? m.entry : '',
			has_settings: m.has_settings === true, checks: strings(m.checks)
		},
		asks: {
			capabilities: strings(a.capabilities),
			plugin_requires: strings(a.plugin_requires),
			activation: {
				supported: strings(activation.supported),
				unsupported,
				none: activation.none === true
			},
			ui,
			permissions: strings(a.permissions)
		},
		upgrade_from: typeof raw.upgrade_from === 'string' ? raw.upgrade_from : null,
		downgrade: raw.downgrade === true,
		reinstall: raw.reinstall === true,
		expires_in_s: typeof raw.expires_in_s === 'number' ? raw.expires_in_s : 0
	};
}

export function installHeading(p: InstallPreview): string {
	const name = p.manifest.name;
	if (p.upgrade_from == null) return `Install ${name} ${p.manifest.version}`;
	if (p.reinstall) return `Reinstall ${name} ${p.manifest.version}`;
	if (p.downgrade) return `Downgrade ${name} ${p.upgrade_from} → ${p.manifest.version}`;
	return `Upgrade ${name} ${p.upgrade_from} → ${p.manifest.version}`;
}

export function installAction(p: InstallPreview): string {
	if (p.upgrade_from == null) return 'Install';
	if (p.reinstall) return 'Reinstall';
	return p.downgrade ? 'Downgrade' : 'Upgrade';
}

const SLOT_WORDS: Record<string,string> = {
	'nav.page': 'Adds a page to the menu',
	'printer.card.actions': 'Adds buttons to the printer card'
};

export function uiEntryText(e: InstallUIEntry): string {
	const where = SLOT_WORDS[e.slot] ?? `Adds a ${e.slot} item`;
	return `${where}: “${e.label}”`;
}

const PERMISSION_WORDS: Record<string,string> = {
	view: 'see printers and history',
	'print.queue': 'add prints to the queue',
	'print.start': 'start prints',
	'print.request': 'ask for prints',
	'requests.manage': 'manage print requests',
	'job.cancel_own': 'cancel own jobs',
	'job.cancel_any': "cancel anyone's jobs",
	'queue.manage': 'reorder the print queue',
	'printer.control': 'control printers',
	'printer.advanced': 'advanced printer controls',
	'history.edit': 'edit print labels',
	'filament.manage': 'manage filament',
	'settings.manage': 'change settings',
	'printers.manage': 'manage printers',
	'notify.channels': 'set up own notification channels',
	'maintenance': 'run service tasks and diagnostics',
	'backup.manage': 'back up and restore',
	'apitokens.manage': 'manage API keys',
	'users.manage': 'manage users and roles',
	'plugins.install': 'install and remove plugins'
};

export function permissionText(key: string): string {
	const words = PERMISSION_WORDS[key];
	return words ? `${words} (${key})` : key;
}
