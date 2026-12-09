# Spooler web (SvelteKit)

The start of Spooler's new frontend, built with [SvelteKit](https://svelte.dev/docs/kit) and [shadcn-svelte](https://www.shadcn-svelte.com/). The plan and the decisions are in #143, and how it should look is in the [design guide](../docs/design.md).

**Status: work in progress.** It has the printer page only. The page shows live data from Spooler: printers, progress, temperatures, the camera, Canvas slots with their Spoolman spools, and queue counts. Everything on the printer card works:

- pause, resume and stop
- the light and the speed
- power and webhook buttons
- the spool picker
- advanced control
- the file browser, with upload and the print options

The other pages (queue, spools, stats, settings and so on) are still to come. The current frontend in `public/` is still the one Spooler serves.

## Run it

Development runs against a Spooler that is already running. The API is proxied to it, and the WebSocket connects to it directly.

```bash
cd web
npm ci
npm run dev        # http://localhost:5173/, against Spooler on http://localhost:8080
npm run check      # type check (svelte-check)
npm test           # unit tests (Vitest), e.g. src/lib/spooler/view.test.ts
npm run build      # static files in web/build, which Spooler serves at / (the current frontend is at /old/)
```

Sign in on Spooler (http://localhost:8080) first. The session cookie belongs to the host, not the port, so the dev page uses it too. Use `localhost` for both, not `127.0.0.1`. To use another Spooler, set `SPOOLER_URL=http://host:8080` for the API and `VITE_SPOOLER_WS=ws://host:8080/` for the WebSocket.

## Layout

- `src/routes/+page.svelte`: the printer page
- `src/lib/spooler/`: Spooler's own code:
  - `live.svelte.ts`: the WebSocket and API state
  - `view.ts`: payload to what the card shows
  - `types.ts`: the payload shapes
  - components: `PrinterCard`, `Controls`, `Reel`, and the dialogs `SpoolPicker`, `ControlDialog`, `FileBrowser`, `PrintOptions` and `ConfirmHost`
  - `confirm.svelte.ts`: one confirmation dialog, used instead of `window.confirm`
- `src/lib/components/ui/`: shadcn-svelte components, added with `npx shadcn-svelte add <name>`
- `src/routes/layout.css`: the theme: Spooler's dark colours and orange accent
- `static/icon.svg`: Spooler's logo, the same file as `public/icon.svg`

## Testing without a printer

The buttons send real commands. To try them safely, point the dev server at a fake Spooler instead of a real one: `SPOOLER_URL=http://localhost:9876 VITE_SPOOLER_WS=ws://localhost:9876/ npm run dev`. The fake Spooler must answer the same WebSocket messages and API calls (`/api/me`, `/api/features`, `/api/queue`, `/api/spoolman/api/v1/spool`).
