# Contributing to Spooler

Thank you for helping. Bug reports, test results from your own printer, ideas and pull requests are all welcome, and the smallest ones (a typo, a firmware version that works for you) are as useful as the big ones.

## Reporting a problem or sharing a test result

- In Spooler, use **Report bug** in the footer. It prepares an issue with your Spooler version, printer types and firmware, and recent log lines, with IP addresses, serial numbers and access codes removed.
- Or open an issue and pick a template: bug report, feature request, or *Works (or not) on my printer*.
- Please never post IP addresses, serial numbers, access codes, passwords or API keys.

## Running Spooler for development

```bash
git clone https://github.com/spooler-v2/spooler-v2.git
cd spooler-v2
git checkout dev
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt
venv/bin/ruff check .
venv/bin/pytest -n auto
```

To run Spooler itself without Docker, use `./setup.sh` (see the README). The tests run offline against fixtures: you do not need a printer or a Spoolman instance. The same suite runs on every pull request, and the Docker image is only built once the tests pass. The frontend is a SvelteKit + shadcn-svelte app in `web/`, served at `/`; Docker builds it for you, so running Spooler still needs no Node. The previous frontend, plain HTML, CSS and JavaScript in `public/`, is at `/old/` for one release, and at `/` when `web/` isn't built.

### Trying the buttons without a printer

```bash
venv/bin/python scripts/mock_spooler.py
```

starts Spooler with made-up data and a made-up CC1 and CC2 on 127.0.0.1 that speak the printers' own protocols, so Start, Pause, Stop, Files and the light go through the real server and driver. Sign in at http://127.0.0.1:8090/ as `boss` (admin) or `emma` (family), password `secret12`; a print takes three minutes (`--minutes`). It uses ports 8090–8093, 3030 and 1883 (the CC2's MQTT; if a local broker holds it, the CC2 is skipped), keeps its data in a folder of its own, and leaves a Spooler on the default ports alone. Build `web/` once first (`cd web && npm ci && npm run build`), or the page at `/` tells you how to build it. Not simulated yet: uploads, the camera and Spoolman.

## Optional tooling

`pytest-xdist` and `pytest-testmon` are in `requirements-dev.txt`; `venv/bin/pytest -n auto` runs
the suite in parallel (about 15 s instead of 80 s on a 6-core machine) and `--testmon` runs only the
tests affected by the last change after one full run. The remaining extras are optional and can be
installed into the same venv with

```bash
venv/bin/pip install pytest-timeout pytest-cov pytest-socket
```

- `--timeout=60` turns a hang into a failure instead of a stuck terminal.
- `--cov=. --cov-report=term-missing` shows what a change left untested.
- `--disable-socket --allow-unix-socket --allow-hosts=127.0.0.1,::1,localhost`
  proves the suite stays off the internet; the loopback allowances are needed for the fake HTTP and
  WebSocket servers.

Outside Python: `entr` restarts `server.py` on a change (it has no hot reload), `py-spy` profiles a
running Spooler without code changes, and `gitleaks` scans a commit before it goes to a public
repository.

If a tool should be enforced in CI rather than offered as an option, propose it in an issue first:
the project keeps its dependency list short on purpose.

## Pull requests

1. Branch from **`dev`** and open the pull request against `dev`. `main` only holds released versions.
2. Keep a pull request to one change. A small, focused change is reviewed and merged faster.
3. Add or update tests for what you change (`tests/`), and make sure `ruff check .` and `pytest` pass.
4. Write the commit message as a short sentence about what changes for the user, for example *Layer notification: once per print*.
5. For the interface, follow the [design guide](docs/design.md): the colours, type and CSS rules, and check the page in both light and dark mode.
6. If you add or change something a user sees or sets, update its page in the [user guide](guide/docs/) in the same pull request. Screenshots come from `scripts/mock_spooler.py` with its made-up data, never from your own printers. `cd guide && npm ci && npm start` shows the guide while you write.
7. Say in the pull request how you tested it, and on which printer and firmware if it touches the printer code.
8. Do not put personal data in the repository: use `example.com` and `192.0.2.x` as example addresses, never real IP addresses, serial numbers, e-mail addresses or tokens.
9. By contributing you agree that your work is released under the project's license, [AGPL-3.0](LICENSE).

If you are unsure whether an idea fits, open an issue first and ask.

## Printers and firmware

Spooler talks to printers with protocols that are not officially documented, so changes can break when a manufacturer updates its firmware.

- A firmware version that works for you can be added to [`printers/tested_firmware.json`](printers/tested_firmware.json) in a pull request. Say how you tested it.
- Please do not add support for a protocol command to the printer code unless it has been tried on a real printer. Mark anything you could not verify as unverified.
- Notes on the protocols are in `CC2_INTEGRATION.md` and in the README.

## Good first contributions

- Test Spooler on a printer or firmware that is not in the tested list and report the result.
- Documentation: unclear steps, missing screenshots, typos.
- Printer error messages that are missing or worded unclearly (`printers/error_codes.py`).
- Issues labelled `help wanted`.
