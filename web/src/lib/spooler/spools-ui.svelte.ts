// What the spool page keeps while the app is open, as _spoolView in
// the previous interface: the search, the material, "low / empty", and which stacks are open.
import { SvelteSet } from 'svelte/reactivity';

class SpoolsUi {
	q = $state('');
	material = $state('');
	low = $state(false);
	open = new SvelteSet<string>();
}

export const spoolsUi = new SpoolsUi();
