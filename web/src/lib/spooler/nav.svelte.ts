// The menu, shared by the sidebar (wide screens), the slide-in menu and the
// tab bar (phones). A page that isn't in the new frontend yet opens in the
// current one (public/, which takes the page from the #hash), so no menu item
// is dead while the pages move over one by one.
import { LayoutGrid, ChartColumn, Disc3, Wrench, ListOrdered, Heart, Settings, CircleUser } from '@lucide/svelte';
import { resolve } from '$app/paths';
import { page } from '$app/state';
import { live } from './live.svelte';
import { requestsBadge } from './requests';
import { requests } from './requests.svelte';
import { service } from './service.svelte';

export type NavItem = { icon: typeof LayoutGrid; label: string; href: string; old: boolean; active: boolean; count?: number; tab?: boolean };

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
const item = (icon: NavItem['icon'], label: string, href: string, extra: Partial<NavItem> = {}): NavItem => ({ icon, label, href, old: false, active: here(href), ...extra });
const oldPage = (icon: NavItem['icon'], label: string, hash: string, extra: Partial<NavItem> = {}): NavItem => ({ icon, label, href: `/#${hash}`, old: true, active: false, ...extra });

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
		item(Settings, 'Settings', resolve('/settings'))
	];
}

export const meItem = (): NavItem => item(CircleUser, 'Me', resolve('/me'));
