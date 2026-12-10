/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite';
import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vite';

export default defineConfig({
	// Unit tests of the plain TypeScript (npm test); the components are checked by svelte-check.
	test: { include: ['src/**/*.test.ts'], environment: 'node' },
	// In development, the API goes to a running Spooler (see README).
	server: {
		proxy: {
			'/api': process.env.SPOOLER_URL ?? 'http://localhost:8080',
			'/changelog.json': process.env.SPOOLER_URL ?? 'http://localhost:8080',
			'/ask': process.env.SPOOLER_URL ?? 'http://localhost:8080'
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

			// SPOOLER_WEB_OUT: where scripts/build_demo.py builds the demo; else web/build.
			adapter: adapter(process.env.SPOOLER_WEB_OUT ? { pages: process.env.SPOOLER_WEB_OUT, assets: process.env.SPOOLER_WEB_OUT } : undefined),
			// Spooler serves the build at / (http_handler.py; the current frontend is at /old/).
			// Absolute asset paths, so the index.html fallback for app routes finds them.
			// SPOOLER_BASE: the demo on GitHub Pages lives at /spooler-v2/demo (scripts/build_demo.py).
			paths: { base: (process.env.SPOOLER_BASE ?? '') as '' | `/${string}`, relative: false }
		})
	]
});
