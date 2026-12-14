<script lang="ts">
	// A printer's error codes, as the panel in the previous interface: the
	// errors it reported in past prints, and the code reference for its type,
	// searchable by number. A code asked for (from the printer card) is opened,
	// marked and scrolled to.
	import { untrack } from 'svelte';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Collapsible from '#lib/components/ui/collapsible/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { ChevronRight, CircleAlert, Search } from '@lucide/svelte';
	import { categoryName, codeIssueUrl, filterCodes, type ErrorCode, type ErrorEntry } from './service';

	let { errors, codes, type, code = null }: { errors: ErrorEntry[]; codes: ErrorCode[]; type: string | null | undefined; code?: string | null } = $props();

	let search = $state('');
	let open = $state<Record<string, boolean>>({});
	const shown = $derived(filterCodes(codes, search));
	const isAsked = (c: ErrorCode) => code != null && String(c.code) === code;

	// The code asked for starts open; scrolling waits until its row is drawn.
	$effect(() => {
		const c = code;
		if (c != null) untrack(() => (open = { ...open, [c]: true }));
	});
	function scrollTo(node: HTMLElement, on: boolean) {
		if (on) setTimeout(() => node.scrollIntoView({ block: 'center' }), 50);
	}
</script>

<section aria-labelledby="err-history" class="space-y-2">
	<h2 id="err-history" class="text-muted-foreground text-xs font-semibold tracking-wider uppercase">Error history</h2>
	<Card.Root class="py-2">
		<Card.Content class="divide-y px-4">
			{#each errors as e, i (i)}
				<div class="flex gap-3 py-2.5 text-sm">
					<CircleAlert class="text-danger mt-0.5 size-4 shrink-0" aria-hidden="true" />
					<div class="min-w-0">
						<div>{e.error_message || 'Print error'}{#if e.error_code != null}{" "}<span class="text-muted-foreground">(code {e.error_code})</span>{/if}</div>
						<div class="text-muted-foreground truncate text-xs">{e.timestamp ? e.timestamp.replace('T', ' ').slice(0, 16) : 'Unknown time'}{e.filename ? ` · ${e.filename}` : ''}</div>
					</div>
				</div>
			{:else}
				<p class="text-muted-foreground py-2 text-sm">No print errors recorded.</p>
			{/each}
		</Card.Content>
	</Card.Root>
</section>

<section aria-labelledby="err-codes" class="mt-6 space-y-2">
	<h2 id="err-codes" class="text-muted-foreground text-xs font-semibold tracking-wider uppercase">Error code reference{type ? ` · ${type.toUpperCase()}` : ''}</h2>
	{#if !codes.length}
		<p class="text-muted-foreground text-sm">No error code reference for this printer type yet.</p>
	{:else}
		<div class="relative max-w-xs">
			<Search class="text-muted-foreground pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2" aria-hidden="true" />
			<Input type="search" inputmode="numeric" bind:value={search} placeholder="Search by code number…" aria-label="Search error codes by number" class="pl-8" />
		</div>
		<p class="sr-only" role="status" aria-live="polite">{search.trim() ? `${shown.length} codes match` : ''}</p>
		<Card.Root class="py-2">
			<Card.Content class="divide-y px-2">
				{#each shown as c (c.code)}
					{@const k = String(c.code)}
					<Collapsible.Root bind:open={() => !!open[k], (v) => (open = { ...open, [k]: v })} class="rounded-lg {isAsked(c) ? 'bg-primary/8' : ''}">
						<div use:scrollTo={isAsked(c)}>
							<Collapsible.Trigger class="hover:bg-accent/50 flex w-full items-center gap-3 rounded-lg px-2 py-2.5 text-left text-sm">
								<span class="min-w-14 font-mono font-semibold tabular-nums">{c.code}</span>
								<span class="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
									<span>{c.message || 'Unknown code'}</span>
									<Badge variant="secondary" class="text-muted-foreground font-normal">{categoryName(c.category)}</Badge>
								</span>
								<ChevronRight class="text-muted-foreground size-4 shrink-0 transition-transform {open[k] ? 'rotate-90' : ''}" aria-hidden="true" />
							</Collapsible.Trigger>
						</div>
						<Collapsible.Content class="grid gap-1.5 px-2 pb-3 text-sm sm:pl-19">
							<div><span class="text-muted-foreground inline-block min-w-26">What it means</span> {c.message || 'Not described yet.'}</div>
							{#if c.action}<div><span class="text-muted-foreground inline-block min-w-26">Fix tip</span> {c.action}</div>{/if}
							<div class="text-muted-foreground mt-1 text-xs">
								{c.action ? 'Know more about this one, or found a different fix?' : 'No fix tip for this one yet. Know what causes or fixes it?'}
								<a href={codeIssueUrl(c, type)} target="_blank" rel="noopener" class="text-primary underline underline-offset-2">Tell us on GitHub</a>
							</div>
						</Collapsible.Content>
					</Collapsible.Root>
				{:else}
					<p class="text-muted-foreground px-2 py-2 text-sm">No code matches that number.</p>
				{/each}
			</Card.Content>
		</Card.Root>
	{/if}
</section>
