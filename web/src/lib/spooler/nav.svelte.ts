// The menu, shared by the sidebar (wide screens), the slide-in menu and the
// tab bar (phones).
import { LayoutGrid, ChartColumn, Disc3, Wrench, ListOrdered, Heart, Settings } from '@lucide/svelte';
import { live } from './live.svelte';

export type NavItem = { icon: typeof LayoutGrid; label: string; active?: boolean; count?: number; tab?: boolean };

// The same split as job_queue.py: the inbox waits to be sorted, the rest waits for a printer.
export const queueCounts = () => ({
	waiting: live.queue.filter((j) => ['queued', 'assigned'].includes(j.status) && !j.inbox).length,
	inbox: live.queue.filter((j) => j.status === 'queued' && j.inbox).length
});

export function navItems(): NavItem[] {
	const q = queueCounts();
	return [
		{ icon: LayoutGrid, label: 'Printers', active: true, tab: true },
		{ icon: ListOrdered, label: 'Queue', count: q.waiting + q.inbox, tab: true },
		{ icon: Heart, label: 'Requests', tab: true },
		{ icon: Disc3, label: 'Spools', tab: true },
		{ icon: ChartColumn, label: 'Stats' },
		{ icon: Wrench, label: 'Service' },
		{ icon: Settings, label: 'Settings' }
	];
}
