"""State shared between http_handler.py and its route mixins (http_*.py)."""

import asyncio
from http.server import SimpleHTTPRequestHandler

# The asyncio loop; set by http_handler.set_ws_adopter().
_ws_loop: asyncio.AbstractEventLoop | None = None


def ws_loop() -> asyncio.AbstractEventLoop | None:
    return _ws_loop


def set_ws_loop(loop) -> None:
    global _ws_loop
    _ws_loop = loop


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

    def _can_see_printer(self, printer_id: str) -> bool:
        raise NotImplementedError

    def _visible_printer_ids(self) -> set:
        raise NotImplementedError

    def _visible_history(self, history: list) -> list:
        raise NotImplementedError

    def _external_requests(self, method: str, scope: str, rest: str, read_body) -> None:   # RequestsMixin
        raise NotImplementedError
