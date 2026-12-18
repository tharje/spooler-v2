<script lang="ts">
	// The footer from the previous interface: the version (opens the release notes),
	// a notice when a newer release is out, Report bug, and a warning while
	// login is switched off.
	import { onMount } from 'svelte';
	import { Bug, TriangleAlert } from '@lucide/svelte';
	import { live } from './live.svelte';
	import ChangelogDialog from './ChangelogDialog.svelte';
	import { RELEASES_URL, movedText } from './project';
	import ReportDialog from './ReportDialog.svelte';

	type Entry = { version: string; date: string; changes: string[] };
	type Update = { version: string; url?: string; notes?: string };

	let changelog = $state<Entry[]>([]);
	let update = $state<Update | null>(null);
	let moved = $state('');
	// The server's own version: a beta image says 2.5.0+beta.<sha> where changelog.json says 2.5.0 (#293).
	let running = $state('');
	let channel = $state('');
	let loginOff = $state(false);
	let showChangelog = $state(false);
	let showReport = $state(false);

	onMount(async () => {
		const get = (u: string) => fetch(u).then((r) => (r.ok ? r.json() : null)).catch(() => null);
		const [cl, up, sec] = await Promise.all([get(`/changelog.json?v=${Date.now()}`), get('/api/update-status'), get('/api/security-status')]);
		if (Array.isArray(cl)) changelog = cl;
		update = up?.update ?? null;
		running = typeof up?.version === 'string' ? up.version : '';
		channel = typeof up?.channel === 'string' ? up.channel : '';
		moved = movedText(up?.moved);
		loginOff = sec?.auth_enabled === false;
	});

	const version = $derived(running || changelog[0]?.version || '');
	const unreleased = $derived(channel === 'beta' || channel === 'dev');
	const releaseUrl = $derived(update?.url && /^https:\/\/github\.com\//.test(update.url) ? update.url : RELEASES_URL);
	async function skip() {
		if (!update) return;
		await fetch('/api/update-skip', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ version: update.version }) }).catch(() => {});
		update = null;
	}
</script>

<!-- mt-auto: at the bottom of the screen when the page is short, after the cards when it is long. -->
<div class="mt-auto pt-8"></div>
<footer class="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-2 border-t pt-4 text-xs">
	<span class="font-medium">Spooler v2</span>
	{#if unreleased}
		<span class="flex items-center gap-1 text-warning" role="status" title="This image was built from the {channel} branch, not a release. Expect unfinished changes; report problems on GitHub.">
			<TriangleAlert class="size-3.5 shrink-0" />Unreleased {channel} build
		</span>
	{/if}
	{#if loginOff}
		<span class="flex items-center gap-1 text-warning" title="Login is switched off (AUTH_ENABLED=false): anyone on your network can use Spooler, including features that need login.">
			<TriangleAlert class="size-3.5" />Login is off
		</span>
	{/if}
	{#if moved}
		<span class="flex items-center gap-1 text-warning" role="status"><TriangleAlert class="size-3.5 shrink-0" />{moved}</span>
	{/if}
	<span class="flex-1"></span>
	{#if update}
		<span class="flex items-center gap-2">
			<a href={releaseUrl} target="_blank" rel="noopener" class="text-primary hover:underline" title={update.notes || 'Open the release page'}>New version {update.version} available</a>
			<button class="hover:text-foreground underline-offset-2 hover:underline" title="Hide this version" onclick={skip}>Skip</button>
		</span>
	{/if}
	{#if live.enabled('report_problem')}
		<button class="hover:bg-accent hover:text-foreground flex items-center gap-1.5 rounded-md border px-2 py-1" title="Report a bug" onclick={() => (showReport = true)}>
			<Bug class="size-3.5" />Report bug
		</button>
	{/if}
	<button class="hover:bg-accent hover:text-foreground rounded-md border px-2 py-1 tabular-nums" title="Release notes" onclick={() => (showChangelog = true)}>
		v{version || '…'}
	</button>
</footer>

<ChangelogDialog bind:open={showChangelog} {changelog} />
<ReportDialog bind:open={showReport} version={version || 'unknown'} />
