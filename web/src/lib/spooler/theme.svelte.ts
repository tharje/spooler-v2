// Light or dark, shared with the current frontend: the same localStorage key
// ("theme" = "light" | "dark"), so the choice carries over between the two.
// Dark is the default, as before. app.html applies it before the first paint.

class Theme {
	light = $state(typeof localStorage !== 'undefined' && localStorage.getItem('theme') === 'light');

	set(light: boolean) {
		this.light = light;
		try {
			localStorage.setItem('theme', light ? 'light' : 'dark');
		} catch {
			/* private mode: it still applies until reload */
		}
		document.documentElement.classList.toggle('dark', !light);
	}
}

export const theme = new Theme();
