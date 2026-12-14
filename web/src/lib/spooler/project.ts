// Where Spooler lives on the web: the one place the repository's address is written in web/.
// Moving the repository (#214) is a change to REPO here and to REPO in project.py.
export const REPO = 'spooler-v2/spooler-v2';
export const REPO_URL = `https://github.com/${REPO}`;
export const ISSUES_URL = `${REPO_URL}/issues`;
export const NEW_ISSUE_URL = `${ISSUES_URL}/new`;
export const RELEASES_URL = `${REPO_URL}/releases`;

// An install still on the old Docker image (the image does not move with the repository): what to change.
// Only an image name is taken from the server, never markup or a link.
export function movedText(moved: { image?: string } | null | undefined): string {
	const image = moved?.image ?? '';
	if (!/^[a-z0-9][a-z0-9./_-]*$/i.test(image)) return '';
	return `Spooler has moved: change the image: line in docker-compose.yml to ${image}, then docker compose pull and up -d.`;
}
