"""The filament ledger table inside the store.

One row per deduction that has to reach (or has reached) Spoolman. The table's
shape, row mapping and SQL live here; ``store.Store`` owns the connection and
mixes these operations in. ``ledger`` is the domain module above this one.

The history write and its ledger rows are one transaction: ``store`` imports
``insert`` from here and calls it inside the transaction it already holds.
"""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager

# The column order for the insert, the upsert and the read-back. The DDL below
# and the store's migration repeat the names: a new column touches all three.
FIELDS = ("id", "history_id", "job_id", "printer_id", "spool_id", "grams", "mm", "created_at",
          "status", "attempts", "last_error", "sent_at", "next_try_at", "location", "note",
          "part", "check_note", "moved_to")
_COLUMNS = ", ".join(FIELDS)
_PLACEHOLDERS = ", ".join("?" for _ in FIELDS)
_INSERT_VALUES = f"INSERT INTO ledger({_COLUMNS}) VALUES ({_PLACEHOLDERS})"
_INSERT = f"INSERT OR IGNORE INTO ledger({_COLUMNS}) VALUES ({_PLACEHOLDERS})"
_MERGE = (
    _INSERT_VALUES + " ON CONFLICT(id) DO UPDATE SET "
    "grams = CASE WHEN ledger.status IN ('sent', 'sending') "
    "THEN ledger.grams ELSE excluded.grams END, "
    "mm = CASE WHEN ledger.status IN ('sent', 'sending') "
    "THEN ledger.mm ELSE excluded.mm END, "
    "printer_id = COALESCE(excluded.printer_id, ledger.printer_id), "
    "job_id = COALESCE(excluded.job_id, ledger.job_id), "
    "location = COALESCE(excluded.location, ledger.location), "
    "note = COALESCE(excluded.note, ledger.note)"
)
_UPSERT = (
    _INSERT_VALUES + " ON CONFLICT(id) DO UPDATE SET "
    + ", ".join(f"{field} = excluded.{field}" for field in FIELDS if field != "id")
)
_JOB_INDEX = "CREATE INDEX IF NOT EXISTS ledger_job ON ledger(job_id)"
_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS ledger (
        id          TEXT PRIMARY KEY,
        history_id  TEXT NOT NULL,
        job_id      TEXT,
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
        note        TEXT,
        part        INTEGER,
        check_note  TEXT,
        moved_to    INTEGER
    )
    """,
    "CREATE INDEX IF NOT EXISTS ledger_due ON ledger(status, next_try_at)",
    "CREATE INDEX IF NOT EXISTS ledger_history ON ledger(history_id)",
)


def ensure_job_index(conn: sqlite3.Connection) -> None:
    conn.execute(_JOB_INDEX)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the ledger table and indexes if they are missing.

    Runs statement by statement so the caller can keep it inside its schema
    transaction; ``executescript`` would commit that transaction first. The
    job_id index waits until the v4 migration has added the column to an older
    ledger table.
    """
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
    if "job_id" in columns:
        ensure_job_index(conn)


def insert(conn: sqlite3.Connection, entry: dict) -> sqlite3.Cursor:
    return conn.execute(_INSERT, _values(entry))


def merge(conn: sqlite3.Connection, entry: dict) -> sqlite3.Cursor:
    """Record a print's deduction, refreshing amounts and metadata on a retry
    while keeping the send state (status, attempts, sent_at, last_error) and
    any already-bound spool_id untouched."""
    return conn.execute(_MERGE, _values(entry))


# A partial deduction (#142) carries `part`, its number within the print; a
# sent one whose link was corrected afterwards carries `check`, what to verify
# in Spoolman; a part moved to the right spool names it in `moved_to`. The
# column is check_note because CHECK is an SQL keyword.
_RENAMED = {"check_note": "check"}


def _values(entry: dict) -> tuple:
    return tuple(entry.get(_RENAMED.get(field, field), 0 if field == "attempts" else None)
                 for field in FIELDS)


def add_part_columns(conn: sqlite3.Connection) -> None:
    """Add the #142 columns to a ledger table that predates them."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
    for name, kind in (("part", "INTEGER"), ("check_note", "TEXT"), ("moved_to", "INTEGER")):
        if name not in existing:
            conn.execute(f"ALTER TABLE ledger ADD COLUMN {name} {kind}")


def _as_dict(row) -> dict:
    entry = {_RENAMED.get(field, field): value for field, value in zip(FIELDS, row)}
    if entry.get("part") is None:
        del entry["part"]        # a final deduction has no part number, as before #142
    return entry


class LedgerOps:
    """Mixin for :class:`store.Store`; the store supplies ``connection()``."""

    def connection(self) -> AbstractContextManager[sqlite3.Connection]:
        raise NotImplementedError

    def open(self) -> None:
        raise NotImplementedError

    def add_ledger_entry(self, entry: dict) -> bool:
        """Record one deduction. False if this print already has that spool's entry."""
        self.open()
        with self.connection() as conn, conn:      # commit on success, roll back a failed write
            cur = insert(conn, entry)
        return cur.rowcount > 0

    def save_ledger_entry(self, entry: dict) -> None:
        self.open()
        with self.connection() as conn, conn:
            conn.execute(_UPSERT, _values(entry))

    def replace_ledger_entry(self, old: dict, new: dict) -> None:
        """Save `old` and add `new` (unless its id is there) in one
        transaction, so a part moved to another spool is never lost between
        the two writes (#142)."""
        self.open()
        with self.connection() as conn, conn:
            conn.execute(_UPSERT, _values(old))
            insert(conn, new)

    def get_ledger(self, entry_id: str) -> dict | None:
        self.open()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT " + _COLUMNS + " FROM ledger WHERE id = ?", (entry_id,)).fetchone()
        return None if row is None else _as_dict(row)

    def all_ledger(self) -> list:
        self.open()
        with self.connection() as conn:
            rows = conn.execute("SELECT " + _COLUMNS + " FROM ledger ORDER BY rowid").fetchall()
        return [_as_dict(row) for row in rows]

    def ledger_for_job(self, job_id: str) -> list:
        """The deductions a queue job produced, oldest first."""
        self.open()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT " + _COLUMNS + " FROM ledger WHERE job_id = ? "
                "ORDER BY created_at, rowid", (job_id,)).fetchall()
        return [_as_dict(row) for row in rows]

    def due_ledger(self, now: float) -> list:
        self.open()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT " + _COLUMNS + " FROM ledger "
                "WHERE status IN ('pending', 'failed') AND next_try_at IS NOT NULL "
                "AND next_try_at <= ? ORDER BY rowid", (now,)).fetchall()
        return [_as_dict(row) for row in rows]

    def delete_ledger_entries(self, entry_ids: list) -> int:
        if not entry_ids:
            return 0
        self.open()
        with self.connection() as conn, conn:
            cur = conn.execute(
                "DELETE FROM ledger WHERE id IN (" + ", ".join("?" for _ in entry_ids) + ")",
                tuple(entry_ids))
        return cur.rowcount
