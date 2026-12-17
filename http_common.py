"""State shared between http_handler.py and its route mixins (http_*.py)."""

import asyncio
import os
from http.server import SimpleHTTPRequestHandler
from pathlib import Path

import state

# The new frontend's build (see web/README.md), served at /. Absent in a
# checkout that hasn't built it (scripts/install-web.sh); / is then the current
# frontend, as before.
WEB_BUILD_DIR = Path(os.getenv("SPOOLER_WEB_DIR", str(Path(__file__).parent / "web" / "build")))
# The installed app's files (manifest, service worker, icons), part of the new
# frontend; served from here when it isn't built, for the current one at /.
WEB_STATIC_DIR = Path(__file__).parent / "web" / "static"

# The asyncio loop; set by http_handler.set_ws_adopter().
_ws_loop: asyncio.AbstractEventLoop | None = None


def ws_loop() -> asyncio.AbstractEventLoop | None:
    return _ws_loop


def set_ws_loop(loop) -> None:
    global _ws_loop
    _ws_loop = loop


def broadcast_history_update(entry_id: str, printer_id: str | None, fields: dict) -> None:
    """Tell browsers that one finished print changed (reference, labels, verdict).

    Called from an HTTP request thread; a no-op before the WebSocket loop is set
    (startup, tests without one)."""
    loop = ws_loop()
    if loop is None:
        return
    asyncio.run_coroutine_threadsafe(
        state.broadcast_to_browsers({
            "type": "history_update", "id": entry_id,
            "printer_id": printer_id, "fields": fields,
        }), loop)


class HandlerBase(SimpleHTTPRequestHandler):
    """The handler surface the route mixins may rely on.

    The route modules are plain classes (`AdminMixin`, `ExternalRoutesMixin`,
    …) that `SPHandler` composes in http_handler.py. Without a common base,
    mypy cannot see `self._json` or the request attributes (`path`, `headers`,
    `wfile`) inside them. Everything declared here is implemented by
    `SPHandler`; these bodies are never called, because the composed class's
    own methods come first in the MRO. Inheriting at runtime (rather than
    behind TYPE_CHECKING) keeps the mixins importable on their own.
    """

    # Set by ExternalRoutesMixin._handle_external_api; read by SPHandler._json.
    _cors: bool = False

    def _json(self, data, code: int = 200) -> None:
        raise NotImplementedError

    def _read_body(self) -> bytes | None:
        raise NotImplementedError

    def _require(self, perm: str) -> bool:
        raise NotImplementedError

    def _can_see_printer(self, printer_id: str) -> bool:
        raise NotImplementedError

    def _visible_printer_ids(self) -> set:
        raise NotImplementedError

    def _visible_history(self, history: list) -> list:
        raise NotImplementedError

    def _visible_history_printer_ids(self) -> set[str] | None:
        raise NotImplementedError

    def _token_printer_scope(self):
        raise NotImplementedError

    def _external_requests(self, method: str, owner: dict, rest: str, read_body) -> None:   # RequestsMixin
        raise NotImplementedError
