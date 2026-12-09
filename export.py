"""Export the print history in the 2.x ``history.json`` shape.

The store is the source of truth in 3.x. This is the documented way back: an
export produces exactly the file the 2.x version reads, so a downgrade keeps
the finished prints (anything recorded after the export stays in the store).

Used by ``GET /api/history/export`` and by ``server.py --export-history``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import persistence


def history_json(history: list | None = None) -> str:
    """The whole history as history.json had it: a JSON list, oldest first."""
    return json.dumps(persistence.load_history() if history is None else history, indent=2)


def export_history(argv: list[str]) -> int:
    """`--export-history [file]`: write the history file, or print it to stdout."""
    rest = argv[argv.index("--export-history") + 1:]
    target = rest[0] if rest and not rest[0].startswith("-") else None
    history = persistence.load_history()
    text = history_json(history)
    if target is None:
        print(text)
        return 0
    path = Path(target)
    if not path.parent.exists():
        print(f"Error: {path.parent} does not exist.", file=sys.stderr)
        return 1
    path.write_text(text)
    print(f"Exported {len(history)} print{'s' if len(history) != 1 else ''} to {path}")
    return 0
