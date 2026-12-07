export async function signOut() {
	await fetch('/api/logout', { method: 'POST' }).catch(() => {});
	location.replace(import.meta.env.DEV ? 'http://localhost:8080/login' : '/login');
}
