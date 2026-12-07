# Spooler web (SvelteKit)

The start of Spooler's new frontend, built with [SvelteKit](https://svelte.dev/docs/kit) and [shadcn-svelte](https://www.shadcn-svelte.com/). The plan and the decisions are in #143.

**Status: prototype.** It has the printer page only, with made-up data (the same printers and camera pictures as the web demo). It is not connected to Spooler yet. The current frontend in `public/` is still the one Spooler serves.

## Run it

```bash
cd web
npm ci
npm run dev        # http://localhost:5173
npm run build      # static files in web/build
```

## Layout

- `src/routes/+page.svelte`: the printer page
- `src/lib/spooler/`: Spooler's own components (`PrinterCard`, `Reel`)
- `src/lib/components/ui/`: shadcn-svelte components, added with `npx shadcn-svelte add <name>`
- `src/routes/layout.css`: the theme: Spooler's dark colours and orange accent
- `static/icon.svg`: Spooler's logo, the same file as `public/icon.svg`
