// The permission each settings page's own API demands (http_handler.py answers 403 without it).
// The overview tiles and the page guard both read this, so they cannot disagree.
const NEEDS: Record<string, string> = {
	'/settings/users': 'users.manage',
	'/settings/api': 'apitokens.manage',
	'/settings/backup': 'backup.manage',
	'/settings/integrations': 'settings.manage',
	'/settings/plugins': 'settings.manage',
	'/settings/forensics': 'maintenance'
};

export function settingsNeeds(pathname: string): string | null {
	const path = pathname.replace(/\/+$/, '');
	for (const [page, perm] of Object.entries(NEEDS)) if (path === page || path.startsWith(page + '/')) return perm;
	return null;
}

export function canOpenSettings(pathname: string, perms: string[]): boolean {
	const need = settingsNeeds(pathname);
	return need === null || perms.includes(need);
}
