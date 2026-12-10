<script lang="ts">
	// What a print request says, like _reqDetailsHtml() in the previous interface:
	// when it's needed and when it should be printed, the link, colour, material
	// and number, the note, pictures and files, the queue job, the reply and a
	// problem. Shared by the queue's Inbox card and the Requests page; compact
	// (on the board) counts the pictures and leaves the note out.
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Clock, Download, ExternalLink, Image, Printer, TriangleAlert } from '@lucide/svelte';
	import { live } from './live.svelte';
	import { IMAGE, requestDates, requestHost } from './requests';
	import type { PrintRequest } from './types';
	import { viewer } from './viewer.svelte';

	let { r, compact = false }: { r: PrintRequest; compact?: boolean } = $props();

	const fileUrl = (name: string) => `/api/requests/${encodeURIComponent(r.id)}/files/${encodeURIComponent(name)}`;
	const chips = $derived([r.colour, r.material, (r.quantity ?? 1) > 1 ? `×${r.quantity}` : ''].filter(Boolean));
	const pics = $derived((r.files ?? []).filter((f) => IMAGE.test(f.name)));
	const others = $derived((r.files ?? []).filter((f) => !IMAGE.test(f.name)));
	// Only http(s) links are links; the server refuses anything else too.
	const link = $derived(/^https?:\/\//i.test(r.link ?? '') ? r.link! : '');
	const dates = $derived(requestDates(r, live.now * 1000));
	const job = $derived(
		r.job ? `${r.job.filename ?? ''}${r.stage === 'printing' && r.job.printer_id ? ` on ${live.printers[r.job.printer_id]?.name ?? r.job.printer_id}` : ''}` : ''
	);
</script>

{#if dates.length}
	<div class="flex flex-wrap gap-x-3 gap-y-0.5 text-xs">
		{#each dates as d, i (i)}
			<span class="flex items-center gap-1 {d.late ? 'text-danger font-medium' : i === 0 && r.estimate ? 'text-info' : 'text-muted-foreground'}">
				{#if d.late}<TriangleAlert class="size-3.5" />{:else}<Clock class="size-3.5" />{/if}{d.text}{d.late ? ' · late' : ''}
			</span>
		{/each}
	</div>
{/if}
{#if link}<a class="text-primary flex w-fit items-center gap-1 text-xs hover:underline" href={link} target="_blank" rel="noopener noreferrer">{requestHost(link)}<ExternalLink class="size-3" /></a>{/if}
{#if chips.length}<div class="flex flex-wrap gap-1">{#each chips as c (c)}<Badge variant="outline">{c}</Badge>{/each}</div>{/if}
{#if r.note && !compact}<div class="bg-muted rounded-md px-2 py-1.5 text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">{r.note}</div>{/if}
{#if pics.length && compact}
	<div class="text-muted-foreground flex items-center gap-1 text-xs"><Image class="size-3.5" />{pics.length} {pics.length === 1 ? 'picture' : 'pictures'}</div>
{:else if pics.length}
	<div class="flex flex-wrap gap-1.5">
		{#each pics as f, i (f.name)}
			<button type="button" aria-label="Show {f.name}" onclick={() => viewer.open(pics.map((x) => ({ src: fileUrl(x.name), alt: x.name })), i)}>
				<img src={fileUrl(f.name)} alt={f.name} loading="lazy" class="bg-muted size-16 rounded-md object-cover" />
			</button>
		{/each}
	</div>
{/if}
{#if others.length}
	<div class="flex flex-wrap gap-x-3 gap-y-0.5 text-xs">
		{#each others as f (f.name)}<a class="text-primary flex items-center gap-1 hover:underline" href={fileUrl(f.name)} download><Download class="size-3.5" />{f.name}</a>{/each}
	</div>
{/if}
{#if job}<div class="text-muted-foreground flex items-center gap-1 text-xs [overflow-wrap:anywhere]"><Printer class="size-3.5 shrink-0" />Queue: {job}</div>{/if}
{#if r.reply}<div class="text-muted-foreground border-l-2 pl-2 text-xs italic">“{r.reply}”</div>{/if}
{#if r.problem}
	<div class="border-danger/40 bg-danger/15 text-danger flex items-start gap-1.5 rounded-md border px-2 py-1.5 text-xs"><TriangleAlert class="mt-px size-3.5 shrink-0" />{r.problem}</div>
{/if}
