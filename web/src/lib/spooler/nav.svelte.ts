// The menu, shared by the sidebar (wide screens), the slide-in menu and the
// tab bar (phones).
import { LayoutGrid, ChartColumn, Disc3, Wrench, ListOrdered, Heart, Settings, CircleUser, Plug } from '@lucide/svelte';
import { resolve } from '$app/paths';
import { page } from '$app/state';
import { live } from './live.svelte';
import { requestsBadge } from './requests';
import { requests } from './requests.svelte';
import { service } from './service.svelte';
import { pluginUi } from './plugin-ui.svelte';
import { pluginIcon } from './plugin-icons';
import { PLUGIN_PAGE_ROUTE, pluginOfPage, pluginPageQuery } from './plugin-slots';

export type NavItem = { icon: typeof LayoutGrid; label: string; href: string; active: boolean; count?: number; tab?: boolean };

// The same split as job_queue.py: the inbox waits to be sorted, the rest waits for a printer.
export const queueCounts = () => ({
	waiting: live.queue.filter((j) => ['queued', 'assigned'].includes(j.status) && !j.inbox).length,
	inbox: live.queue.filter((j) => j.status === 'queued' && j.inbox).length
});

// The page itself, or one of its subpages (Settings stays lit on /settings/printers).
const here = (href: string) => {
	const path = page.url.pathname.replace(/\/$/, '');
	const h = href.replace(/\/$/, '');
	return path === h || (h !== resolve('/').replace(/\/$/, '') && path.startsWith(h + '/'));
};
const item = (icon: NavItem['icon'], label: string, href: string, extra: Partial<NavItem> = {}): NavItem => ({ icon, label, href, active: here(href), ...extra });

export function navItems(): NavItem[] {
	const q = queueCounts();
	// A page whose feature is switched off is left out, as in the current frontend.
	const on = (feature: string, x: NavItem) => (live.enabled(feature) ? [x] : []);
	return [
		item(LayoutGrid, 'Printers', resolve('/'), { tab: true }),
		...on('job_queue', item(ListOrdered, 'Queue', resolve('/queue'), { count: q.waiting + q.inbox, tab: true })),
		// Requests also needs a permission to ask for prints or to handle them.
		...(['print.request', 'requests.manage'].some((p) => live.perms.includes(p))
			? on('print_requests', item(Heart, 'Requests', resolve('/requests'), { tab: true, count: requestsBadge(requests.list, requests.manage) || undefined }))
			: []),
		...on('spoolman', item(Disc3, 'Spools', resolve('/spools'), { tab: true, count: live.ledgerAttention || undefined })),
		...on('statistics', item(ChartColumn, 'Stats', resolve('/stats'))),
		...on('service_log', item(Wrench, 'Service', resolve('/service'), { count: service.dueTotal || undefined })),
		...pluginPages(),
		item(Settings, 'Settings', resolve('/settings'))
	];
}

// A plugin's own page (nav.page, #182): one entry per plugin, at /plugin?id=<plugin>.
function pluginPages(): NavItem[] {
	const open = page.url.pathname.replace(/\/$/, '') === resolve(PLUGIN_PAGE_ROUTE) ? pluginOfPage(page.url) : null;
	return pluginUi.of('nav.page').map((p) => ({
		icon: (pluginIcon(p.icon) ?? Plug) as NavItem['icon'],
		label: p.label ?? p.plugin_id,
		href: `${resolve(PLUGIN_PAGE_ROUTE)}${pluginPageQuery(p.plugin_id)}`,
		active: open === p.plugin_id
	}));
}

export const meItem = (): NavItem => item(CircleUser, 'Me', resolve('/me'));
