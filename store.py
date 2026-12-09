"""The SQLite store: Spooler's durable data behind the persistence API.

One connection, WAL, and the schema version in ``PRAGMA user_version``. The
first table is ``prints``: one row per finished print, the list that used to be
``history.json``. That file is read once, on first open, and never written
again; see ``persistence`` for the functions callers use.

The connection is shared (``check_same_thread=False``) and every public call
takes one module lock, so printer tasks ending in worker threads and the
asyncio loop can't interleave a read with a half-finished write.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from pathlib import Path

SCHEMA_VERSION = 1

_IMPORTED_KEY = "history_imported"

_log = logging.getLogger(__name__)

_db_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_conn_path: str | None = None


def close() -> None:
    """Close the open connection (tests and shutdown); the next call reopens."""
    global _conn, _conn_path
    with _db_lock:
        if _conn is not None:
            _conn.close()
        _conn = None
        _conn_path = None


def _open(db_path: Path) -> sqlite3.Connection:
    """The connection for this path, created and stamped with the schema first."""
    global _conn, _conn_path
    path = str(db_path)
    if _conn is not None and _conn_path == path:
        return _conn
    if _conn is not None:
        _conn.close()
    _conn = None
    _conn_path = None

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            # WAL is unsafe on a network share. Don't refuse to start, but say
            # it once: the data directory is meant to be local disk.
            _log.warning("[Store] Journal mode is %s, not WAL: keep DATA_DIR on a local "
                         "filesystem, not a network share", mode)
        # FULL, not NORMAL: a finished print that was committed survives a power
        # cut, which is what the atomic JSON write gave us before.
        conn.execute("PRAGMA synchronous=FULL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            _create_schema(conn)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.commit()
        elif version != SCHEMA_VERSION:
            raise RuntimeError(
                f"the data store at {db_path} has schema version {version}; "
                f"this Spooler needs {SCHEMA_VERSION}")
    except Exception:
        conn.close()
        raise

    _conn, _conn_path = conn, path
    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS prints (
            seq  INTEGER PRIMARY KEY AUTOINCREMENT,
            id   TEXT NOT NULL UNIQUE,
            data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )


def _with_id(entry: dict) -> dict:
    if entry.get("id"):
        return entry
    return {**entry, "id": uuid.uuid4().hex}


def _read_legacy(history_file: Path) -> list | None:
    """history.json's entries, or None when it can't be read (retry next start)."""
    try:
        raw = history_file.read_text()
    except FileNotFoundError:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", history_file.name, e)
        return None
    if not isinstance(entries, list):
        _log.warning("[Store] %s is not a list of entries; leaving it alone", history_file.name)
        return None
    return entries


def _ensure_imported(conn: sqlite3.Connection, history_file: Path, max_entries: int) -> int:
    """Import history.json if this store has not done it yet. Returns the count.

    The flag is written even when the file is missing, so a file that appears
    later (a restore while stopped, say) is not imported behind the store's
    back. A corrupt file is not flagged, so a fixed one is picked up on the
    next start.
    """
    if conn.execute("SELECT 1 FROM meta WHERE key = ?", (_IMPORTED_KEY,)).fetchone():
        return 0
    entries = _read_legacy(history_file)
    if entries is None:
        return 0
    if len(entries) > max_entries:
        _log.info("[Store] Importing the last %d of %d history entries",
                  max_entries, len(entries))
        entries = entries[-max_entries:]
    imported = 0
    with conn:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry = _with_id(entry)
            cur = conn.execute(
                "INSERT OR IGNORE INTO prints(id, data) VALUES (?, ?)",
                (entry["id"], json.dumps(entry)),
            )
            imported += cur.rowcount
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_IMPORTED_KEY, "1"))
    if imported:
        _log.info("[Store] Imported %d history entr%s from %s",
                  imported, "y" if imported == 1 else "ies", history_file.name)
    return imported


def import_history(db_path: Path, history_file: Path, max_entries: int) -> int:
    """Run the one-time import explicitly (startup, tests). Safe to call twice."""
    with _db_lock:
        return _ensure_imported(_open(db_path), history_file, max_entries)


def load_history(db_path: Path, history_file: Path, max_entries: int) -> list:
    with _db_lock:
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        rows = conn.execute("SELECT data FROM prints ORDER BY seq").fetchall()
    history = []
    for (data,) in rows:
        try:
            history.append(json.loads(data))
        except json.JSONDecodeError:
            _log.warning("[Store] Skipping an unreadable print row")
    return history


def append_history(db_path: Path, history_file: Path, max_entries: int,
                   entry: dict) -> list:
    """Append one print; return the entries that fell off the retention cap."""
    entry = _with_id(entry)
    with _db_lock:
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        dropped = []
        with conn:
            conn.execute("INSERT OR REPLACE INTO prints(id, data) VALUES (?, ?)",
                         (entry["id"], json.dumps(entry)))
            count = conn.execute("SELECT COUNT(*) FROM prints").fetchone()[0]
            overflow = max(0, count - max_entries)
            if overflow:
                rows = conn.execute(
                    "SELECT data FROM prints ORDER BY seq LIMIT ?", (overflow,)).fetchall()
                conn.execute(
                    "DELETE FROM prints WHERE seq IN "
                    "(SELECT seq FROM prints ORDER BY seq LIMIT ?)", (overflow,))
                dropped = [json.loads(data) for (data,) in rows]
    return dropped


def update_history_entry(db_path: Path, history_file: Path, max_entries: int,
                         entry_id: str, fields: dict) -> bool:
    """Merge `fields` into one entry. False if it is no longer in the store."""
    with _db_lock:
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        row = conn.execute("SELECT data FROM prints WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return False
        entry = json.loads(row[0])
        entry.update(fields)
        with conn:
            conn.execute("UPDATE prints SET data = ? WHERE id = ?",
                         (json.dumps(entry), entry_id))
        return True


def backfill_ids(db_path: Path, history_file: Path, max_entries: int) -> int:
    """Give an id to any row that predates them. The import already does this for
    history.json, so this only catches a hand-edited store; it is a no-op."""
    changed = 0
    with _db_lock:
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        for seq, data in conn.execute("SELECT seq, data FROM prints").fetchall():
            entry = json.loads(data)
            if entry.get("id"):
                continue
            entry["id"] = uuid.uuid4().hex
            with conn:
                conn.execute("UPDATE prints SET id = ?, data = ? WHERE seq = ?",
                             (entry["id"], json.dumps(entry), seq))
            changed += 1
    return changed
