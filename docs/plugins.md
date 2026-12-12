# Writing a plugin

> Round one of the plugin contract (issue #144). UI slots, settings, secrets,
> notifications and plugin storage are reviewed separately and are not part of
> `api_version` 1 yet; a manifest declaring `[settings]`, `[[ui]]` or `[notify]`
> is refused with that reason rather than loaded half-way.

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
  refused at registration. A sync handler gets a worker thread, an async one is
  awaited; both have the same deadline (5 s, 10 s for setup/install/upgrade/
  start). Five consecutive failures disable the plugin.
- `core.prints` — `current(printer_id)`, `get(print_id)`, `recent(limit)`,
  `query(**filters)`, `on_change(handler)`. Records are read-only snapshots.
- `core.printers` — `list()`, `get(id)`, `capabilities(id)`, `on_change(handler)`
  (coalesced to at most one call per printer per second). Canonical state only:
  no raw protocol payloads, no serials.
- `core.tasks.spawn(coro)` — cancelled at stop or suspend.
- Lifecycle: `install`, `upgrade`, `start`, `stop`, `suspend`, `resume`,
  `settings_changed`, `printers_changed`, `capabilities_changed`, `uninstall`.
  Installation and upgrade are tracked by the host, not by the plugin. A
  suspended plugin carries the reason in the `suspend` payload.
- Every signal has a payload version in the registry; lifecycle payloads carry
  `plugin_id`, event payloads are the bus envelope (ids and minimal context).

Read state; use occurrences only as a hint to re-read. `status_update` is a
frame stream and is not in the contract.

## Capabilities

`core.printers.capabilities(id)` returns every registry name with `True`
(supported), `False` (not supported) or `None` (not applicable, e.g. a file
capability). Branch on these, never on a printer type.

## Uninstall

The host stops the plugin, delivers `lifecycle:uninstall` and unloads it. Its
directory stays unless the caller asks for removal, so nothing is lost by an
uninstall nobody meant.

## Forbidden

Importing Spooler modules, raw printer sockets, monkeypatching, writing outside
your namespace, routes outside `/plugins/<id>/`, unbounded tasks, markup in
slots. The loader's import check refuses the first of those.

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
await host.emit("event:print_started", {"data": {"print_id": "h1"}})
```

The contract itself is pinned by `tests/test_plugins.py` and
`tests/test_plugin_manifest.py`; they drive only this API.
