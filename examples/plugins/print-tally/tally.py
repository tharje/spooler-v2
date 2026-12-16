"""An example plugin with UI: count the prints that end, per printer, since Spooler started.

It shows the UI contract (#182):
- `[[ui]] slot = "nav.page"` in plugin.toml gives the plugin a page in the menu; the
  plugin fills it with `core.ui.set("nav.page", "main", ...)` and changes it as prints end;
- `settings.plugin` puts a live line under the plugin on Settings → Plugins;
- the page's button calls `core.on("action:reset", ...)`;
- the `count_cancelled` setting is read when a print ends, so a change applies at once.

Spooler draws every component with its own parts; a plugin sends data, never HTML.
To try it, copy this directory into `DATA_DIR/plugins/print-tally/` and restart Spooler.
"""

import time
from typing import Any

_core: Any = None
_since = 0.0
_ended: dict[str, dict[str, int]] = {}      # printer id -> {"complete": n, "cancelled": n, "error": n}
_ends = {"event:print_complete": "complete", "event:print_cancelled": "cancelled",
         "event:print_error": "error"}


def setup(core):
    global _core
    _core = core
    core.on("lifecycle:start", lambda payload: reset())
    core.on("action:reset", on_reset)
    for signal, end in _ends.items():
        core.on(signal, lambda payload, end=end: on_end(payload, end))


def reset():
    global _since
    _since = time.time()
    _ended.clear()
    show()


def on_reset(payload):
    reset()
    return {"ok": True, "message": "Counts reset"}


def on_end(payload, end):
    if end == "cancelled" and not _core.settings.get("count_cancelled"):
        return
    counts = _ended.setdefault(payload.get("printer_id") or "", {})
    counts[end] = counts.get(end, 0) + 1
    show()


def show():
    names = {p["id"]: p.get("name") or p["id"] for p in _core.printers.list()}
    rows = [[names.get(pid, pid), str(c.get("complete", 0)), str(c.get("cancelled", 0)),
             str(c.get("error", 0))] for pid, c in sorted(_ended.items())]
    total = sum(sum(c.values()) for c in _ended.values())
    since = time.strftime("%Y-%m-%d %H:%M", time.localtime(_since))
    page = [{"component": "text", "data": {"text": f"{total} prints ended since {since}.", "icon": "activity"}}]
    if rows:
        page.append({"component": "table", "data": {"columns": ["Printer", "Done", "Cancelled", "Failed"],
                                                    "rows": rows}})
    page.append({"component": "button", "data": {"label": "Reset counts", "action": "reset",
                                                 "icon": "refresh-cw", "confirm": "Start counting from zero?"}})
    _core.ui.set("nav.page", "main", {"permission": "view", "components": page})
    _core.ui.set("settings.plugin", "main", {"permission": "settings.manage", "components": [
        {"component": "kv", "data": {"rows": [{"label": "Counting since", "value": since},
                                              {"label": "Prints counted", "value": str(total)}]}},
    ]})
