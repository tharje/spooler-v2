import { describe, expect, it } from 'vitest';
import { movedText, ISSUES_URL, NEW_ISSUE_URL, RELEASES_URL, REPO_URL } from './project';

describe('the project address', () => {
	it('builds the issue and release links from the one repository', () => {
		expect(REPO_URL).toBe('https://github.com/spooler-v2/spooler-v2');
		expect(ISSUES_URL).toBe(`${REPO_URL}/issues`);
		expect(NEW_ISSUE_URL).toBe(`${REPO_URL}/issues/new`);
		expect(RELEASES_URL).toBe(`${REPO_URL}/releases`);
	});
});

describe('the notice for an install on the old image', () => {
	it('says what to change, with the new image', () => {
		expect(movedText({ image: 'ghcr.io/spooler-v2/spooler-v2' })).toBe(
			'Spooler has moved: change the image: line in docker-compose.yml to ghcr.io/spooler-v2/spooler-v2, then docker compose pull and up -d.'
		);
	});
	it('says nothing when the server sent nothing', () => {
		expect(movedText(null)).toBe('');
		expect(movedText(undefined)).toBe('');
	});
	it('only takes an image name, never markup or a link', () => {
		expect(movedText({ image: '<b>x</b> https://evil.example' })).toBe('');
	});
});
