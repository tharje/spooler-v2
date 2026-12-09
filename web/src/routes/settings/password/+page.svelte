<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';

	let pw = $state('');
	let pw2 = $state('');
	let saving = $state(false);

	// The same checks and call as the current settings page.
	async function save(e: SubmitEvent) {
		e.preventDefault();
		if (pw.length < 8) return toast.error('Password must be at least 8 characters');
		if (pw !== pw2) return toast.error('Passwords do not match');
		saving = true;
		const r = await fetch('/api/change-password', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: pw }) }).catch(() => null);
		saving = false;
		if (r?.ok) {
			toast('Password updated');
			goto(resolve('/settings'));
		} else toast.error((await r?.json().catch(() => ({})))?.error || 'Failed to update password');
	}
</script>

<SettingsHeader title="Change password" description="For the account you're signed in with." />

<Card.Root class="max-w-md">
	<Card.Content>
		<form class="space-y-4" onsubmit={save}>
			<div class="space-y-1.5"><Label for="pw">New password</Label><Input id="pw" type="password" autocomplete="new-password" minlength={8} bind:value={pw} /><p class="text-muted-foreground text-xs">At least 8 characters.</p></div>
			<div class="space-y-1.5"><Label for="pw2">Confirm password</Label><Input id="pw2" type="password" autocomplete="new-password" bind:value={pw2} /></div>
			<Button type="submit" disabled={saving}>Save password</Button>
		</form>
	</Card.Content>
</Card.Root>
