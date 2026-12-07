// Light or dark, shared with the current frontend through the same
// localStorage key: "theme" = "system" | "light" | "dark". No value means
// "system": the page follows the browser's or the operating system's setting,
// live. app.html applies it before the first paint.

export type ThemeMode = 'system' | 'light' | 'dark';

const media = () => (typeof matchMedia !== 'undefined' ? matchMedia('(prefers-color-scheme: light)') : null);

function stored(): ThemeMode {
	try {
		const v = localStorage.getItem('theme');
		return v === 'light' || v === 'dark' ? v : 'system';
	} catch {
		return 'system';
	}
}

class Theme {
	mode = $state<ThemeMode>(typeof localStorage !== 'undefined' ? stored() : 'system');
	private systemLight = $state(media()?.matches ?? false);
	/** What is showing now, after "system" is resolved. */
	light = $derived(this.mode === 'system' ? this.systemLight : this.mode === 'light');

	constructor() {
		media()?.addEventListener('change', (e) => {
			this.systemLight = e.matches;
			this.apply();
		});
	}

	set(mode: ThemeMode) {
		this.mode = mode;
		try {
			if (mode === 'system') localStorage.removeItem('theme');
			else localStorage.setItem('theme', mode);
		} catch {
			/* private mode: it still applies until reload */
		}
		this.apply();
	}

	private apply() {
		document.documentElement.classList.toggle('dark', !this.light);
	}
}

export const theme = new Theme();
