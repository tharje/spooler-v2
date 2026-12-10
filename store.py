"""The SQLite store: Spooler's durable data behind the persistence API.

One connection, WAL, and the schema version in ``PRAGMA user_version``. The
``prints`` table holds one row per print: a finished print (the list that used
to be ``history.json``) and, while one is running, that print's session row
with ``state = 'running'``. ``history.json`` is read once, on first open, and
never written again; see ``persistence`` for the functions callers use.

The connection is shared (``check_same_thread=False``) and every public call
takes one module lock, so printer tasks ending in worker threads and the
asyncio loop can't interleave a read with a half-finished write.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 3

_IMPORTED_KEY = "history_imported"
_ACTIVE_IMPORTED_KEY = "active_prints_imported"
_LEDGER_IMPORTED_KEY = "ledger_imported"

# One definition of the ledger row: the DDL, the insert and the upsert all come
# from this list, so a new column is added in one place.
_LEDGER_FIELDS = ("id", "history_id", "printer_id", "spool_id", "grams", "mm", "created_at",
                  "status", "attempts", "last_error", "sent_at", "next_try_at", "location", "note")
_LEDGER_COLUMNS = ", ".join(_LEDGER_FIELDS)
_LEDGER_PLACEHOLDERS = ", ".join("?" for _ in _LEDGER_FIELDS)
_LEDGER_INSERT = f"INSERT OR IGNORE INTO ledger({_LEDGER_COLUMNS}) VALUES ({_LEDGER_PLACEHOLDERS})"
_LEDGER_UPSERT = (
    f"INSERT INTO ledger({_LEDGER_COLUMNS}) VALUES ({_LEDGER_PLACEHOLDERS}) "
    "ON CONFLICT(id) DO UPDATE SET "
    + ", ".join(f"{field} = excluded.{field}" for field in _LEDGER_FIELDS if field != "id")
)
_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id          TEXT PRIMARY KEY,
    history_id  TEXT NOT NULL,
    printer_id  TEXT,
    spool_id    INTEGER,
    grams       REAL NOT NULL,
    mm          REAL NOT NULL,
    created_at  INTEGER,
    status      TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    sent_at     INTEGER,
    next_try_at INTEGER,
    location    TEXT,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS ledger_due ON ledger(status, next_try_at);
CREATE INDEX IF NOT EXISTS ledger_history ON ledger(history_id);
"""


_log = logging.getLogger(__name__)

_db_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_conn_path: str | None = None
_suspended = False
# Cleared while a restore swaps the files; a writer waits on it instead of
# failing with "the data store is being restored". Set again by resume().
_restore_done = threading.Event()
_restore_done.set()


@contextmanager
def _locked_store():
    """Hold the store lock, waiting out a restore rather than failing a write.

    A print can finish while an operator restores a backup; its history write
    must land in the store that comes out of the restore, not raise because the
    file was briefly suspended.
    """
    while True:
        if not _restore_done.wait(timeout=60):
            raise OSError("the data store is being restored")
        _db_lock.acquire()
        if not _suspended:
            try:
                yield
            finally:
                _db_lock.release()
            return
        _db_lock.release()


def close() -> None:
    """Close the open connection (tests and shutdown); the next call reopens."""
    global _conn, _conn_path, _suspended
    with _db_lock:
        _suspended = False
        _restore_done.set()
        if _conn is not None:
            _conn.close()
        _conn = None
        _conn_path = None


def suspend() -> None:
    """Stop the store while a restore replaces its files: no call may reopen
    the old database in that window (see `after_restore`)."""
    global _conn, _conn_path, _suspended
    with _db_lock:
        _suspended = True
        _restore_done.clear()
        if _conn is not None:
            _conn.close()
        _conn = None
        _conn_path = None


def resume() -> None:
    """Lift a suspension without opening (used when a restore failed)."""
    global _suspended
    with _db_lock:
        _suspended = False
        _restore_done.set()


# Filesystems where SQLite's WAL is not safe: the data directory must be local
# disk. Used for a startup warning and the diagnostics report, never to refuse.
NETWORK_FILESYSTEMS = frozenset({
    "nfs", "nfs4", "cifs", "smbfs", "smb3", "sshfs", "fuse.sshfs", "davfs",
    "9p", "afs", "ceph", "glusterfs", "fuse.glusterfs",
})
MOUNTS_FILE = Path("/proc/self/mounts")


def filesystem_type(path: Path, mounts_file: Path | None = None) -> str | None:
    """The filesystem type the path lives on, from /proc/self/mounts; None when
    that can't be read (not Linux) or no mount matches."""
    try:
        lines = (mounts_file or MOUNTS_FILE).read_text().splitlines()
    except OSError:
        return None
    target = str(Path(path).resolve())
    best, best_len = None, -1
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = parts[1].replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n")
        if ((mount == "/" or target == mount or target.startswith(mount.rstrip("/") + "/"))
                and len(mount) > best_len):
            best, best_len = parts[2], len(mount)
    return best


def network_filesystem(path: Path, mounts_file: Path | None = None) -> str | None:
    """The filesystem type when it is a network share, else None."""
    fs = filesystem_type(path, mounts_file)
    return fs if fs in NETWORK_FILESYSTEMS else None


def backup_to(db_path: Path, dest_path: Path) -> None:
    """Write a consistent copy of the store (SQLite's VACUUM INTO).

    Safe while the server runs: the lock keeps a write from slipping into the
    copy, and the result is one clean file with no WAL beside it. The target
    must not exist yet (SQLite's rule)."""
    with _locked_store():
        conn = _open(db_path)
        conn.commit()
        conn.execute("VACUUM INTO ?", (str(dest_path),))


def after_restore(db_path: Path, history_file: Path | None = None,
                  ledger_file: Path | None = None, max_entries: int = 0) -> None:
    """Open the restored store and prepare it for this machine.

    The running print in a backup belongs to the machine that made it, so it is
    dropped here. A 2.x backup has no database: it is rebuilt from the restored
    JSON files in the same step, so no later write can win the import race."""
    global _suspended
    with _db_lock:
        _suspended = False
        conn = _open(db_path)
        if history_file is not None:
            _ensure_imported(conn, history_file, max_entries)
        if ledger_file is not None:
            _ensure_ledger_imported(conn, ledger_file)
        with conn:
            # The backup has no running print (backups exclude it), so the
            # local 2.x active_prints.json is stale and must not be imported
            # after this restore.
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (_ACTIVE_IMPORTED_KEY, "1"))
            conn.execute("DELETE FROM prints WHERE state = 'running'")
        _restore_done.set()


def check_restore_file(path: Path) -> None:
    """Check a database before it replaces the live store: readable, intact,
    and from a schema this version knows. Raises ValueError with the reason."""
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise ValueError(f"the database is damaged: {e}") from e
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise ValueError("the database is damaged")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            raise ValueError("the database has no Spooler schema")
        if version > SCHEMA_VERSION:
            raise ValueError(
                f"the database schema version {version} is newer than this Spooler ({SCHEMA_VERSION})")
    except sqlite3.Error as e:
        raise ValueError(f"the database is damaged: {e}") from e
    finally:
        conn.close()


def _open(db_path: Path) -> sqlite3.Connection:
    """The connection for this path, created and stamped with the schema first."""
    global _conn, _conn_path
    if _suspended:
        raise OSError("the data store is being restored")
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
        else:
            if version == 1:
                _migrate_v1(conn)
                version = 2
            if version == 2:
                _migrate_v2(conn)
                version = 3
            if version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"the data store at {db_path} has schema version {version}; "
                    f"this Spooler needs {SCHEMA_VERSION}")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.commit()
        _lock_down(path)
        fs = network_filesystem(db_path.parent)
        if fs:
            _log.warning("[Store] DATA_DIR is on a network filesystem (%s); SQLite's WAL is unsafe "
                         "there. Keep DATA_DIR on local disk.", fs)
    except Exception:
        conn.close()
        raise

    _conn, _conn_path = conn, path
    return conn


def _lock_down(path: str) -> None:
    """The store holds history and ledger notes; keep it owner-only like the old
    ledger file. SQLite makes -wal/-shm itself, so cover the ones that exist."""
    for name in (path, path + "-wal", path + "-shm"):
        try:
            os.chmod(name, 0o600)
        except FileNotFoundError:
            pass
        except OSError as e:
            _log.debug("[Store] Could not restrict %s: %s", name, e)


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS prints (
            seq        INTEGER PRIMARY KEY AUTOINCREMENT,
            id         TEXT NOT NULL UNIQUE,
            printer_id TEXT,
            state      TEXT NOT NULL DEFAULT 'finished',
            data       TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS prints_running
            ON prints(printer_id, state);
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )
    conn.executescript(_LEDGER_SCHEMA)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    """Add the running-print columns to a slice-1 store."""
    conn.execute("ALTER TABLE prints ADD COLUMN printer_id TEXT")
    conn.execute("ALTER TABLE prints ADD COLUMN state TEXT NOT NULL DEFAULT 'finished'")
    for seq, data in conn.execute("SELECT seq, data FROM prints").fetchall():
        try:
            printer_id = json.loads(data).get("printer_id")
        except (json.JSONDecodeError, AttributeError) as e:
            _log.warning("[Store] Skipping an unreadable print row %s during migration: %s", seq, e)
            continue
        if printer_id:
            conn.execute("UPDATE prints SET printer_id = ? WHERE seq = ?", (printer_id, seq))
    conn.execute("CREATE INDEX IF NOT EXISTS prints_running ON prints(printer_id, state)")


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """Add the ledger table (slice 3)."""
    conn.executescript(_LEDGER_SCHEMA)


def _import_id(entry: dict) -> str:
    """A deterministic id for an id-less 2.x entry. If the import flag is ever
    lost, re-importing the same file must not create a second copy."""
    stable = json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(stable.encode()).hexdigest()[:32]


def _with_id(entry: dict, *, stable: bool = False) -> dict:
    if entry.get("id"):
        return entry
    return {**entry, "id": _import_id(entry) if stable else uuid.uuid4().hex}


def _read_legacy(legacy_file: Path, what: str) -> list | None:
    """A 2.x JSON list, or None when it can't be read (retry next start)."""
    try:
        raw = legacy_file.read_text()
    except FileNotFoundError:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", legacy_file.name, e)
        return None
    if not isinstance(entries, list):
        _log.warning("[Store] %s is not a list of %s entries; leaving it alone",
                     legacy_file.name, what)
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
    entries = _read_legacy(history_file, "history")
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
            entry = _with_id(entry, stable=True)
            cur = conn.execute(
                "INSERT OR IGNORE INTO prints(id, printer_id, state, data) "
                "VALUES (?, ?, 'finished', ?)",
                (entry["id"], entry.get("printer_id"), json.dumps(entry)),
            )
            imported += cur.rowcount
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_IMPORTED_KEY, "1"))
    if imported:
        _log.info("[Store] Imported %d history entr%s from %s",
                  imported, "y" if imported == 1 else "ies", history_file.name)
    return imported


def _read_active_file(path: Path) -> dict | None:
    """2.x's active_prints.json: {printer_id: accounting}, or None when it
    can't be read (retry next start)."""
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return {}
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", path.name, e)
        return None
    if not isinstance(entries, dict):
        _log.warning("[Store] %s is not a {printer: accounting} object; leaving it alone", path.name)
        return None
    return entries


def import_active(db_path: Path, history_file: Path, max_entries: int,
                  active_file: Path) -> int:
    """Import 2.x's running print once, so an upgrade mid-print keeps its
    accounting and the filament is still deducted when the print ends."""
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        if conn.execute("SELECT 1 FROM meta WHERE key = ?", (_ACTIVE_IMPORTED_KEY,)).fetchone():
            return 0
        entries = _read_active_file(active_file)
        if entries is None:
            return 0
        imported = 0
        with conn:
            for printer_id, data in entries.items():
                if not isinstance(data, dict) or not data.get("print_id"):
                    continue
                already = conn.execute(
                    "SELECT 1 FROM prints WHERE printer_id = ? AND state = 'running'",
                    (printer_id,)).fetchone()
                if already:
                    # A 3.x running row is newer than the 2.x file.
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO prints(id, printer_id, state, data) "
                    "VALUES (?, ?, 'running', ?)",
                    (data["print_id"], printer_id, json.dumps(data)))
                imported += cur.rowcount
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (_ACTIVE_IMPORTED_KEY, "1"))
        if imported:
            _log.info("[Store] Imported the running print of %d printer(s) from %s",
                      imported, active_file.name)
        return imported


def _ensure_ledger_imported(conn: sqlite3.Connection, ledger_file: Path) -> int:
    """Import spoolman_ledger.json once; the same one-way rule as history.json."""
    if conn.execute("SELECT 1 FROM meta WHERE key = ?", (_LEDGER_IMPORTED_KEY,)).fetchone():
        return 0
    entries = _read_legacy(ledger_file, "ledger")
    if entries is None:
        return 0
    imported = 0
    with conn:
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id") or not entry.get("history_id"):
                continue
            if not entry.get("status"):
                continue
            cur = conn.execute(_LEDGER_INSERT, _ledger_values(entry))
            imported += cur.rowcount
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_LEDGER_IMPORTED_KEY, "1"))
    if imported:
        _log.info("[Store] Imported %d ledger entr%s from %s",
                  imported, "y" if imported == 1 else "ies", ledger_file.name)
    return imported


def import_ledger(db_path: Path, ledger_file: Path) -> int:
    """Run the one-time ledger import explicitly. Safe to call twice."""
    with _locked_store():
        return _ensure_ledger_imported(_open(db_path), ledger_file)


def import_history(db_path: Path, history_file: Path, max_entries: int) -> int:
    """Run the one-time import explicitly (startup, tests). Safe to call twice."""
    with _locked_store():
        return _ensure_imported(_open(db_path), history_file, max_entries)


def load_history(db_path: Path, history_file: Path, max_entries: int) -> list:
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        rows = conn.execute(
            "SELECT data FROM prints WHERE state != 'running' ORDER BY seq").fetchall()
    history = []
    for (data,) in rows:
        try:
            history.append(json.loads(data))
        except json.JSONDecodeError:
            _log.warning("[Store] Skipping an unreadable print row")
    return history


def recent_history(db_path: Path, history_file: Path, max_entries: int, limit: int) -> list:
    """The newest `limit` finished prints, newest first, without decoding the rest."""
    if limit <= 0:
        return []
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        rows = conn.execute(
            "SELECT data FROM prints WHERE state != 'running' ORDER BY seq DESC LIMIT ?",
            (limit,)).fetchall()
    return _decode_history(rows)


def get_history_entry(db_path: Path, history_file: Path, max_entries: int,
                      entry_id: str) -> dict | None:
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        row = conn.execute(
            "SELECT data FROM prints WHERE id = ? AND state != 'running'",
            (entry_id,)).fetchone()
    decoded = _decode_history([row] if row is not None else [])
    return decoded[0] if decoded else None


def _decode_history(rows) -> list:
    decoded = []
    for (data,) in rows:
        try:
            decoded.append(json.loads(data))
        except json.JSONDecodeError:
            _log.warning("[Store] Skipping an unreadable print row")
    return decoded


def append_history(db_path: Path, history_file: Path, max_entries: int,
                   entry: dict, ledger_entries: list | None = None) -> list:
    """Append one print; return the entries that fell off the retention cap.

    `ledger_entries` are written in the same transaction, so a print can never
    end up in history without the deductions that belong to it.
    """
    entry = _with_id(entry)
    entry.setdefault("revision", 0)
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        dropped = []
        with conn:
            # Re-appending an id that is already finished (a retried orphan)
            # updates it in place and keeps its place in the list. A running
            # row must move to the end, so it still goes through REPLACE.
            updated = conn.execute(
                "UPDATE prints SET printer_id = ?, data = ? "
                "WHERE id = ? AND state = 'finished'",
                (entry.get("printer_id"), json.dumps(entry), entry["id"]))
            if updated.rowcount == 0:
                conn.execute(
                    "INSERT OR REPLACE INTO prints(id, printer_id, state, data) "
                    "VALUES (?, ?, 'finished', ?)",
                    (entry["id"], entry.get("printer_id"), json.dumps(entry)))
            for ledger_entry in ledger_entries or []:
                _insert_ledger(conn, ledger_entry)
            count = conn.execute(
                "SELECT COUNT(*) FROM prints WHERE state != 'running'").fetchone()[0]
            overflow = max(0, count - max_entries)
            if overflow:
                rows = conn.execute(
                    "SELECT data FROM prints WHERE state != 'running' "
                    "ORDER BY seq LIMIT ?", (overflow,)).fetchall()
                conn.execute(
                    "DELETE FROM prints WHERE seq IN "
                    "(SELECT seq FROM prints WHERE state != 'running' "
                    "ORDER BY seq LIMIT ?)", (overflow,))
                dropped = [json.loads(data) for (data,) in rows]
    return dropped


def update_history_entry(db_path: Path, history_file: Path, max_entries: int,
                         entry_id: str, fields: dict) -> bool:
    """Merge `fields` into one finished entry. False if it is no longer in the
    store (or is still the running row)."""
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        row = conn.execute(
            "SELECT data FROM prints WHERE id = ? AND state != 'running'",
            (entry_id,)).fetchone()
        if row is None:
            return False
        entry = json.loads(row[0])
        entry.update(fields)
        entry["revision"] = int(entry.get("revision") or 0) + 1
        with conn:
            conn.execute("UPDATE prints SET data = ? WHERE id = ? AND state != 'running'",
                         (json.dumps(entry), entry_id))
        return True


def attach_deductions(db_path: Path, history_file: Path, max_entries: int,
                      print_id: str, spools: list, ledger_entries: list) -> bool:
    """Attach `spools` to a finished print and write its ledger entries in one
    transaction. False (and nothing written) if the print is not there."""
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        with conn:
            row = conn.execute(
                "SELECT data FROM prints WHERE id = ? AND state != 'running'",
                (print_id,)).fetchone()
            if row is None:
                return False
            entry = json.loads(row[0])
            entry["spools"] = spools
            entry["revision"] = int(entry.get("revision") or 0) + 1
            conn.execute("UPDATE prints SET data = ? WHERE id = ? AND state != 'running'",
                         (json.dumps(entry), print_id))
            for ledger_entry in ledger_entries:
                _insert_ledger(conn, ledger_entry)
        return True


# ── the filament ledger ──────────────────────────────────────────────────────

def _ledger_values(entry: dict) -> tuple:
    return tuple(entry.get(field, 0 if field == "attempts" else None) for field in _LEDGER_FIELDS)


def _insert_ledger(conn: sqlite3.Connection, entry: dict) -> None:
    conn.execute(_LEDGER_INSERT, _ledger_values(entry))


def _ledger_dict(row) -> dict:
    return dict(zip(_LEDGER_FIELDS, row))


def add_ledger_entry(db_path: Path, entry: dict) -> bool:
    """Record one deduction. False if this print already has that spool's entry."""
    with _locked_store():
        conn = _open(db_path)
        with conn:                  # commit on success, roll back a failed write
            cur = conn.execute(_LEDGER_INSERT, _ledger_values(entry))
        return cur.rowcount > 0


def save_ledger_entry(db_path: Path, entry: dict) -> None:
    with _locked_store():
        conn = _open(db_path)
        with conn:
            conn.execute(_LEDGER_UPSERT, _ledger_values(entry))


def get_ledger(db_path: Path, entry_id: str) -> dict | None:
    with _locked_store():
        conn = _open(db_path)
        row = conn.execute(
            "SELECT " + ", ".join(_LEDGER_FIELDS) + " FROM ledger WHERE id = ?",
            (entry_id,)).fetchone()
    return None if row is None else _ledger_dict(row)


def all_ledger(db_path: Path) -> list:
    with _locked_store():
        conn = _open(db_path)
        rows = conn.execute(
            "SELECT " + ", ".join(_LEDGER_FIELDS) + " FROM ledger ORDER BY rowid").fetchall()
    return [_ledger_dict(row) for row in rows]


def due_ledger(db_path: Path, now: float) -> list:
    with _locked_store():
        conn = _open(db_path)
        rows = conn.execute(
            "SELECT " + ", ".join(_LEDGER_FIELDS) + " FROM ledger "
            "WHERE status IN ('pending', 'failed') AND next_try_at IS NOT NULL "
            "AND next_try_at <= ? ORDER BY rowid", (now,)).fetchall()
    return [_ledger_dict(row) for row in rows]


def delete_ledger_entries(db_path: Path, entry_ids: list) -> int:
    if not entry_ids:
        return 0
    with _locked_store():
        conn = _open(db_path)
        with conn:
            cur = conn.execute(
                "DELETE FROM ledger WHERE id IN (" + ", ".join("?" for _ in entry_ids) + ")",
                tuple(entry_ids))
        return cur.rowcount


def save_running(db_path: Path, history_file: Path, max_entries: int,
                 printer_id: str, data: dict) -> None:
    """Write this printer's running print. One row per print: a second save
    updates it, and a finished row with the same id is never overwritten."""
    print_id = data.get("print_id") if isinstance(data, dict) else None
    if not print_id:
        raise ValueError("a running print needs a print_id")
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        with conn:
            # A missed end must not leave a second invisible running row.
            conn.execute(
                "DELETE FROM prints WHERE printer_id = ? AND state = 'running' AND id != ?",
                (printer_id, print_id))
            conn.execute(
                "INSERT INTO prints(id, printer_id, state, data) "
                "VALUES (?, ?, 'running', ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "printer_id = excluded.printer_id, state = 'running', data = excluded.data "
                "WHERE prints.state = 'running'",
                (print_id, printer_id, json.dumps(data)))


def load_running(db_path: Path, history_file: Path, max_entries: int,
                 printer_id: str) -> dict | None:
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        row = conn.execute(
            "SELECT data FROM prints WHERE printer_id = ? AND state = 'running' "
            "ORDER BY seq DESC LIMIT 1", (printer_id,)).fetchone()
    return _decode_row(row)


def load_running_by_id(db_path: Path, history_file: Path, max_entries: int,
                       print_id: str) -> tuple[str, dict] | None:
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        row = conn.execute(
            "SELECT printer_id, data FROM prints WHERE id = ? AND state = 'running'",
            (print_id,)).fetchone()
    if row is None:
        return None
    data = _decode_row((row[1],))
    return None if data is None else (row[0], data)


def clear_running(db_path: Path, history_file: Path, max_entries: int,
                  printer_id: str) -> None:
    with _locked_store():
        conn = _open(db_path)
        _ensure_imported(conn, history_file, max_entries)
        with conn:
            conn.execute(
                "DELETE FROM prints WHERE printer_id = ? AND state = 'running'",
                (printer_id,))


def _decode_row(row) -> dict | None:
    if row is None:
        return None
    try:
        data = json.loads(row[0])
    except json.JSONDecodeError:
        _log.warning("[Store] Skipping an unreadable running print row")
        return None
    return data if isinstance(data, dict) else None


def backfill_ids(db_path: Path, history_file: Path, max_entries: int) -> int:
    """Give an id to any row that predates them. The import already does this for
    history.json, so this only catches a hand-edited store; it is a no-op."""
    changed = 0
    with _locked_store():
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
