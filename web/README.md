# Spooler web (SvelteKit)

Spooler's frontend, built with [SvelteKit](https://svelte.dev/docs/kit) and [shadcn-svelte](https://www.shadcn-svelte.com/). How it should look is in the [design guide](../docs/design.md); the history of the move to it is in #143.

It has every page: printers, queue, requests, spools, stats and history, service, files, me, settings and sign-in. It shows live data from Spooler and works in light and dark mode. Spooler serves the build at `/`.

## Run it

Development runs against a Spooler that is already running. The API is proxied to it, and the WebSocket connects to it directly.

```bash
cd web
npm ci
npm run dev        # http://localhost:5173/, against Spooler on http://localhost:8080
npm run check      # type check (svelte-check)
npm test           # unit tests (Vitest), e.g. src/lib/spooler/view.test.ts
npm run build      # static files in web/build, which Spooler serves at /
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
- `static/icon.svg`: Spooler's logo

## Testing without a printer

The buttons send real commands. To try them safely, start the mock Spooler (`python scripts/mock_spooler.py`, made-up printers and data) and point the dev server at it: `SPOOLER_URL=http://localhost:8090 VITE_SPOOLER_WS=ws://localhost:8091/ npm run dev`.
