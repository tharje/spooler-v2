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
