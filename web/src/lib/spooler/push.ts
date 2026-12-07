// Browser push (VAPID), as public/app-settings.js does it. The service worker
// is the current frontend's /sw.js; register it here if this browser hasn't
// opened the current page yet.

function b64ToBytes(b64: string) {
	const pad = '='.repeat((4 - (b64.length % 4)) % 4);
	const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
	return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

async function registration() {
	if (!('serviceWorker' in navigator)) return null;
	return (await navigator.serviceWorker.getRegistration('/')) ?? (await navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => null));
}

export async function subscribePush(): Promise<PushSubscription | null> {
	if (!('PushManager' in window)) return null;
	try {
		const reg = await registration();
		if (!reg) return null;
		await navigator.serviceWorker.ready;
		const k = await fetch('/api/push-public-key');
		if (!k.ok) return null;
		const { publicKey } = await k.json();
		const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(publicKey) });
		const r = await fetch('/api/push-subscribe', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sub.toJSON()) });
		return r.ok ? sub : null;
	} catch {
		return null;
	}
}

export async function unsubscribePush() {
	try {
		const reg = await navigator.serviceWorker?.getRegistration('/');
		const sub = await reg?.pushManager.getSubscription();
		if (!sub) return;
		await fetch('/api/push-unsubscribe', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ endpoint: sub.endpoint }) });
		await sub.unsubscribe();
	} catch {
		/* nothing to undo */
	}
}
