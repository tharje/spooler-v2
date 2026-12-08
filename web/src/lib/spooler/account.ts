// Signing in and out. The sign-in page is /new/login; the server sends a
// signed-out browser there with ?next= the page it asked for.

const HOME = '/new/';

/** Where to go after signing in: the page in ?next=, if it is a page of the
 *  new frontend on this site, else the start page. Never another site. */
export function safeNext(next: string | null | undefined): string {
	if (!next || !next.startsWith('/') || next.startsWith('//') || next.includes('\\')) return HOME;
	let url: URL;
	try {
		url = new URL(next, 'http://spooler.invalid');
	} catch {
		return HOME;
	}
	if (url.origin !== 'http://spooler.invalid') return HOME;
	// The URL parser has resolved any ../ by now: what is left must still be in /new/.
	if (!url.pathname.startsWith(HOME) || url.pathname.replace(/\/$/, '') === '/new/login') return HOME;
	if (next.split('?')[0] !== url.pathname) return HOME; // it had ../ or the like: don't guess
	return url.pathname + url.search;
}

export async function signOut() {
	await fetch('/api/logout', { method: 'POST' }).catch(() => {});
	location.replace(`${HOME}login`);
}
