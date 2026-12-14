<script lang="ts">
	// Users and roles, as the previous interface. Shown to users.manage; every
	// write goes through /api/users and /api/roles, which the server guards too.
	import { onMount } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { toast } from 'svelte-sonner';
	import { UserPlus, Plus, LoaderCircle } from '@lucide/svelte';
	import SettingsHeader from '#lib/spooler/SettingsHeader.svelte';
	import PrinterPicker from '#lib/spooler/PrinterPicker.svelte';
	import { ask } from '#lib/spooler/confirm.svelte.js';

	type User = { username: string; role: string; printers: string[] | '*' | null };
	type Role = { name: string; label?: string; permissions: string[]; all?: boolean; printers: string[] | '*'; all_printers?: boolean; builtin?: boolean; protected?: boolean; in_use?: number };
	type Perm = { key: string; label: string };

	let users = $state<User[]>([]);
	let current = $state('');
	let roles = $state<Role[]>([]);
	let perms = $state<Perm[]>([]);
	let printers = $state<{ id: string; name: string }[]>([]);
	let loaded = $state(false);
	let tab = $state('users');
	// Per row drafts: the printer choice of each user, the permissions and printers of each role.
	let userPrinters = $state<Record<string, string[] | '*' | null>>({});
	let rolePerms = $state<Record<string, string[]>>({});
	let rolePrinters = $state<Record<string, string[] | '*' | null>>({});
	let gen = $state(0); // bumped on reload, to rebuild the pickers from the saved values

	async function load() {
		const [ur, rr, pr] = await Promise.all([fetch('/api/users'), fetch('/api/roles'), fetch('/api/printers')].map((p) => p.catch(() => null)));
		if (!ur?.ok || !rr?.ok) return toast.error('Could not load users');
		const u = await ur.json();
		const r = await rr.json();
		const pl = pr?.ok ? await pr.json() : [];
		printers = (Array.isArray(pl) ? pl : Object.values(pl)) as { id: string; name: string }[];
		users = u.users ?? [];
		current = u.current ?? '';
		roles = r.roles ?? [];
		perms = r.permissions ?? [];
		userPrinters = Object.fromEntries(users.map((x) => [x.username, x.printers === undefined ? null : x.printers]));
		rolePerms = Object.fromEntries(roles.map((x) => [x.name, x.all ? perms.map((p) => p.key) : [...x.permissions]]));
		rolePrinters = Object.fromEntries(roles.map((x) => [x.name, x.all_printers ? '*' : x.printers]));
		gen++;
		loaded = true;
	}
	onMount(load);

	async function call(method: string, path: string, body?: object) {
		const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined }).catch(() => null);
		const d = await r?.json().catch(() => ({}));
		return { ok: !!r?.ok, error: d?.error as string | undefined };
	}
	async function updateUser(name: string, body: object, ok = 'Saved') {
		const r = await call('PATCH', `/api/users/${encodeURIComponent(name)}`, body);
		if (r.ok) toast(ok);
		else toast.error(r.error || 'Could not save');
		load();
	}
	async function deleteUser(name: string) {
		if (!(await ask({ title: `Delete user "${name}"?`, description: 'This cannot be undone.', action: 'Delete', destructive: true }))) return;
		const r = await call('DELETE', `/api/users/${encodeURIComponent(name)}`);
		if (r.ok) {
			toast('User deleted');
			load();
		} else toast.error(r.error || 'Could not delete');
	}

	let newName = $state('');
	let newPass = $state('');
	let newRole = $state('');
	$effect(() => {
		if (!newRole && roles.length) newRole = roles.find((r) => !r.protected)?.name ?? roles[0].name;
	});
	async function addUser(e: SubmitEvent) {
		e.preventDefault();
		if (!newName.trim() || !newPass) return toast.error('Username and password are required');
		const r = await call('POST', '/api/users', { username: newName.trim(), password: newPass, role: newRole });
		if (!r.ok) return toast.error(r.error || 'Could not add user');
		toast(`User "${newName.trim()}" added`);
		newName = newPass = '';
		load();
	}

	// Reset password: a dialog instead of window.prompt.
	let resetFor = $state<string | null>(null);
	let resetPw = $state('');
	async function doReset(e: SubmitEvent) {
		e.preventDefault();
		if (!resetFor || !resetPw) return;
		const name = resetFor;
		resetFor = null;
		await updateUser(name, { password: resetPw }, 'Password reset');
		resetPw = '';
	}

	let roleName = $state('');
	let roleLabel = $state('');
	async function addRole(e: SubmitEvent) {
		e.preventDefault();
		if (!roleName.trim()) return toast.error('Give the role a name');
		const r = await call('POST', '/api/roles', { name: roleName.trim(), label: roleLabel.trim(), permissions: ['view'] });
		if (!r.ok) return toast.error(r.error || 'Could not create role');
		toast('Role created — now tick its permissions below and Save');
		roleName = roleLabel = '';
		load();
	}
	async function saveRole(name: string) {
		const r = await call('PATCH', `/api/roles/${encodeURIComponent(name)}`, { permissions: rolePerms[name], printers: rolePrinters[name] });
		if (r.ok) toast('Role saved');
		else toast.error(r.error || 'Could not save role');
		load();
	}
	async function deleteRole(name: string) {
		if (!(await ask({ title: `Delete role "${name}"?`, action: 'Delete', destructive: true }))) return;
		const r = await call('DELETE', `/api/roles/${encodeURIComponent(name)}`);
		if (r.ok) {
			toast('Role deleted');
			load();
		} else toast.error(r.error || 'Could not delete role');
	}
	const togglePerm = (role: string, key: string, on: boolean) => (rolePerms[role] = on ? [...rolePerms[role], key] : rolePerms[role].filter((k) => k !== key));
	const roleLabelOf = (name: string) => roles.find((r) => r.name === name)?.label || name;
</script>

<SettingsHeader title="Users and roles" description="Who can sign in, and what each role may do." />

{#if !loaded}
	<p class="text-muted-foreground flex items-center gap-2 text-sm"><LoaderCircle class="size-4 animate-spin" />Loading…</p>
{:else}
	<Tabs.Root bind:value={tab} class="max-w-3xl">
		<Tabs.List>
			<Tabs.Trigger value="users">Users ({users.length})</Tabs.Trigger>
			<Tabs.Trigger value="roles">Roles ({roles.length})</Tabs.Trigger>
		</Tabs.List>

		<Tabs.Content value="users" class="space-y-4 pt-3">
			<Card.Root>
				<Card.Header><Card.Title class="text-base">Add user</Card.Title></Card.Header>
				<Card.Content>
					<form class="grid gap-3 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end" onsubmit={addUser}>
						<div class="space-y-1.5"><Label for="nu-name">Username</Label><Input id="nu-name" autocomplete="off" bind:value={newName} /></div>
						<div class="space-y-1.5"><Label for="nu-pass">Password</Label><Input id="nu-pass" type="password" autocomplete="new-password" bind:value={newPass} /></div>
						<div class="space-y-1.5"><Label for="nu-role">Role</Label>
							<select id="nu-role" bind:value={newRole} class="border-input bg-background h-9 rounded-md border px-2 text-sm">{#each roles as r (r.name)}<option value={r.name}>{r.label || r.name}</option>{/each}</select></div>
						<Button type="submit"><UserPlus />Add</Button>
					</form>
				</Card.Content>
			</Card.Root>

			{#each users as u (u.username)}
				<Card.Root size="sm">
					<Card.Content class="space-y-3">
						<div class="flex flex-wrap items-center gap-2">
							<span class="flex-1 font-medium">{u.username}{#if u.username === current}<span class="text-muted-foreground ml-1 font-normal">(you)</span>{/if}</span>
							<select class="border-input bg-background h-8 rounded-md border px-2 text-sm" aria-label="Role of {u.username}" value={u.role}
								onchange={(e) => updateUser(u.username, { role: e.currentTarget.value })}>{#each roles as r (r.name)}<option value={r.name}>{r.label || r.name}</option>{/each}</select>
							<Button size="sm" variant="secondary" onclick={() => ((resetFor = u.username), (resetPw = ''))}>Reset password</Button>
							<Button size="sm" variant="ghost" class="text-danger hover:text-danger/80" onclick={() => deleteUser(u.username)}>Delete</Button>
						</div>
						<div class="flex flex-wrap items-end gap-3 border-t pt-3">
							<div class="flex-1 space-y-1"><div class="text-muted-foreground text-xs">Printers</div>
								{#key gen}<PrinterPicker bind:value={userPrinters[u.username]} {printers} inherit />{/key}</div>
							<Button size="sm" variant="secondary" onclick={() => updateUser(u.username, { printers: userPrinters[u.username] })}>Save</Button>
						</div>
					</Card.Content>
				</Card.Root>
			{:else}
				<p class="text-muted-foreground text-sm">No users yet.</p>
			{/each}
		</Tabs.Content>

		<Tabs.Content value="roles" class="space-y-4 pt-3">
			<Card.Root>
				<Card.Header><Card.Title class="text-base">New role</Card.Title></Card.Header>
				<Card.Content>
					<form class="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end" onsubmit={addRole}>
						<div class="space-y-1.5"><Label for="nr-name">Name</Label><Input id="nr-name" placeholder="e.g. guest" bind:value={roleName} /></div>
						<div class="space-y-1.5"><Label for="nr-label">Label (optional)</Label><Input id="nr-label" placeholder="e.g. Guest" bind:value={roleLabel} /></div>
						<Button type="submit"><Plus />Create</Button>
					</form>
				</Card.Content>
			</Card.Root>

			{#each roles as r (r.name)}
				<Card.Root size="sm">
					<Card.Content class="space-y-3">
						<div class="flex flex-wrap items-center gap-2">
							<span class="font-medium">{r.label || r.name}</span>
							{#if r.protected}<Badge variant="secondary">full access</Badge>{:else if r.builtin}<Badge variant="secondary">built-in</Badge>{/if}
							{#if r.in_use}<span class="text-muted-foreground text-xs">{r.in_use} user(s)</span>{/if}
						</div>
						<div class="grid gap-x-4 gap-y-2 sm:grid-cols-2">
							{#each perms as p (p.key)}
								<!-- Admin always keeps everything. -->
								<label class="flex items-start gap-2 text-sm {r.protected ? 'opacity-60' : ''}">
									<Checkbox class="mt-0.5" checked={rolePerms[r.name]?.includes(p.key)} disabled={r.protected} onCheckedChange={(v) => togglePerm(r.name, p.key, v)} />{p.label}
								</label>
							{/each}
						</div>
						{#if !r.protected}
							<div class="space-y-1 border-t pt-3"><div class="text-muted-foreground text-xs">Printers this role can see</div>
								{#key gen}<PrinterPicker bind:value={rolePrinters[r.name]} {printers} />{/key}</div>
							<div class="flex gap-2">
								<Button size="sm" onclick={() => saveRole(r.name)}>Save role</Button>
								{#if !r.builtin}<Button size="sm" variant="ghost" class="text-danger hover:text-danger/80" onclick={() => deleteRole(r.name)}>Delete role</Button>{/if}
							</div>
						{/if}
					</Card.Content>
				</Card.Root>
			{/each}
		</Tabs.Content>
	</Tabs.Root>
{/if}

<Dialog.Root open={!!resetFor} onOpenChange={(o) => !o && (resetFor = null)}>
	<Dialog.Content class="sm:max-w-sm">
		<Dialog.Header><Dialog.Title>Reset password for {resetFor}</Dialog.Title><Dialog.Description>At least 6 characters.</Dialog.Description></Dialog.Header>
		<form class="space-y-3" onsubmit={doReset}>
			<Input type="password" autocomplete="new-password" minlength={6} bind:value={resetPw} aria-label="New password" />
			<Dialog.Footer><Button type="submit" disabled={resetPw.length < 6}>Set password</Button></Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>
