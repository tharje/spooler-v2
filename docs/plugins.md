# Writing a plugin

> Round one of the plugin contract (issue #144). UI slots, settings, secrets,
> notifications and plugin storage are reviewed separately and are not part of
> `api_version` 1 yet (`core.storage` arrives with them); HTTP routes belong to
> the transport work (#184), so `core.http` is not here either. A manifest
> declaring `[settings]`, `[[ui]]` or `[notify]` is refused with that reason
> rather than loaded half-way.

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
  `lifecycle:<name>`, `event:<name>` and `action:<name>`; an unknown name is
  refused at registration. A sync handler runs in the plugin executor, an async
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
                           "capabilities": ["printer.layer"]}])
module = host.load("path/to/plugin.py")
await host.emit("event:print_started", {"printer_id": "p1", "data": {"print_id": "h1"}})
```

The contract itself is pinned by `tests/test_plugins.py` and
`tests/test_plugin_manifest.py`; they drive only this API.
