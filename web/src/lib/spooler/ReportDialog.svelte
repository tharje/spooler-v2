<script lang="ts">
	// Report a bug: like openReport() in public/app-boot.js. Nothing is sent from
	// here; it opens a prefilled GitHub issue with the (redacted) diagnostics.
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { toast } from 'svelte-sonner';
	import { live } from './live.svelte';

	let { open = $bindable(false), version }: { open: boolean; version: string } = $props();

	const ISSUES_URL = 'https://github.com/tharje/spooler-v2/issues/new';
	const URL_BUDGET = 7000; // GitHub rejects very long prefilled URLs

	const printers = $derived(Object.values(live.printers));
	let printer = $state('');
	let title = $state('');
	let desc = $state('');
	let diag = $state('Loading…');

	async function loadDiag() {
		diag = 'Loading…';
		const r = await fetch('/api/diagnostics?printer=' + encodeURIComponent(printer)).catch((e) => e as Error);
		diag = r instanceof Error ? `Could not load diagnostics: ${r}` : r.ok ? await r.text() : `Could not load diagnostics (HTTP ${r.status}).`;
	}
	$effect(() => {
		if (!open) return;
		title = desc = '';
		printer = printers.length === 1 ? printers[0].id : '';
		loadDiag();
	});

	function env() {
		const list = printer === 'none' ? [] : printers.filter((p) => !printer || p.id === printer);
		const attrs = (p: (typeof printers)[number]) => p.attrs as { Model?: string; FirmwareVersion?: string };
		const lines = list.map((p) => `- ${p.printer_type}${attrs(p).Model ? ' ' + attrs(p).Model : ''}${attrs(p).FirmwareVersion ? ', firmware ' + attrs(p).FirmwareVersion : ''}`);
		return ['**Environment**', `- Spooler version: ${version}`, `- Browser: ${navigator.userAgent}`, '- Printer:', ...(lines.length ? lines : ['- (none)'])].join('\n');
	}
	// Title + body, trimming the oldest log lines until the URL fits.
	function issueUrl() {
		const head = `${desc.trim() || '_(no description)_'}\n\n${env()}\n\n<details><summary>Diagnostics</summary>\n\n\`\`\`\n`;
		const tail = '\n```\n</details>\n';
		const make = (d: string) => `${ISSUES_URL}?title=${encodeURIComponent('[Bug] ' + title.trim())}&body=${encodeURIComponent(head + d + tail)}`;
		let lines = diag.split('\n');
		let url = make(lines.join('\n'));
		while (url.length > URL_BUDGET && lines.length > 20) {
			lines = lines.slice(Math.ceil(lines.length * 0.15) || 1);
			url = make('(older lines trimmed to fit - use Download to attach the full report)\n' + lines.join('\n'));
		}
		return url;
	}
	async function copy() {
		await navigator.clipboard.writeText(diag).then(() => toast('Diagnostics copied')).catch(() => toast.error('Could not copy'));
	}
	function download() {
		const a = document.createElement('a');
		a.href = URL.createObjectURL(new Blob([diag], { type: 'text/plain' }));
		a.download = 'spooler-diagnostics.txt';
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	}
</script>

<Dialog.Root bind:open>
	<Dialog.Content class="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
		<Dialog.Header>
			<Dialog.Title>Report a bug</Dialog.Title>
			<Dialog.Description>
				Describe the problem and Spooler opens a new GitHub issue with your description, version and diagnostics filled in. Nothing is sent until you press Submit on GitHub.
				IP addresses, serial numbers, names and access codes are removed from the diagnostics — read through them first.
			</Dialog.Description>
		</Dialog.Header>
		<div class="space-y-4">
			{#if printers.length > 1}
				<div class="space-y-1.5">
					<Label for="report-printer">Which printer?</Label>
					<select id="report-printer" bind:value={printer} onchange={loadDiag} class="border-input bg-background h-9 w-full rounded-md border px-3 text-sm">
						<option value="">All printers</option>
						{#each printers as p (p.id)}<option value={p.id}>{p.name}</option>{/each}
						<option value="none">Not printer-related</option>
					</select>
				</div>
			{/if}
			<div class="space-y-1.5"><Label for="report-title">Title</Label><Input id="report-title" maxlength={120} placeholder="Short summary" bind:value={title} /></div>
			<div class="space-y-1.5">
				<Label for="report-desc">What happened? What did you expect?</Label>
				<Textarea id="report-desc" rows={4} placeholder="Describe the problem and how to reproduce it" bind:value={desc} />
			</div>
			<div class="space-y-1.5">
				<Label for="report-diag">Diagnostics (attached to the issue, shortened if needed)</Label>
				<Textarea id="report-diag" readonly spellcheck={false} class="h-40 font-mono text-xs" value={diag} />
			</div>
		</div>
		<Dialog.Footer class="flex-wrap gap-2">
			<Button variant="secondary" size="sm" onclick={copy}>Copy diagnostics</Button>
			<Button variant="secondary" size="sm" onclick={download}>Download</Button>
			<Button size="sm" onclick={() => window.open(issueUrl(), '_blank', 'noopener')}>Open GitHub issue</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
