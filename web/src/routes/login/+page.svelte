<script lang="ts">
	// Signing in, as the previous interface: the first start creates the first
	// account (it becomes the admin, /api/setup); after that, /api/login.
	// Afterwards you land on the page you were going to (?next=).
	import { onMount } from 'svelte';
	import { asset } from '$app/paths';
	import { page } from '$app/state';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Eye, EyeOff } from '@lucide/svelte';
	import { safeNext } from '#lib/spooler/account.js';

	let setup = $state(false);
	let username = $state('');
	let password = $state('');
	let confirm = $state('');
	let show = $state(false);
	let busy = $state(false);
	let error = $state('');
	let userEl = $state<HTMLInputElement | null>(null);
	const next = $derived(safeNext(page.url.searchParams.get('next')));

	onMount(async () => {
		// Already signed in (a bookmark, the back button): straight on.
		const me = await fetch('/api/me').catch(() => null);
		if (me?.ok) return location.replace(next);
		const r = await fetch('/api/auth-status').catch(() => null);
		setup = !!(r?.ok && (await r.json()).setup_required);
		userEl?.focus();
	});

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		error = '';
		if (setup && password !== confirm) return (error = "The passwords don't match.");
		if (setup && password.length < 8) return (error = 'The password needs at least 8 characters.');
		busy = true;
		try {
			const r = await fetch(setup ? '/api/setup' : '/api/login', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ username, password })
			});
			if (r.ok) return location.replace(next);
			const d = await r.json().catch(() => ({}));
			error =
				r.status === 401 ? 'Wrong username or password.'
					: r.status === 429 ? 'Too many tries. Wait a few minutes and try again.'
						: d.error || 'Something went wrong.';
		} catch {
			error = "Can't reach Spooler. Is it running?";
		}
		busy = false;
	}
</script>

<svelte:head><title>Sign in – Spooler</title></svelte:head>

<main class="grid min-h-dvh place-items-center p-6">
	<Card.Root class="w-full max-w-sm gap-5 p-7">
		<div class="flex items-center gap-2.5 text-lg font-semibold">
			<img src={asset('icon.svg')} alt="" class="size-8 rounded-lg" />Spooler
		</div>
		<div>
			<h1 class="text-lg font-semibold">{setup ? 'Welcome to Spooler' : 'Sign in'}</h1>
			<p class="text-muted-foreground mt-1 text-sm">{setup ? 'Create the first account. It becomes the admin.' : 'to see your printers and the queue.'}</p>
		</div>
		<form class="grid gap-3.5" onsubmit={submit}>
			<div class="grid gap-1.5">
				<Label for="username">Username</Label>
				<Input id="username" autocomplete="username" required bind:value={username} bind:ref={userEl} />
			</div>
			<div class="grid gap-1.5">
				<Label for="password">Password</Label>
				<div class="relative">
					<Input id="password" type={show ? 'text' : 'password'} autocomplete={setup ? 'new-password' : 'current-password'} required class="pr-10" bind:value={password} />
					<Button type="button" variant="ghost" size="icon-sm" class="text-muted-foreground absolute top-1/2 right-1 -translate-y-1/2" aria-label={show ? 'Hide password' : 'Show password'} title={show ? 'Hide password' : 'Show password'} onclick={() => (show = !show)}>
						{#if show}<EyeOff />{:else}<Eye />{/if}
					</Button>
				</div>
			</div>
			{#if setup}
				<div class="grid gap-1.5">
					<Label for="confirm">Confirm password</Label>
					<Input id="confirm" type={show ? 'text' : 'password'} autocomplete="new-password" required bind:value={confirm} />
					<p class="text-muted-foreground text-xs">At least 8 characters.</p>
				</div>
			{/if}
			<Button type="submit" size="lg" disabled={busy} class="mt-1 w-full">
				{busy ? (setup ? 'Creating account…' : 'Signing in…') : setup ? 'Create account' : 'Sign in'}
			</Button>
			{#if error}
				<p role="alert" class="border-danger/40 bg-danger/10 text-danger rounded-lg border px-3 py-2 text-sm">{error}</p>
			{/if}
		</form>
	</Card.Root>
</main>
