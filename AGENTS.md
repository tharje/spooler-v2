# AGENTS.md — Spooler

Local web GUI for Elegoo Centauri Carbon printers (CC1/CC2), plus PrusaLink and Moonraker. Python 3.12 asyncio backend; the frontend is SvelteKit + shadcn-svelte in `web/`. One process, no external service required.

## Commands

```bash
venv/bin/pytest -n auto                 # full suite, parallel (offline; no printer, Spoolman or network)
venv/bin/pytest --testmon               # only tests affected since the last full run
venv/bin/pytest tests/test_cc2.py -k upload
./setup.sh                              # run without Docker (venv + server.py)
docker compose -f docker-compose.dev.yml up --build
scripts/docker-smoke-test.sh            # build the image, check /api/health

cd web && npm ci                        # the new frontend, built with Node
cd web && npm run check && npm test && npm run build
cd guide && npm ci && npm run build      # the user guide (Docusaurus); fails on broken links
```

Gates: the full suite, mypy, ruff, the `web/` check, tests and build, the `guide/` build, and the Docker smoke test.

### Fast test loop

The full suite is ~15 s with `-n auto` on a 6-core machine (~80 s serial); `--testmon` narrows an
iteration further. Use `--testmon` while iterating, but run the full suite before a PR. Keep tests
fast by construction:

- `tests/conftest.py` runs bcrypt at cost 4 (production stays 12); do not change the production cost.
- Test HTTP servers pass `poll_interval=0.02` to `serve_forever`, so `shutdown()` does not wait the 0.5 s default.
- Prefer monkeypatching intervals/timeouts or using an immediate push on connect (see `scripts/mock/cc2.py`) over
  real `sleep`/waiting for a periodic tick. Test-only timeouts belong in the test, not in production code.

## How work happens

`CONTRIBUTING.md` is the contributor-facing version of these steps; this section adds what an agent
needs on top of it.

- Features start as an issue; bug fixes may go straight to a PR. Comment on an issue to claim it.
- Branch from `dev`, open the PR against `dev`. `main` holds releases.
- **Red first.** Every fix or feature comes with a test that fails without it. A bug report needs that failing test before the claim.
- One change per PR. No drive-by refactors, reformatting or unrelated fixes.
- **Aim for the real fix.** Think past the immediate patch: question the architecture, the process and the UI. A breaking change is acceptable when it removes the cause; do not keep a worse design only to avoid one.
- **Agree before breaking.** A breaking change (data format, API, UI flow, permissions, dependency) is discussed and decided in the issue or PR first. Until that agreement, keep the current contract working; never break it as a side effect.
- **Self-review before the PR.** Re-read your own diff against the issue and the standards before opening it. For a change that touches storage, auth, the external API, concurrency or a schema — or where you had to make a design call — run the `code-review` skill (Standards + Spec). Docs, typos and mechanical test-only changes need a read-through, not the full pass.
- **Review findings.** Fix a hard finding (a documented-standard breach or a definite defect) immediately, before pushing the fix. Keep a debatable finding out of the change and open a separate ticket for a later review and fix. This applies to every review, including the maintainer's.
- **The guide moves with the feature.** A PR that adds or changes something a user sees or sets updates its page in `guide/docs/` (the user guide, published at https://spooler-v2.github.io/guide/) in the same PR. Screenshots come only from `scripts/mock_spooler.py` with its made-up data, never from a real install. Build it with `cd guide && npm ci && npm run build`; a broken link fails the build.
- Commit message: one sentence about what changes for the user. The changelog is written when a release is cut, not per PR; the PR description says what changes for the user.
- Releases are cut by the maintainer; agents open PRs and stop there. A beta or dev image is not a release: a maintainer can build one from any ref with the **Build a beta or dev image** workflow (Actions, `workflow_dispatch`); it never moves `:latest`, and a tagged release still does. Build a pull request's ref only after someone with write access has read it: the result carries the official channel tag. A beta built from `v3` keeps its history in SQLite, so going back to the 2.x `:latest` image needs the README's "Downgrading to 2.x" steps and a copy of the data folder first.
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
- A 3.x architecture is under discussion in spooler-v2/spooler-v2#163. Add its rules here when they are agreed; until then this section describes `dev`.

## Backend

- Async everywhere; a blocking call in the loop needs `asyncio.to_thread`.
- mypy checks the whole server tree (`files = .`, tests, `venv/` and `scripts/` excluded) and ruff is clean. Validate at every trust boundary (HTTP, MQTT, printer input) and fail with an actionable message. Never swallow an error.
- Every authenticated action checks the caller's permission (`users.has_permission`), and every list filters to the printers the caller may see (`users.visible_printer_ids`); not seeing a printer also means not controlling it. Personal data (Me, notification settings, one's own jobs) is per user. Test the refusal and the invisibility, not only the happy path.
- Concurrency: when a race appears, serialize the actor and fix the mechanism, not each collision site.

## Frontend

- `web/` (SvelteKit + shadcn-svelte): follow `docs/design.md` (#161) for looks and components. Use shipped shadcn components first; propose a new Spooler component and wait for agreement before building it. Styles live in the theme; a value that comes from data is a CSS variable on the element, never an inline `style`.
- Test the buttons and flows against a mock Spooler with made-up printers and pictures, never someone's real printer. Start it with `python scripts/mock_spooler.py` (see CONTRIBUTING).
- Check a new page in light and dark mode and at 360 px before asking for review.
- `docs/demo/` is the maintainer's demo build of `web/`; a PR never edits or regenerates it.
- **3.x frontend compatibility (proposal #163/#182, `docs/frontend-compatibility.md`):** one `web/` tree, no `ui-v3` branch. 2.5 is the last 2.x line — maintenance only, frontend fixes may still land — and the compatibility anchor: those fixes merge forward into `v3`, and no 3.0 features (including the slot host) go onto 2.5. 3.0 keeps the 2.5 API and ports for one minor (#186) and adds plugin UI only through an additive, versioned `/api/ui` slot contract. The 2.5 UI treats a missing endpoint as contract 0 and ignores unknown slots; core slots are declarative and rendered by Spooler components, never plugin HTML/JS. Read that note before changing either side.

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
- A change to the external API updates `guide/docs/api.md` in the same PR; others use it as a contract.
- `SPOOLER_DEBUG_RAW=1` dumps raw printer traffic, which can contain serials and access codes. Never enable it by default and never commit the dumps.

## Gotchas

- The Dockerfile's `COPY *.py` is a glob on purpose; an explicit list silently drops new top-level modules. Packages are copied explicitly (`COPY printers/`, `COPY power/`, `COPY notify/`); add a line when a module moves into a new package.
- `websockets` is pinned in `requirements.txt` and in the Dockerfile; keep both in sync.
- Kill what you spawn. Find stragglers by PID and kill by PID.
- A production observation that contradicts a green suite is signal, not noise: reconcile every log line and history entry before concluding.
