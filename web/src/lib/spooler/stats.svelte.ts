// What the Stats page shows, kept while you open a print and come back:
// the tab, the period, the printer, the search and the chart's settings,
// and the numbers /api/stats gave for them.
import { statsPeriod, statsQuery, type Metric, type Period, type Range, type Stats } from './stats';

class StatsView {
	tab = $state<'overview' | 'prints'>('overview');
	range = $state<Range>('30');
	custom = $state<Period>({ from: '', to: '' });
	printer = $state('');
	search = $state('');
	metric = $state<Metric>('grams');
	view = $state<'chart' | 'table'>('chart');

	data = $state<Stats | null>(null);
	loading = $state(false);
	failed = $state(false);

	period = $derived(statsPeriod(this.range, this.custom));
	query = $derived(statsQuery(this.period, this.printer));

	async load() {
		this.loading = true;
		const q = this.query;
		const r = await fetch('/api/stats' + (q ? `?${q}` : '')).catch(() => null);
		if (q !== this.query) return; // the filters changed while it loaded; that load wins
		this.loading = false;
		this.failed = !r?.ok;
		if (r?.ok) this.data = await r.json();
	}

	/** Custom starts as the last 30 days, until other dates are picked. */
	pickRange(r: Range) {
		if (r === 'custom' && !this.custom.from) this.custom = statsPeriod('30', null);
		this.range = r;
	}
}

export const stats = new StatsView();
