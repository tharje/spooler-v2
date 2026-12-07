import tailwindcss from '@tailwindcss/vite';
import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

export default defineConfig({
	// In development, the API goes to a running Spooler (see README).
	server: {
		proxy: {
			'/api': process.env.SPOOLER_URL ?? 'http://localhost:8080',
			'/changelog.json': process.env.SPOOLER_URL ?? 'http://localhost:8080'
		}
	},
	plugins: [
		tailwindcss(),
		sveltekit({
			compilerOptions: {
				// Force runes mode for the project, except for libraries. Can be removed in svelte 6.
				runes: ({ filename }) =>
					filename.split(/[/\\]/).includes('node_modules') ? undefined : true
			},

			adapter: adapter(),
			// Spooler serves the build at /new/ next to the current frontend (http_handler.py).
			// Absolute asset paths, so the index.html fallback for app routes finds them.
			paths: { base: '/new', relative: false },
			alias: { '$lib': 'src/lib' }
		})
	]
});
