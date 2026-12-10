# AGENTS.md — Spooler

Local web GUI for Elegoo Centauri Carbon printers (CC1/CC2), plus PrusaLink and Moonraker. Python 3.12 asyncio backend; plain JavaScript in `public/`, migrating page by page to SvelteKit in `web/`. One process, no external service required.

## Commands

```bash
venv/bin/pytest                         # full suite (offline; no printer, Spoolman or network)
venv/bin/pytest tests/test_cc2.py -k upload
./setup.sh                              # run without Docker (venv + server.py)
docker compose -f docker-compose.dev.yml up --build
scripts/docker-smoke-test.sh            # build the image, check /api/health

cd web && npm ci                        # the new frontend, built with Node
cd web && npm run check && npm test && npm run build
```

Gates: the full suite, mypy, ruff, the `web/` check, tests and build, and the Docker smoke test.

## How work happens

`CONTRIBUTING.md` is the contributor-facing version of these steps; this section adds what an agent
needs on top of it.

- Features start as an issue; bug fixes may go straight to a PR. Comment on an issue to claim it.
- Branch from `dev`, open the PR against `dev`. `main` holds releases.
- **Red first.** Every fix or feature comes with a test that fails without it. A bug report needs that failing test before the claim.
- One change per PR. No drive-by refactors, reformatting or unrelated fixes.
- Commit message: one sentence about what changes for the user. The changelog is written when a release is cut, not per PR; the PR description says what changes for the user.
- Releases are cut by the maintainer; agents open PRs and stop there.
- Never force-push `dev`, `main`, or a branch someone else has committed to or is reviewing; merge `dev` in instead.

## Dependencies

- Default is the Python standard library for the backend, and the agreed `web/` stack for the frontend (SvelteKit, shadcn-svelte, Tailwind). Existing backend dependencies: `websockets`, `aiomqtt`, `bcrypt`, `pywebpush`.
- Another runtime dependency, an npm package, a framework or a service needs agreement first (in the issue or the PR). By default, wait for that approval before building on it, and name the reason and the install cost.
- Users install with Docker or `setup.sh`; nothing they run needs Node, a compiler or an extra service. Docker builds `web/`. `setup.sh` will install the built `web/` from release assets, which is not in place yet — keep Node out of it. The container is the reference environment.

## Running a dev instance

- Use the in-repo venv for everything (`venv/bin/pytest`, `venv/bin/python server.py`); the system Python lacks the dependencies.
- Keep `DATA_DIR` outside the checkout (for example `~/.local/share/spooler-dev`) so development data and dumps never land in git. The test suite redirects its own paths; debug scripts need `DATA_DIR=/tmp/spooler-debug/<dir>` at import time.
- `server.py` does not hot-reload: restart it after every `.py` change. Frontend files are read from disk, so only the browser needs a reload.
- Start a long-running dev server detached from the launching shell, and stop it with SIGTERM so it can close the MQTT session cleanly.
- If `/tmp` is a different filesystem from the checkout, pass `--basetemp` to pytest; otherwise `test_print_requests` fails with EXDEV on `os.replace`.
- For `web/`, see `web/README.md`: `npm run dev` runs against a Spooler that is already running, with `SPOOLER_URL` and `VITE_SPOOLER_WS` to point it elsewhere.

## Architecture (2.x)

- `state.py` is the runtime hub (`printers`, `browser_clients`, `tray_map`, the event bus) and imports nothing from this project. Keep new modules free of import cycles around it.
- A new consumer of printer events subscribes to the bus, wired in `channels.wire()`; it is not a call from `printers/base.py` out to a feature. Some 2.x code still calls features directly (`printers/base.py` imports `notify`, `push` and others); that is debt to remove when you touch it, not a pattern to copy.
- `printers/base.py to_dict()` is the one canonical state shape, including the numeric keys. Server-side code reads canonical keys; protocol-specific keys stay in the payload for the browser.
- `printers/` holds the connection base plus one class per protocol. Printer commands are reverse-engineered: never add one that has not been verified against a real printer, and note the firmware in `printers/tested_firmware.json`.
- Drivers declare their capabilities from `capabilities.py`; `tests/test_capabilities.py` fails if a driver declares a name the registry does not know.
- The first entry of `changelog.json` (repo root) is the version. `/api/health`, image tags and the smoke test read it.
- A 3.x architecture is under discussion in tharje/spooler-v2#163. Add its rules here when they are agreed; until then this section describes `dev`.

## Backend

- Async everywhere; a blocking call in the loop needs `asyncio.to_thread`.
- mypy checks the whole server tree (`files = .`, tests, `venv/` and `scripts/` excluded) and ruff is clean. Validate at every trust boundary (HTTP, MQTT, printer input) and fail with an actionable message. Never swallow an error.
- Every authenticated action checks the caller's permission (`users.has_permission`), and every list filters to the printers the caller may see (`users.visible_printer_ids`); not seeing a printer also means not controlling it. Personal data (Me, notification settings, one's own jobs) is per user. Test the refusal and the invisibility, not only the happy path.
- Concurrency: when a race appears, serialize the actor and fix the mechanism, not each collision site.

## Frontend

- `public/` (plain JS): `index.html` loads every `app-*.js` exactly once in a fixed order, `app-core.js` first and `app-boot.js` last; each file starts with `"use strict";`. `tests/test_frontend_split.py` enforces this. `index.html` names the scripts without `?v=`; Spooler adds the version.
- `web/` (SvelteKit + shadcn-svelte): follow `docs/design.md` (#161) for looks and components. Use shipped shadcn components first; propose a new Spooler component and wait for agreement before building it. Styles live in the theme; a value that comes from data is a CSS variable on the element, never an inline `style`.
- New pages go to `web/`. A change to a page that only exists in `public/` goes there, and the two frontends stay in step until `public/` is gone (#143).
- A page must match the current frontend before it replaces it: same information, same behaviour, no missing states.
- Test the buttons and flows against a mock Spooler with made-up printers and pictures, never someone's real printer. The shared mock is still to be added (#143); until then point `web/` at a Spooler you own and expect the commands to reach its printer.
- Check a new page in light and dark mode and at 360 px before asking for review.
- `docs/demo/` is the maintainer's demo build of `public/`; a PR never edits or regenerates it.

## Testing

- The suite runs offline. `tests/conftest.py` redirects every file-backed path into `tmp_path`; a new file-backed module must add its constants there or state leaks between tests.
- `persistence.py` resolves `DATA_DIR` at import time; patch the bound `Path` objects, not the environment.
- `pytest.ini` sets `asyncio_mode = auto`; async tests need no marker.
- Test against the real contract (HA discovery grammar, Spoolman API), never against strings the same code produces. Pin a fake's contract explicitly: a wrong fake makes every test pass.
- One assembly test per startup wiring that drives `channels.wire()`, not the handler directly.
- `web/` logic is tested with Vitest in a file next to it (for example `view.test.ts`), run with `npm test`.
- Hardware claims name the firmware and the test that proved them.

## Public project

- The repo is public. Bug reports, issues and PRs carry no IP addresses, hostnames, serials, tokens, screenshots of personal data or infrastructure detail. Describe the observation generically; keep local specifics out.
- A vulnerability found while working is reported privately as `SECURITY.md` describes — never in a public issue, PR or comment.
- A change to the external API updates `docs/external-api.md` in the same PR; others use it as a contract.
- `SPOOLER_DEBUG_RAW=1` dumps raw printer traffic, which can contain serials and access codes. Never enable it by default and never commit the dumps.

## Gotchas

- The Dockerfile's `COPY *.py` is a glob on purpose; an explicit list silently drops new top-level modules.
- `websockets` is pinned in `requirements.txt` and in the Dockerfile; keep both in sync.
- Kill what you spawn. Find stragglers by PID and kill by PID.
- A production observation that contradicts a green suite is signal, not noise: reconcile every log line and history entry before concluding.
