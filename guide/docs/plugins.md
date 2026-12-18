---
sidebar_position: 11
sidebar_label: Plugins
---

# Writing a plugin

> The plugin contract (issue #144). Settings, secrets and plugin storage (§7),
> UI slots (§6, contract 1), the print-start check (its own contract 1) and
> notifications (§8) are in `api_version` 1. HTTP routes belong to the
> transport work (#184), so `core.http` is not here. A manifest declaring
> `[[ui]]` entries the core does not know is refused with that reason rather
> than loaded half-way.

A plugin is a directory under `DATA_DIR/plugins/<id>/` with a `plugin.toml` and a
Python entry module. Spooler validates the manifest, orders plugins by what they
require and calls `setup(core)`. A plugin reads state and reacts to occurrences;
it never imports Spooler modules and never owns delivery or lifecycle.

```toml
id = "print-log"                 # lowercase letters, digits, '_' and '-'
name = "Print log"
version = "1.0.0"
api_version = 1
entry = "plugin.py"
requires = ["printer.layer"]     # capabilities, and `plugin:<id>` for another plugin
```

`requires` is not a load gate: a capability exists per printer, so a printer
that lacks one is reported in the activation report and the plugin degrades.
An unknown capability, a plugin that is not installed, a cycle, a forbidden
import or an `api_version` this build does not know refuses the plugin.

## When a plugin does not start

A plugin that is refused or fails never stops the others from loading, and the
reason is visible without the log: it becomes a `plugin/refused`,
`plugin/load_failed` or `plugin/disabled` record, and the diagnostics report
(Settings → Report problem) has a `Plugins` section with each plugin's state
and, when it is not running, the error that stopped it. Both are shown to a
user with the `maintenance` permission only: a plugin error can name a file or
a printer, like the log tee. A removed or renamed plugin id is not mistaken for
a failure (uninstall is explicit).

## The core object

```python
def setup(core):
    core.on("lifecycle:start", on_start)
    core.on("event:print_started", on_started)
    core.on("event:print_complete", on_finished)
    core.on("event:print_cancelled", on_finished)
    core.on("event:print_error", on_finished)
    core.prints.on_change(on_record)
    core.printers.on_change(on_printer_changed)
```

- `core.on(name, handler)` is the only registration path. Names are
  `lifecycle:<name>`, `event:<name>`, `action:<name>` and `check:<name>`; an
  unknown name is refused at registration. A sync handler runs in the plugin executor, an async
  one on the loop; both have the same deadline (5 s, 10 s for setup/install/
  upgrade/start). Five consecutive failures of one handler disable the plugin.
- `core.prints` — `current(printer_id)`, `get(print_id)`, `recent(limit)`,
  `query(printer_id=..., from_ts=..., to_ts=..., result=..., material=...,
  text=..., reference=..., ended_after=..., newest_first=..., limit=...)`,
  `on_change(handler)`. Records are read-only snapshots.
- `core.printers` — `list()`, `get(id)`, `capabilities(id)`, `on_change(handler)`
  (coalesced to at most one call per printer per second). Only canonical keys
  reach a plugin (a whitelist in `plugins/host.py`): no IPs, serials, camera
  URLs, raw `status`/`attrs` or protocol payloads. Every value is a deep copy.
- `core.tasks.spawn(coro)` — cancelled at stop or suspend.
- Lifecycle: `install`, `upgrade`, `start`, `stop`, `suspend`, `resume`,
  `settings_changed`, `printers_changed`, `capabilities_changed`, `uninstall`.
  Installation and upgrade are tracked by the host, not by the plugin. A
  suspended plugin carries the reason in the `suspend` payload.
- `setup` runs before `install`/`upgrade`/`start`: a handler cannot receive a
  signal before it exists. A failing `install`, `upgrade` or `start` handler
  disables the plugin (only `setup` can fail earlier, which marks it failed).
- Every signal has a payload version in the registry. Lifecycle payloads carry
  `plugin_id`; every event carrying a printer occurrence carries `printer_id`
  (`startup_complete` carries none). The occurrence's own details live in
  `data`; a plugin re-reads `core.prints`/`core.printers` rather than trusting
  them.

Read state; use occurrences only as a hint to re-read. `status_update` is a
frame stream and is not in the contract.

## Capabilities

`core.printers.capabilities(id)` returns every registry name with `True`
(supported), `False` (not supported) or `None` (not applicable, e.g. a file
capability). An unknown or removed printer gets every name as `None`, not an
empty object. Branch on these, never on a printer type.

## Uninstall

The host stops the plugin, delivers `lifecycle:uninstall` and unloads it. Its
directory stays unless the caller asks for removal, so nothing is lost by an
uninstall nobody meant.

## Forbidden

Importing Spooler modules, raw printer sockets, monkeypatching, writing outside
your namespace, routes outside `/plugins/<id>/`, unbounded tasks, markup in
slots. The loader's import check is a guard rail, not enforcement: it refuses
static `import`/`from ... import` of the modules in `FORBIDDEN_IMPORTS`
(`state`, `auth`, `users`, `config`, `control`, `features`, `backup`, the HTTP
and driver modules, and more), but `importlib.import_module`, `__import__` or
`sys.modules` can get past it, and so can `core._host`. Treat the plugin
directory as trusted code; the check stops accidents, not an attacker.

## Settings

A plugin declares its settings form in `plugin.toml` under `[settings]`.
Fields are validated by the core; the browser form (`GET
/api/plugins/<id>/settings`) receives their declaration order, groups and
`visible_if` conditions as rendering hints, never a secret value.

```toml
[settings]
schema = 1

[[settings.groups]]
key = "connection"
label = "Connection"

[[settings.fields]]
key = "url"
type = "url"                 # string | url | int | float | bool | choice | password
label = "Server URL"
placeholder = "https://..."
required = true
group = "connection"

[[settings.fields]]
key = "mode"
type = "choice"
label = "Mode"
choices = ["simple", "advanced"]
default = "simple"

[[settings.fields]]
key = "timeout"
type = "int"
label = "Timeout (s)"
default = 10
min = 1
max = 300
visible_if = [{ field = "mode", equals = "advanced" }]

[[settings.fields]]
key = "token"
type = "password"
label = "API token"
required = true
group = "connection"

[settings.actions.test]
label = "Test connection"
fields = ["url", "token"]
```

- Field and group keys match `[a-z][a-z0-9_]{0,39}`. A `choice` field has
  1–32 unique choices; `min`/`max` apply to `int`/`float`; a `url` default or
  value must be `http://` or `https://` (an optional field may be empty).
- A `password` field cannot declare a default. `visible_if` conditions
  (`{field, equals}` or `{field, in = [...]}`) may only read declared public
  fields, and all conditions must hold.
- Limits: 48 fields, 12 groups, 32 password fields, labels 60 characters,
  help/description 300, action labels 40. Unknown keys and duplicate keys are
  refused with the field named.
- `core.settings.get(key)` returns a public value (stored value, else its
  default; `None` for a password field). `all()` returns every public field.
  `core.settings.set(key, value)` validates and writes a public field without
  sending `lifecycle:settings_changed` back to the plugin that called it.
- `core.settings.secret(key)` returns a decrypted secret or `None` when it is
  unset or cannot be decrypted; `core.settings.set_secret(key, value)` encrypts
  and writes it, and `None`/`""` deletes it. Only `password` fields are
  allowed.
- The browser writes through `PATCH /api/plugins/<id>/settings` (permission
  `settings.manage`) with `{"values": {...}, "clear": [...]}`. A blank password
  value means "leave unchanged"; a key in `clear` removes a stored public
  value (back to its default) or deletes a secret. A successful change
  dispatches `lifecycle:settings_changed` with `{"plugin_id", "keys"}` — key
  names only (a secret's name included, so the plugin knows to re-read it),
  never a value.
- Action buttons (`[settings.actions.<key>]`) call `core.on("action:<key>",
  handler)` with `{"values": {...}, "secrets": {...}}` for the fields named in
  the action. A password left blank passes the saved value; a typed value is
  passed as the new, unsaved value (and registered with the diagnostics
  scrubber). An optional public field with no value passes `None`. The handler
  may return `{"ok": bool, "message": str}`; the page shows it. The HTTP route
  is `POST /api/plugins/<id>/actions/<key>` (same permission); returning `None`
  becomes `{"ok": true, "message": ""}`. Actions have a 15 s deadline and a
  timeout or exception comes back as `{"ok": false, "message": "..."}`; it
  does not count toward the plugin's failure breaker or disable it.
- `GET /api/plugins/<id>/settings` exposes the form metadata. A disabled plugin's
  view still carries its state and `error`, so the page can say why it is not
  running. Settings are stored in `DATA_DIR/plugin-data/<id>/settings.json`;
  values for fields the current manifest no longer declares are preserved so
  a downgrade does not delete them.

`core.settings.*` and `core.storage.*` are synchronous and each write fsyncs
its file; call them from a sync handler, or wrap them in `asyncio.to_thread`
for frequent writes from an async handler.

### Secrets

`DATA_DIR/plugin-data/<id>/secrets.json` (mode `0600`) holds one encrypted
envelope per secret:

```json
{"token": {"v": 1, "nonce": "<base64 12 bytes>", "ct": "<base64 ciphertext+tag>"}}
```

A random 32-byte instance key lives at `DATA_DIR/instance.key` (mode `0600`)
and is created atomically (`O_CREAT | O_EXCL`) on the first secret write. Each
plugin's key is `HKDF-SHA256(instance_key, salt=SHA256(plugin_id),
info="spooler/plugin-secrets/v1")`; values use AES-256-GCM with a fresh
12-byte nonce and AAD `"<plugin_id>:<key>:v1"`. A value copied to another
plugin or key fails to decrypt. Secret values are at least 6 characters and at
most 4096 bytes; shorter values are refused because literal redaction would
otherwise replace ordinary words in a report.

Secrets are never returned to the browser (a saved one shows `{"set": true}`
with a Clear button). Decrypted values, values typed into a test action and
values set through the API are registered with the diagnostics scrubber, which
redacts them from records, the log tee and the report. A failed decrypt is an
actionable error ("the instance key changed or the value is damaged; set it
again"), never a crash, and the ciphertext is never logged. Deleting
`instance.key` gives every secret that state; there is no automatic re-encryption.

**Threat model:** this protects against casual reading of files, secrets leaking
into logs/reports/bug reports, and secrets reaching the browser. It does not
protect against root, the `DATA_DIR` owner, or a stolen backup that includes
the key. Per-plugin keys keep plugins from reading each other's secrets *by
accident*, not on purpose: a plugin is trusted code in the same process and
can read `instance.key`. Do not treat this as isolation between plugins. The
core does not police how a plugin uses a secret in its own code; the
diagnostics scrubber is the boundary for secrets that would otherwise leave in
a report, record or log.

### Storage

`core.storage` is a per-plugin namespace in `DATA_DIR/plugin-data/<id>/`:

- `get(key, default=None)`, `set(key, value)`, `delete(key)`, `keys(prefix="")`
  use `storage.json`. Keys match `[a-z0-9][a-z0-9_.-]{0,63}` and values must be
  JSON-serialisable. Reads return deep copies. `storage.json` is capped at 1 MiB
  per plugin and one value at 64 KiB; exceeding either is an actionable error,
  never a silent trim.
- `path(name)` returns a path in `plugin-data/<id>/files/` for binary or larger
  data, refusing traversal and any symlink that leaves the namespace. The
  folder itself is not size-capped by the core; a backup leaves it out when it
  exceeds 50 MiB, is not stopped by that plugin, and records the skip in its
  manifest and log.
- Writes are atomic and serialised per plugin. `plugins/` (code) is not backed
  up; `plugin-data/` and `instance.key` are.

### Upgrades, downgrades and uninstall

Replacing `plugins/<id>/` never touches `plugin-data/<id>/`. Any version change
delivers `lifecycle:upgrade` with `{from, version}`; the plugin decides what to
do (the host does not parse semver for policy). A lower version is also
recorded as a `plugin/downgraded` diagnostics record so it is visible without
the log. Uninstall keeps the data namespace; deleting it is an explicit
`remove_data` choice, never implied by removing the code files.

`plugin-data/` and `instance.key` travel in backups; the **Include plugin
secrets** checkbox (on by default) decides whether the key goes with them.
Without the key a restore forces every secret to be entered again.

## UI slots (contract 1, #182)

A plugin describes UI items as plain data; the core filters them per user and
printer and the frontend renders them with Spooler's own components. Six slots
are in contract 1:

| Slot | Context key | Components | Static / live |
|---|---|---|---|
| `settings.plugin` | `"main"` | `kv`, `table`, `button` | live sections (the §7 form is separate) |
| `nav.page` | `"main"` | `kv`, `table`, `button`, `progress`, `text` | manifest entry + live content |
| `printer.card.actions` | printer id | `button` | manifest only |
| `printer.card.status` | printer id | one `badge` or `text` | live |
| `print.page.facts` | print id | one `kv` | live |
| `print.page.section` | print id | `kv`, `table`, `button`, `progress`, `text` | live |

Static entries live in `plugin.toml`:

```toml
[[ui]]
slot = "nav.page"
label = "Energy"
icon = "zap"                  # optional
permission = "view"

[[ui]]
slot = "printer.card.actions"
action = "power_off"          # core.on("action:power_off", ...)
label = "Power off"
icon = "power"                # optional
confirm = "Power off the printer?"   # optional
when = "idle"                 # any (default) | idle | printing
permission = "printer.control"
```

A plugin has at most one `nav.page`; card actions may repeat, with unique
action keys that do not clash with `[settings.actions.*]`. A `when` predicate
is evaluated by the core against canonical printer state (`idle` means
connected with no active print; `printing` includes preparing/paused/pausing;
offline matches neither).

Live items are set from the plugin while it runs and kept in memory only:

```python
core.ui.set("printer.card.status", printer_id, {
    "permission": "view",
    "components": [{"component": "text", "data": {"text": "Drying, 2 h left",
                                                    "tone": "info", "icon": "thermometer"}}],
})
core.ui.clear("printer.card.status", printer_id)
```

- `settings.plugin` and `nav.page` use the fixed key `"main"`; `nav.page`
  needs its manifest entry, and its live permission must match it. The other
  live slots use the printer id or print id. Keys are 1–128 characters without
  control characters; a live item has at most 12 components, a manifest has at
  most 16 card actions, and a live item's button/action key is unique per
  plugin and context.
- A live button's `action` may not reuse a `[settings.actions.*]` or static
  card action key; refused at `core.ui.set`.
- Components: `text` (`text` <= 200, optional `tone`, `icon`, `href` http(s)
  or an internal `/...` path); `badge` (`text` <= 48, optional `tone`,
  `icon`); `kv` (`rows` <= 20 of `{label <= 24, value <= 120}`); `table`
  (`columns` 1–8 <= 24, `rows` <= 50 matching the columns, cells <= 120);
  `progress` (`percent` 0–100, optional `label`/`text` <= 40); `button`
  (`label` <= 24, `action`, optional `icon`, `confirm` <= 120).
- Tones are `neutral`, `info`, `success`, `warning`, `danger`; icons are a
  fixed subset (`plugins/ui.py` `ICONS`); permissions are `users.PERMISSION_KEYS`.
- Items are cleared on stop, suspend, disable and uninstall (and after a
  failed start); publish them again from `lifecycle:start` / `resume`.
- `GET /api/ui` returns `{"contract": 1, "slots": [...]}` filtered by the
  caller's permissions and visible printers; a print slot is hidden when its
  print's printer is hidden or the print is unknown. Changes are sent to
  connected browsers as `{"type": "ui_update", "contract": 1, "slots": [...]}`
  (a full filtered snapshot), never on ordinary status frames.
- `GET /api/plugins` (permission `settings.manage`) returns
  `{"plugins": [settings_view, ...], "refused": [{directory, state, error}, ...]}`
  for the Settings → Plugins page (refused manifests have no settings view).
- `ui_update` is sent only when the visible items change: an item set/clear,
  a plugin starting/stopping/suspending/resuming, a printer change that
  changes visibility or a `when` predicate, or a printer being added/removed.

**Actions.** `POST /api/plugins/<id>/actions/<key>` keeps handling
`[settings.actions.*]` test actions (`settings.manage`, body
`{"values": ...}`). A UI button uses the same route with its context:
`{"printer_id": "..."}` for a card action, `{"print_id": "..."}` for a
print-page button, or `{}` for a nav/settings button. The core resolves the
declared card action or the current live button, checks its item permission
and context visibility, checks `when` for card actions, runs `action:<key>`
under the action timeout with `{"printer_id": ...}` / `{"print_id": ...}` / `{}`
as the payload, and returns `{ok, message}` for a toast. A card action whose
`when` no longer matches returns `{"ok": false, "message": "..."}` without
running; settings actions are unchanged.

## Print-start checks (contract 1, #182)

A plugin can refuse to let a print start. Declare the check in `plugin.toml`
and register a handler for `check:print_start`:

```toml
[[check]]
name = "print_start"
permission = "print.start"
```

```python
def check(payload):
    # {"printer_id": "...", "source": "queue" | "upload" | "direct" | "scheduled",
    #  "job_id"?: "...", "print_id"?: "..."}
    if plate_is_dirty(payload["printer_id"]):
        return {"ok": False, "reason": "The plate is not clear."}
    return {"ok": True, "reason": ""}

def setup(core):
    core.on("check:print_start", check)
```

- One declaration per check; the only known check name is `print_start`.
  `permission` is one of `users.PERMISSION_KEYS` and is the permission the
  caller must have for the check to be consulted; a check sees no more than the
  starter sees. Registering a check handler without declaring it in
  `plugin.toml` refuses the plugin.
- The core runs every applicable check **in parallel** with the normal 5 s
  handler deadline before a start: queue confirmations (`source = "queue"`,
  with `job_id`), upload-and-start from the printer card or a slicer
  (`source = "upload"`), and direct file starts (`source = "direct"`);
  planned starts will pass `source = "scheduled"` when that path lands (#313).
  `job_id` and `print_id` are present only when known.
- Result `{ok: bool, reason: str}`: only an explicit `ok: false` with a
  non-empty reason blocks the start, and the reason is shown to the user.
  **Fail open:** a timeout, exception, malformed result, or a
  disabled/suspended plugin contributes nothing and the start continues.
  Timed-out, failed or malformed checks are recorded as `plugin/check_failed`
  diagnostics records and count toward the plugin failure breaker like other
  handlers; a declared check whose plugin is disabled or suspended is recorded
  as `plugin/check_skipped`.
- `GET /api/ui` and the UI slots are unrelated: blocking a start is enforced
  server-side on every path, so a dialog or action only displays the answer.

## Notifications (#144 §8)

A plugin can ask the core to notify people through the channels already set
up in Settings → Notifications. Declare its templates and own rate limits:

```toml
[notify]
burst = 3          # optional, default 3
per_hour = 10      # optional, default 10; must be <= the admin ceiling

[[notify.templates]]
id = "spool_low"                 # [a-z][a-z0-9_]{0,39}, unique in the plugin
label = "Spool almost empty"     # required, <= 60 characters
description = "The spool is low."  # optional, <= 300
title = "{printer}: spool low"   # <= 120 characters raw and rendered
body = "Only {remaining} g left on {spool}."   # <= 500 characters
priority = "default"             # optional: low | default | high | urgent
```

```python
key = core.notify.send({
    "template": "spool_low",
    "printer_id": "p1",          # optional; must be a known printer
    "variables": {"remaining": 5, "spool": "PLA"},
    # "priority": "high",        # optional override
    # "image": "camera",         # or PNG/JPEG bytes, up to 2 MiB
})
# "accepted" | "muted" | "rate_limited"
```

- `send()` is synchronous for sync and async handlers and never waits for a
  channel. It validates the intent, checks consent, preferences, duplicates
  and the rate bucket, then enqueues the accepted notification for delivery.
- `NotifyError` (a `ValueError`) names the offending key: unknown intent keys,
  unknown template/printer, missing or extra variables, bad variable types,
  bad priority or image, or a rendered title/body over its limit. Variables
  are flat (`str` <= 200 characters, `int`, finite `float` or `bool`; at most
  20 keys). Placeholders are only `{name}` with lowercase letters, digits and
  `_`; `{printer}` and `{plugin}` are supplied by the core, and every other
  placeholder must be supplied in `variables`. Notification text is plain
  text and links must be `https://`.
- The core appends `via <plugin name>` to the body, sets the event to
  `plugin.<plugin_id>.<template_id>`, adds `plugin_id`/`template` to the
  notification (and `plugin_id` plus `details` to the webhook/MQTT payload),
  and renders camera or byte pictures like any other notification.
- **Consent is off by default.** An admin with `settings.manage` enables the
  plugin under Settings → Notifications → Plugins (`PATCH
  /api/plugins/<id>/notify` with `{"enabled": true}`). On the first enabling,
  each template gets a shared notification setting
  `plugin.<plugin_id>.<template_id>` with `enabled = true`; new templates from
  a later upgrade start off until an admin turns them on. Users can pick the
  same keys in their own notification choices, and shared channels and
  preferences apply as for any event.
- Limits: `1 <= burst <= per_hour`; an admin ceiling (default 60 per hour,
  `notify.plugin_per_hour`) refuses a manifest above it at load. If the
  ceiling is lowered after the plugin loaded, sends return `muted`, Settings →
  Notifications → Plugins marks it as above the limit, and a
  `plugin/notify_ceiling` diagnostics record names the reason. The per-plugin
  bucket refills `per_hour` tokens per hour across all its templates;
  identical intents within 5 minutes collapse to `muted` without consuming a
  token. Rate-limited intents are logged by plugin and template id only,
  never with variable values.
- `muted` covers notifications switched off, consent off, a template switched
  off for everyone, no matching recipient/channel, and duplicates. A call from
  a suspended/stopped plugin raises `PluginSuspended` and queues nothing. A
  manifest without `[notify]` makes `core.notify.send` raise `NotifyError`.
- Channel failures are logged and never disable the plugin; delivery is best
  effort and has no retries. Consent lives in
  `DATA_DIR/notification_plugins.json` (core-owned, outside the plugin's data
  namespace); rate and duplicate state are memory-only and reset on disable or
  uninstall.

`FakeHost` records intents in `host.notify.sent` (also `host.notify.intents`)
and returns a configured result:

```python
host = FakeHost(notify_result="accepted")
# or host.notify.result = ["muted", "accepted"], or a callable(intent) -> str
```

## Installing from a zip (#324)

Settings → Plugins can install a plugin by uploading its `.zip`; the folder
lands under `DATA_DIR/plugins/<id>/` and is loaded hot, without a restart.
Installing code is a separate permission, **`plugins.install`**, held by the
admin role only by default and not implied by `settings.manage`. Every
install, upgrade and removal is written to diagnostics as `plugin/installed`,
`plugin/upgraded` or `plugin/removed` with the plugin id, version and user.
Set `SPOOLER_PLUGIN_UPLOAD=0` to turn zip uploads off for an install that
manages plugins by files only (the settings, list and remove actions stay on
the permission). Plugin install and removal are refused while login is off,
because without login any page on the LAN could delete a plugin or its data.
`GET /api/plugins` reports `upload_enabled` so the page can explain the switch.

The upload is staged and checked first; nothing is written to
`plugins/<id>/` until you confirm:

- `plugin.toml` must be at the zip's root or inside one top-level folder that
  wraps everything else (macOS `__MACOSX/` and `.DS_Store` entries are ignored).
  The id comes from the manifest, never the file name.
- Absolute paths, `..`, backslashes, symlinks, device/FIFO entries, encrypted
  zips, duplicate names and files outside these types are refused: `.py`,
  `.toml`, `.json`, `.md`, `.txt`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`,
  `.svg`, `.ico`.
- Limits: 20 MB zip, 50 MB unpacked, 2000 entries. A staged upload expires
  after 10 minutes; `plugins/.staging/` is skipped by discovery and excluded
  from backups.
- The manifest goes through the startup loader's checks (`api_version`,
  `requires`, capabilities, `[settings]`, `[[ui]]`, `[[check]]`, forbidden
  imports) and every `plugin:<id>` dependency must already be installed. An
  upgrade keeps `plugin-data/<id>/` (settings, secrets, storage and files).

The web flow is:

1. `POST /api/plugins/install` with the `.zip` as multipart form data returns
   `{token, manifest, asks, upgrade_from, downgrade, reinstall, expires_in_s}`.
   `asks` lists the required capabilities and the activation report (printers
   missing them), the static UI entries, all permissions the plugin's UI and
   checks demand, and the plugin requirements.
2. `POST /api/plugins/install/<token>` confirms: the previous copy (if any) is
   stopped; the new folder replaces it (old folder kept aside until it loads),
   starts and receives `lifecycle:upgrade` from the old version; failure puts
   the old folder back and starts it again. The response is
   `{ok, state, id, version}`. The token is one-use. A folder the loader refused
   can be replaced by a valid upload with the same id; the old folder is kept
   aside for rollback until the new copy starts.
3. `DELETE /api/plugins/install/<token>` discards a staged upload.
4. `DELETE /api/plugins/<id>` removes a plugin's code (`host.uninstall`); its
   `plugin-data/<id>/` is kept unless `?data=1` is given. A plugin another
   installed plugin requires is refused until the dependent is removed.
   The same route removes a refused folder from the "Not loaded" list.

A plugin added while Spooler runs is loaded with the same loader and
lifecycle signals as at startup; other plugins and their state are left
alone. On upgrade the old copy's in-flight handlers and `core.tasks` are
cancelled and awaited before the new copy starts, so no old handler receives
events after the upgrade. **Rollback restores code, not data:** a migration an
upgrade writes into `plugin-data/<id>/` must remain readable by the previous
version, or the plugin must back its data up before migrating.

## Try it

`examples/plugins/print-log/` is a working plugin. Copy it into
`DATA_DIR/plugins/print-log/` and restart; its lines appear in the log.

For authors, `plugins/testing.py` provides `FakeHost`: the same `core` surface
in memory, with made-up printers and prints, no Spooler needed. Run it from
your own test harness, not from inside the plugin directory — every `.py` there
is scanned and may not import Spooler modules. The fake does not enforce the
real host's deadlines or breaker; only the contract tests do.

```python
from plugins.testing import FakeHost

host = FakeHost(printers=[{"id": "p1", "name": "Bench",
                           "capabilities": ["printer.layer"]}],
                checks={"print_start": "print.start"})
module = host.load("path/to/plugin.py")
await host.emit("event:print_started", {"printer_id": "p1", "data": {"print_id": "h1"}})
await host.check_print_start(printer_id="p1", source="queue", job_id="j1",
                             permissions={"print.start"})
```

The contract itself is pinned by `tests/test_plugins.py`,
`tests/test_plugin_manifest.py` and `tests/test_plugin_checks.py`; they drive
only this API.
