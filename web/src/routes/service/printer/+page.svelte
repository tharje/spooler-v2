<script lang="ts">
	// One printer's service book, as _machineHtml() and _errorPanelHtml() in
	// the previous interface: its print hours, the parts counting down to their
	// next service, the logbook, and its error codes. The printer is
	// /service/printer?id=<printer id>; &tab=logbook|errors picks a tab, and
	// &code=<code> (from the printer card) opens the error codes at that code.
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import * as Tabs from '#lib/components/ui/tabs/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { toast } from 'svelte-sonner';
	import { ChevronLeft, Plus, Trash2 } from '@lucide/svelte';
	import { live } from '#lib/spooler/live.svelte.js';
	import { service } from '#lib/spooler/service.svelte.js';
	import { ask } from '#lib/spooler/confirm.svelte.js';
	import { PRESETS, kindLabel, printerErrors, printerParts, serviceTab, type Part, type ServiceTab } from '#lib/spooler/service.js';
	import ServicePart from '#lib/spooler/ServicePart.svelte';
	import ErrorCodes from '#lib/spooler/ErrorCodes.svelte';

	const on = $derived(live.enabled('service_log'));
	$effect(() => {
		if (on) service.load();
	});

	const id = $derived(page.url.searchParams.get('id') ?? '');
	const code = $derived(page.url.searchParams.get('code'));
	let tab = $state<ServiceTab>('parts');
	$effect(() => {
		tab = serviceTab(page.url.searchParams);
	});

	const d = $derived(service.book);
	const p = $derived(d?.printers.find((x) => x.id === id));
	const parts = $derived(d && p ? printerParts(d, p.id) : []);
	const log = $derived(d && p ? d.log.filter((e) => e.printer_id === p.id) : []);
	// Without the maintenance permission the book can be read, not changed.
	const canEdit = $derived(live.perms.includes('maintenance'));
	const kinds = $derived(d?.kinds ?? ['other']);

	// Total print hours, corrected by hand (a printer that printed before Spooler).
	let editHours = $state(false);
	let hours = $state('');
	async function saveHours() {
		if (p && (await service.call('POST', '/api/service/hours', { printer_id: p.id, hours }))) {
			editHours = false;
			toast.success('Print hours saved');
		}
	}

	async function reset(t: Part) {
		if (await service.call('POST', '/api/service/log', { printer_id: t.printer_id, kind: t.kind || 'other', note: t.name, task_id: t.id }))
			toast.success(`${t.name}: countdown started again`);
	}
	async function removePart(t: Part) {
		if (!(await ask({ title: `Remove ${t.name}?`, description: 'Its countdown goes. What was logged for it stays in the logbook.', action: 'Remove', destructive: true }))) return;
		if (await service.call('DELETE', `/api/service/tasks/${encodeURIComponent(t.id)}`)) toast.success(`${t.name} removed`);
	}
	async function removeEntry(entryId: string) {
		if (!(await ask({ title: 'Delete this logbook entry?', action: 'Delete', destructive: true }))) return;
		if (await service.call('DELETE', `/api/service/log/${encodeURIComponent(entryId)}`)) toast.success('Entry deleted');
	}

	// Add part
	let partOpen = $state(false);
	let np = $state({ name: '', kind: 'other', interval: '', unit: 'hours' });
	function openPart() {
		np = { name: '', kind: 'other', interval: '', unit: 'hours' };
		partOpen = true;
	}
	async function addPart() {
		if (p && (await service.call('POST', '/api/service/tasks', { printer_id: p.id, ...np }))) {
			partOpen = false;
			toast.success(`${np.name} added`);
		}
	}

	// Log service
	const today = () => {
		const t = new Date();
		return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
	};
	let logOpen = $state(false);
	let nl = $state({ kind: 'other', date: '', note: '' });
	function openLog() {
		nl = { kind: 'other', date: today(), note: '' };
		logOpen = true;
	}
	async function addLog() {
		if (p && (await service.call('POST', '/api/service/log', { printer_id: p.id, ...nl }))) {
			logOpen = false;
			toast.success('Saved in the logbook');
		}
	}
</script>

<svelte:head><title>{p?.name ?? 'Printer'} · Service · Spooler</title></svelte:head>

<Button variant="ghost" size="sm" href={resolve('/service')} class="mb-2 -ml-2 self-start"><ChevronLeft />Service</Button>

{#if !on}
	<Card.Root><Card.Content class="text-muted-foreground text-sm">The service logbook is turned off. An admin can turn it on in Settings → Features.</Card.Content></Card.Root>
{:else if !p}
	<p class="text-muted-foreground text-sm" role="status" aria-live="polite">
		{!d ? (service.failed ?? 'Loading…') : 'This printer is not in the service book.'}
	</p>
{:else}
	<h1 class="text-xl font-semibold">{p.name}</h1>
	{#if editHours}
		<form class="mt-1 flex flex-wrap items-center gap-2" onsubmit={(e) => (e.preventDefault(), saveHours())}>
			<Input type="number" min="0" step="0.1" bind:value={hours} aria-label="Total print hours" class="w-32" />
			<Button type="submit" size="sm">Save</Button>
			<Button type="button" size="sm" variant="outline" onclick={() => (editHours = false)}>Cancel</Button>
		</form>
	{:else}
		<p class="text-muted-foreground flex flex-wrap items-center gap-x-2 text-sm">
			<span>Total: <strong class="text-foreground">{p.hours} print hours</strong></span>
			{#if canEdit}<Button variant="link" size="sm" class="h-auto p-0" onclick={() => ((hours = String(p.hours)), (editHours = true))}>Change</Button>{/if}
		</p>
	{/if}

	<Tabs.Root bind:value={tab} class="mt-4">
		<Tabs.List>
			<Tabs.Trigger value="parts">Parts</Tabs.Trigger>
			<Tabs.Trigger value="logbook">Logbook</Tabs.Trigger>
			<Tabs.Trigger value="errors">Error codes</Tabs.Trigger>
		</Tabs.List>

		<Tabs.Content value="parts" class="mt-2 grid gap-3">
			{#if canEdit}<div><Button onclick={openPart}><Plus />Add part</Button></div>{/if}
			<Card.Root class="py-4">
				<Card.Content class="divide-y px-4">
					{#each parts as t (t.id)}
						<ServicePart part={t} onreset={canEdit ? () => reset(t) : undefined} onremove={canEdit ? () => removePart(t) : undefined} />
					{:else}
						<p class="text-muted-foreground text-sm">No parts tracked yet.{canEdit ? ' Add one, like "Clean the nozzle every 100 print hours".' : ''}</p>
					{/each}
				</Card.Content>
			</Card.Root>
		</Tabs.Content>

		<Tabs.Content value="logbook" class="mt-2 grid gap-3">
			{#if canEdit}<div><Button onclick={openLog}><Plus />Log service</Button></div>{/if}
			<Card.Root class="py-4">
				<Card.Content class="divide-y px-4">
					{#each log as e (e.id)}
						<div class="flex items-start gap-3 py-2.5 first:pt-0 last:pb-0 text-sm">
							<div class="min-w-0 flex-1">
								<div><strong>{kindLabel(e.kind)}</strong>{#if e.note}{" "}<span class="text-muted-foreground">— {e.note}</span>{/if}</div>
								<div class="text-muted-foreground text-xs">{e.date} · at {e.hours} print hours</div>
							</div>
							{#if canEdit}
								<Button size="icon" variant="ghost" class="text-muted-foreground size-8" aria-label="Delete this entry" title="Delete this entry" onclick={() => removeEntry(e.id)}><Trash2 /></Button>
							{/if}
						</div>
					{:else}
						<p class="text-muted-foreground text-sm">Nothing logged yet.</p>
					{/each}
				</Card.Content>
			</Card.Root>
		</Tabs.Content>

		<Tabs.Content value="errors" class="mt-2">
			<ErrorCodes errors={printerErrors(d!, p.id)} codes={(p.type && d!.error_code_reference[p.type]) || []} type={p.type} {code} />
		</Tabs.Content>
	</Tabs.Root>

	<Dialog.Root bind:open={partOpen}>
		<Dialog.Content class="max-h-[92vh] overflow-y-auto sm:max-w-md">
			<Dialog.Header>
				<Dialog.Title>Add part</Dialog.Title>
				<Dialog.Description>Something to look after on {p.name}, every so many print hours or days.</Dialog.Description>
			</Dialog.Header>
			<form class="grid gap-3" onsubmit={(e) => (e.preventDefault(), addPart())}>
				<div class="flex flex-wrap gap-1.5" role="group" aria-label="Common parts">
					{#each PRESETS as x (x.name)}
						<Button type="button" size="sm" variant={np.name === x.name ? 'secondary' : 'outline'} class="h-7 rounded-full text-xs" aria-pressed={np.name === x.name}
							onclick={() => (np = { name: x.name, kind: x.kind, interval: String(x.hours), unit: 'hours' })}>{x.name} · {x.hours} h</Button>
					{/each}
				</div>
				<div class="grid gap-1.5"><Label for="part-name">What</Label><Input id="part-name" bind:value={np.name} maxlength={80} placeholder="e.g. Lubricate Z rods" required /></div>
				<div class="grid gap-1.5">
					<Label id="part-kind-l">Kind</Label>
					<Select.Root type="single" bind:value={np.kind}>
						<Select.Trigger class="w-full" aria-labelledby="part-kind-l">{kindLabel(np.kind)}</Select.Trigger>
						<Select.Content>{#each kinds as k (k)}<Select.Item value={k}>{kindLabel(k)}</Select.Item>{/each}</Select.Content>
					</Select.Root>
				</div>
				<div class="grid gap-1.5">
					<Label for="part-every">Every</Label>
					<div class="grid grid-cols-2 gap-2">
						<Input id="part-every" type="number" min="1" max="100000" bind:value={np.interval} required />
						<Select.Root type="single" bind:value={np.unit}>
							<Select.Trigger class="w-full" aria-label="Counted in">{np.unit === 'days' ? 'days' : 'print hours'}</Select.Trigger>
							<Select.Content><Select.Item value="hours">print hours</Select.Item><Select.Item value="days">days</Select.Item></Select.Content>
						</Select.Root>
					</div>
				</div>
				<Dialog.Footer>
					<Button type="button" variant="outline" onclick={() => (partOpen = false)}>Cancel</Button>
					<Button type="submit">Add part</Button>
				</Dialog.Footer>
			</form>
		</Dialog.Content>
	</Dialog.Root>

	<Dialog.Root bind:open={logOpen}>
		<Dialog.Content class="sm:max-w-md">
			<Dialog.Header>
				<Dialog.Title>Log service</Dialog.Title>
				<Dialog.Description>Something done to {p.name}, for the logbook.</Dialog.Description>
			</Dialog.Header>
			<form class="grid gap-3" onsubmit={(e) => (e.preventDefault(), addLog())}>
				<div class="grid gap-1.5">
					<Label id="log-kind-l">Kind</Label>
					<Select.Root type="single" bind:value={nl.kind}>
						<Select.Trigger class="w-full" aria-labelledby="log-kind-l">{kindLabel(nl.kind)}</Select.Trigger>
						<Select.Content>{#each kinds as k (k)}<Select.Item value={k}>{kindLabel(k)}</Select.Item>{/each}</Select.Content>
					</Select.Root>
				</div>
				<div class="grid gap-1.5"><Label for="log-date">Date</Label><Input id="log-date" type="date" bind:value={nl.date} required /></div>
				<div class="grid gap-1.5"><Label for="log-note">Note (optional)</Label><Input id="log-note" bind:value={nl.note} maxlength={500} placeholder="e.g. New PTFE tube" /></div>
				<Dialog.Footer>
					<Button type="button" variant="outline" onclick={() => (logOpen = false)}>Cancel</Button>
					<Button type="submit">Save entry</Button>
				</Dialog.Footer>
			</form>
		</Dialog.Content>
	</Dialog.Root>
{/if}
