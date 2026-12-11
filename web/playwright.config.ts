import { defineConfig } from '@playwright/test';

// A browser smoke test against the mock Spooler (scripts/mock_spooler.py): made-up
// printers and data, never a real printer. It serves the built interface from web/build,
// so run `npm run build` first. See web/README.md.
const PORT = 8090;

export default defineConfig({
	testDir: 'e2e',
	timeout: 30_000,
	fullyParallel: false,
	workers: 1,
	reporter: [['list']],
	use: {
		baseURL: `http://127.0.0.1:${PORT}`,
		screenshot: 'only-on-failure',
		// A machine that already has a browser can point at it: PLAYWRIGHT_CHROMIUM=/path/to/chrome
		launchOptions: process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}
	},
	outputDir: 'e2e/results',
	webServer: {
		command: `python3 ../scripts/mock_spooler.py --port ${PORT} --data ${process.env.MOCK_DATA ?? '/tmp/spooler-e2e-mock'}`,
		url: `http://127.0.0.1:${PORT}/login`,
		reuseExistingServer: false,
		timeout: 60_000
	}
});
