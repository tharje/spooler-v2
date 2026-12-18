# Forensics: evidence capture and bundles

Spooler keeps a small, redacted, always-on **recent timeline** in memory (the newest
`RECENT_LIMIT` records). An admin/maintenance user can download it at any time, so a
problem can be exported after it happened.

An explicit **capture session** records into a bounded buffer, optionally including raw
wire frames both ways (`tx` and `rx`) with decoded payloads. Session records are
redacted on write except the exact raw frame text, which is local-only and never included
in a normal ("share") bundle.

## HTTP API (permission: `maintenance`)

| Route | Purpose |
|---|---|
| `GET /api/forensics` | status, active and saved sessions |
| `GET /api/forensics/recent?limit=&printer=` | recent redacted timeline records |
| `POST /api/forensics/start` | `{note?, printer_id?, raw?, pre_roll?}` → session |
| `POST /api/forensics/stop` | `{id}` → saved session |
| `GET /api/forensics/export?id=&raw=0\|1` | zip bundle; no `id` = recent timeline; `raw=1` includes raw frames |
| `DELETE /api/forensics/sessions/<id>` | delete an active or saved session |

Saved sessions and raw data live under `DATA_DIR/forensics/` (0700 dir, 0600 files).
`raw=1` is an explicit local download; raw frames can contain printer identifiers and
must be reviewed before sharing. Raw capture is off by default. Only the requested user's
visible printers are exported, and the non-raw share bundle replaces printer names with
`<redacted>`.

Limits: at most 2 capture sessions can be active at once, at most 1 with raw frames; each
session keeps at most 20,000 records and 16 MiB of encoded data (older/new records past the
budget are dropped and the session is marked `truncated`). Active sessions are memory-only
until stopped, so a crash/restart loses an in-progress capture; the always-on recent ring
starts fresh as well.

## Bundle layout (`bundle_version` 1)

- `manifest.json` — bundle/schema versions, Spooler version, session metadata, device
  summaries, record/wire counts, SHA-256 checksums.
- `timeline.ndjson` — one record per line:
  `v`, `seq`, `ts`/`time`, `subsystem`, `kind` (`intent`, `decision`, `state`, `event`,
  `error`, `tx`, `rx`, `annotation`), `name`, `printer_id`, `print_id`,
  `correlation_id`, redacted `payload`; wire records also carry `raw` only in a full
  bundle or raw file.
- `raw.ndjson` — only with `raw=1`: the wire records including their exact `raw` text.
- `notes.md` — the session note and local-only warning.

## What is recorded

- Always-on timeline: print lifecycle events (via the bus), driver/print-start
  decisions, active-tray transitions, and any event a module records through
  `forensics.record(...)`.
- Capture sessions: every `forensics.record(...)` matching the session (and optional
  printer) plus wire frames recorded by protocol hooks:
  - CC2 MQTT: outgoing requests and incoming `/api_status`/`/api_response` frames.
  - CC1 WebSocket: outgoing `send_cmd` and incoming messages.
- Print start decisions on CC2 include the requested and cleaned `slot_map`, the exact
  sent `1020` config, the cached file metadata (`filament_colour`, `filament_type`, …),
  Canvas slot summaries and the active tray.
- `SPOOLER_DEBUG_RAW=1` also writes raw traffic to `DATA_DIR/raw/` as before (now both
  directions for CC2); keep either raw source private.
- While a capture targets a printer (or all printers), the maintenance user's printer card
  shows a red **Capturing** pill; it follows starts/stops live.

## Privacy and non-goals

Recording never blocks or changes printer behaviour, drops oldest records when bounded,
and never uploads anything. Sensitive keys (`password`, `token`, `secret`, `access_code`,
`serial`, `mainboard`, `hostname`, `ip`, `mac`, `webhook`, …) and known printer secrets
are replaced with `<redacted>` in timeline records; bind strings are scrubbed by the
existing diagnostics redactor. Raw frames are the explicit local-only exception.

## Diagnostic captures (#371)

Under **Settings → Forensics**, **Diagnostic captures** is an opt-in mode (off by
default, `maintenance` permission). Code-defined probes record small, allowlisted
payloads only when their open issue has a matching bug:

- `eta_jump` (#372) — when the remaining-time figure jumps by 300 s or more;
- `pause_unknown` (#373) — when a print pauses without a known reason.

Only the fields listed beside each probe in the UI are kept; no raw frames, filenames,
printer names or identifiers enter a capture. Captures are stored under
`DATA_DIR/forensics/captures/`: at most 64 KiB per capture, 2 MiB in total (oldest
pruned first), deleted after 30 days, and at most 5 active probes (checked by `tests/test_forensics_captures.py`). `GET /api/forensics` lists them;
`GET /api/forensics/captures/<id>` views one, `GET /api/forensics/captures/<id>/download`
builds a redacted contribution bundle (manifest with probe/issue/version/printer
type/firmware/fields only), and `DELETE /api/forensics/captures/<id>` deletes it.
Nothing is uploaded; attach the downloaded bundle to the issue yourself.

Developer check (never called by the server): `python scripts/check_forensics_probes.py`
uses `gh` to verify every probe's issue is open and every open `needs-forensics` issue
has an active probe.
