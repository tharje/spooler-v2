import { test, expect, type Page } from '@playwright/test';

// The mock Spooler's users (scripts/mock/seed.py): boss is an admin, emma is a family member.
const PASSWORD = 'secret12';

async function signIn(page: Page, user: string) {
	await page.goto('/login');
	await page.getByLabel(/user/i).fill(user);
	await page.getByLabel(/password/i).first().fill(PASSWORD);
	await page.getByRole('button', { name: /sign in|log in/i }).click();
	await page.waitForURL((u) => !u.pathname.startsWith('/login'));
}

// What a person would call a fault: a console error, a script error or a call the server refused.
function watch(page: Page) {
	const faults: string[] = [];
	page.on('console', (m) => m.type() === 'error' && faults.push(`console: ${m.text()}`));
	page.on('pageerror', (e) => faults.push(`page error: ${e.message}`));
	page.on('response', (r) => r.status() >= 400 && faults.push(`${r.status()} ${new URL(r.url()).pathname}`));
	return faults;
}

const PAGES = [
	'/', '/queue', '/requests', '/spools', '/stats', '/service', '/me', '/settings',
	'/settings/api', '/settings/backup', '/settings/buttons', '/settings/features', '/settings/integrations',
	'/settings/notifications', '/settings/password', '/settings/printers', '/settings/users'
];

for (const user of ['boss', 'emma']) {
	test(`${user}: every page opens without a fault`, async ({ page }) => {
		await signIn(page, user);
		const faults = watch(page);
		const seen: Record<string, string[]> = {};
		for (const path of PAGES) {
			faults.length = 0;
			await page.goto(path);
			await page.waitForLoadState('networkidle');
			await expect(page.locator('main').first()).toBeVisible();
			seen[path] = [...faults];
		}
		expect(Object.fromEntries(Object.entries(seen).filter(([, f]) => f.length))).toEqual({});
	});
}

// The app registers its service worker on every page; blocking it for this test lets
// page.route mock /api/ui and the plugin actions without the worker's own fetch in the way.
test.describe('plugin slots', () => {
	test.use({ serviceWorkers: 'block' });

	test('draw on the printer card and the print page, and press with their context', async ({ page }) => {
		await signIn(page, 'boss');
		const history = (await (await page.request.get('/api/history')).json()) as { id: string }[];
		const printId = history[0].id;
		const slots = [
			{
				slot: 'printer.card.actions', plugin_id: 'dryer', key: 'mock-cc1', permission: 'printer.control',
				components: [{ component: 'button', data: { label: 'Power off', action: 'power_off', icon: 'power' } }]
			},
			{
				slot: 'printer.card.actions', plugin_id: 'dryer', key: 'mock-cc1', permission: 'printer.control',
				components: [{ component: 'button', data: { label: 'Dry 4 h', action: 'dry_now' } }]
			},
			{
				slot: 'printer.card.status', plugin_id: 'dryer', key: 'mock-cc1', permission: 'view',
				components: [{ component: 'text', data: { text: 'Drying, 2 h left', tone: 'info', icon: 'thermometer' } }]
			},
			{
				slot: 'print.page.facts', plugin_id: 'energy', key: printId, permission: 'view',
				components: [{ component: 'kv', data: { rows: [{ label: 'Energy', value: '0.42 kWh' }] } }]
			},
			{
				slot: 'print.page.section', plugin_id: 'energy', key: printId, permission: 'view',
				components: [
					{ component: 'text', data: { text: 'Monthly total' } },
					{ component: 'button', data: { label: 'Refresh', action: 'refresh_energy', icon: 'refresh-cw' } }
				]
			}
		];
		await page.route('**/api/ui', (route) => route.fulfill({ json: { contract: 1, slots } }));
		let cardPressed: unknown = null;
		await page.route('**/api/plugins/dryer/actions/power_off', async (route) => {
			cardPressed = route.request().postDataJSON();
			await route.fulfill({ json: { ok: true, message: 'Powered off' } });
		});
		let pressed: unknown = null;
		await page.route('**/api/plugins/energy/actions/refresh_energy', async (route) => {
			pressed = route.request().postDataJSON();
			await route.fulfill({ json: { ok: true, message: 'Refreshed' } });
		});

		await page.goto('/');
		await expect(page.getByText('Drying, 2 h left')).toBeVisible();
		await expect(page.getByRole('button', { name: 'Power off' })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Dry 4 h' })).toBeVisible();
		await page.getByRole('button', { name: 'Power off' }).click();
		await expect.poll(() => cardPressed).toEqual({ printer_id: 'mock-cc1' });

		// At 360 px one card action stays visible; the rest are in the "⋯" menu.
		await page.setViewportSize({ width: 360, height: 800 });
		await expect(page.getByRole('button', { name: 'Power off' })).toBeVisible();
		await expect(page.getByRole('button', { name: 'Dry 4 h' })).toHaveCount(0);
		await page.getByRole('button', { name: 'More actions' }).click();
		await expect(page.getByRole('menuitem', { name: 'Dry 4 h' })).toBeVisible();
		await page.keyboard.press('Escape');

		await page.goto(`/stats/print?id=${printId}`);
		await expect(page.getByText('0.42 kWh')).toBeVisible();
		await expect(page.getByText('Monthly total')).toBeVisible();
		await page.getByRole('button', { name: 'Refresh' }).click();
		await expect.poll(() => pressed).toEqual({ print_id: printId });
	});
});

test('a user without the permission gets "no access" on admin pages and does not see them in Settings', async ({ page }) => {
	await signIn(page, 'emma');
	for (const path of ['/settings/users', '/settings/api', '/settings/backup', '/settings/integrations']) {
		await page.goto(path);
		await expect(page.getByText("You don't have access to this page")).toBeVisible();
	}
	await page.goto('/settings');
	await expect(page.getByText('Users and roles')).toHaveCount(0);
	await expect(page.getByText('API access')).toHaveCount(0);
});

test("a request someone makes shows up in the Inbox count on the Printers page", async ({ page, browser }) => {
	await signIn(page, 'boss');
	await page.goto('/');
	const inbox = page.getByText('Inbox', { exact: true }).locator('xpath=..');
	await expect(inbox).toContainText('0 waiting');
	const emma = await (await browser.newContext()).newPage();
	await signIn(emma, 'emma');
	const r = await emma.request.post('/api/requests', { data: { title: 'Garmin mount', url: 'https://example.com/model', quantity: 1 } });
	expect(r.ok()).toBeTruthy();
	await page.reload();
	await expect(inbox).toContainText('1 waiting');
});
