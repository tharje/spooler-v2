<script lang="ts">
	// One plugin item (#182): its components drawn with Spooler's own parts.
	// Every string is plain text (Svelte escapes it); nothing a plugin sends is HTML.
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { ExternalLink } from '@lucide/svelte';
	import { isExternal, type Tone, type UIItem } from './plugin-ui';
	import { pluginIcon } from './plugin-icons';
	import { pluginUi } from './plugin-ui.svelte';

	let { item, class: className = '' }: { item: UIItem; class?: string } = $props();

	const TEXT: Record<Tone, string> = {
		neutral: 'text-foreground',
		info: 'text-info',
		success: 'text-success',
		warning: 'text-warning',
		danger: 'text-danger'
	};
	const BADGE: Record<Tone, string> = {
		neutral: 'bg-secondary text-secondary-foreground',
		info: 'bg-info/15 text-info',
		success: 'bg-success/15 text-success',
		warning: 'bg-warning/15 text-warning',
		danger: 'bg-danger/15 text-danger'
	};
</script>

<div class="flex flex-col gap-3 {className}">
	{#each item.components as c, i (i)}
		{#if c.component === 'text'}
			{@const Icon = pluginIcon(c.data.icon)}
			<p class="flex items-start gap-1.5 text-sm break-words {c.data.tone ? TEXT[c.data.tone] : ''}">
				{#if Icon}<Icon class="mt-0.5 size-4 shrink-0" aria-hidden="true" />{/if}
				{#if c.data.href && isExternal(c.data.href)}
					<a href={c.data.href} target="_blank" rel="noopener noreferrer external" class="underline underline-offset-4">{c.data.text}<ExternalLink class="ml-1 inline size-3" aria-label="(opens in a new tab)" /></a>
				{:else if c.data.href}
					<a href={c.data.href} class="underline underline-offset-4">{c.data.text}</a>
				{:else}
					<span>{c.data.text}</span>
				{/if}
			</p>
		{:else if c.component === 'badge'}
			{@const Icon = pluginIcon(c.data.icon)}
			<Badge variant="secondary" class="max-w-full {BADGE[c.data.tone ?? 'neutral']}">
				{#if Icon}<Icon aria-hidden="true" />{/if}<span class="truncate">{c.data.text}</span>
			</Badge>
		{:else if c.component === 'kv'}
			<dl class="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
				{#each c.data.rows as row, r (r)}
					<dt class="text-muted-foreground break-words">{row.label}</dt>
					<dd class="break-words">{row.value}</dd>
				{/each}
			</dl>
		{:else if c.component === 'table'}
			<div class="overflow-x-auto">
				<table class="w-full text-sm">
					<thead>
						<tr class="text-muted-foreground border-b text-left">
							{#each c.data.columns as col, k (k)}<th scope="col" class="px-2 py-1.5 font-medium first:pl-0">{col}</th>{/each}
						</tr>
					</thead>
					<tbody>
						{#each c.data.rows as row, r (r)}
							<tr class="border-b last:border-0">
								{#each row as cell, k (k)}<td class="px-2 py-1.5 break-words first:pl-0">{cell}</td>{/each}
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{:else if c.component === 'progress'}
			<div class="space-y-1">
				{#if c.data.label || c.data.text}
					<div class="flex justify-between gap-2 text-sm">
						<span>{c.data.label ?? ''}</span><span class="text-muted-foreground tabular-nums">{c.data.text ?? `${Math.round(c.data.percent)} %`}</span>
					</div>
				{/if}
				<Progress value={c.data.percent} aria-label={c.data.label || 'Progress'} />
			</div>
		{:else if c.component === 'button'}
			{@const Icon = pluginIcon(c.data.icon)}
			{@const id = `${item.plugin_id}/${c.data.action}/${item.key}`}
			<Button variant="outline" size="sm" class="w-fit" disabled={pluginUi.busy[id]}
				onclick={() => pluginUi.press(item, c.data.action, c.data.label, c.data.confirm)}>
				{#if Icon}<Icon aria-hidden="true" />{/if}{c.data.label}
			</Button>
		{/if}
	{/each}
</div>
