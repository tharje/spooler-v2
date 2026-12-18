"""The SQLite store: Spooler's durable data behind the persistence API.

One connection, WAL, and the schema version in ``PRAGMA user_version``. The
``prints`` table holds one row per print: a finished print (the list that used
to be ``history.json``) and, while one is running, that print's session row
with ``state = 'running'``. ``history.json`` is imported on first open and
never written; a start after a 2.x downgrade merges the entries that file
gained (by id, never overwriting); see ``persistence`` for the functions
callers use.

``Store`` is the value object for one data directory: the paths and the history
cap, plus the history/running-print operations. ``persistence`` constructs and
caches it and stays the facade. The ledger's table and operations live in
``ledger_store``; its rows are written in the same transaction as the print
they belong to.

The connection is shared (``check_same_thread=False``) and every operation
takes one module lock, so printer tasks ending in worker threads and the
asyncio loop can't interleave a read with a half-finished write.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, cast

import ledger_store

SCHEMA_VERSION = 5

_IMPORTED_KEY = "history_imported"
_IMPORTED_DIGEST_KEY = "history_imported_digest"
_ACTIVE_IMPORTED_KEY = "active_prints_imported"
_ACTIVE_IMPORTED_DIGEST_KEY = "active_prints_imported_digest"
_ACTIVE_IMPORTED_IDS_KEY = "active_prints_imported_ids"
_ACTIVE_SKIP_STAT_KEY = "active_prints_skip_stat"
_LEDGER_IMPORTED_KEY = "ledger_imported"
_LABELS_REPAIRED_KEY = "labels_repaired"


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
def _locked_store(wait_out_restore: bool = False):
    """Hold the store lock, waiting out a restore rather than failing a write.

    A print can finish while an operator restores a backup; its history write
    must land in the store that comes out of the restore, not raise because the
    file was briefly suspended. Ordinary callers still give up after 60 s with
    an actionable error; finish writes wait for the restore to finish.
    """
    while True:
        if wait_out_restore:
            _restore_done.wait()
        elif not _restore_done.wait(timeout=60):
            raise OSError("the data store is being restored")
        _db_lock.acquire()
        if not _suspended:
            try:
                yield
            finally:
                _db_lock.release()
            return
        _db_lock.release()


def _epoch(value) -> float | None:
    """An ISO timestamp as an epoch second; None when it cannot be read.

    The offset is the server's timezone at write time. If a container's TZ
    changes later, rows written under the old zone and new date bounds can
    disagree; the printed timestamp in the JSON stays the authority.
    """
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _result_of(entry: dict) -> str:
    """The filterable result, with the same old-entry fallback as
    ``stats.end_state_of``: an entry without a known end state is complete when
    it says ``completed``, otherwise cancelled."""
    result = entry.get("end_state")
    if result in ("complete", "cancelled", "error"):
        return result
    return "complete" if entry.get("completed") else "cancelled"


def _project(entry: dict) -> tuple:
    """The scalar columns for one print record: ended_at, result, filename,
    reference, material. The JSON stays canonical; these are a projection."""
    return (_epoch(entry.get("timestamp")), _result_of(entry), entry.get("filename"),
            entry.get("reference"), entry.get("material"))


def _query_epoch(value, end_of_day: bool = False) -> float | None:
    """A query bound (date or date-time) as an epoch; None means no bound.

    An unreadable value is ignored, matching ``stats.filter_entries``; a bare
    date covers that whole day only for the upper bound."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, date):
        return datetime.combine(value, time.min).timestamp()
    text = str(value)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if end_of_day and len(text) <= 10:
        parsed = parsed.replace(hour=23, minute=59, second=59)
    return parsed.timestamp()


def _ended_after_epoch(value) -> float:
    """``ended_after`` is inclusive (callers de-duplicate by id); an unreadable
    value is a bad request."""
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, date):
        return datetime.combine(value, time.min).timestamp()
    parsed = None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        pass
    if parsed is None:
        raise ValueError("ended_after must be a date or a date and time")
    return parsed.timestamp()


def _like(text: str) -> str:
    """A substring pattern for SQL LIKE, with its wildcards escaped."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass
class Store(ledger_store.LedgerOps):
    """One data directory: where the store and its 2.x imports live, and the
    history cap. Constructed by ``persistence`` (tests patch its constants)."""

    db_path: Path
    history_file: Path
    ledger_file: Path
    active_file: Path
    max_entries: int
    _opened: bool = field(default=False, init=False, repr=False, compare=False)

    @contextmanager
    def connection(self, wait_out_restore: bool = False) -> Iterator[sqlite3.Connection]:
        """The open connection while holding the store lock."""
        with _locked_store(wait_out_restore):
            yield _open(self.db_path)

    def open(self, wait_out_restore: bool = False) -> None:
        """Create/migrate the schema and run the one-time 2.x imports.

        Idempotent; startup calls it explicitly, and an operation that is the
        first thing to touch the store in a process/test calls it too.
        """
        if self._opened:
            return
        with self.connection(wait_out_restore) as conn:
            _ensure_imported(conn, self.history_file, self.max_entries)
            _ensure_ledger_imported(conn, self.ledger_file)
        self._opened = True

    # ── history ─────────────────────────────────────────────────────────────

    def import_history(self) -> int:
        """Run the one-time history import explicitly. Safe to call twice."""
        with self.connection() as conn:
            return _ensure_imported(conn, self.history_file, self.max_entries)

    def import_ledger(self) -> int:
        """Run the one-time ledger import explicitly. Safe to call twice."""
        with self.connection() as conn:
            return _ensure_ledger_imported(conn, self.ledger_file)

    def load_history(self, printer_ids: set[str] | None = None) -> list:
        """The finished prints, oldest first, optionally only the given printer
        visibility set (entries without a printer stay in)."""
        self.open()
        sql = "SELECT data FROM prints WHERE state != 'running'"
        args: tuple = ()
        if printer_ids is not None:
            ids = sorted(printer_ids)
            if ids:
                sql += (" AND (printer_id IS NULL OR printer_id = '' OR printer_id IN ("
                        + ", ".join("?" for _ in ids) + "))")
                args = tuple(ids)
            else:
                sql += " AND (printer_id IS NULL OR printer_id = '')"
        sql += " ORDER BY ended_at IS NULL, ended_at, seq"
        with self.connection() as conn:
            rows = conn.execute(sql, args).fetchall()
        return _decode_history(rows)

    def history_printer_ids(self) -> set:
        """The printer ids that appear in finished history (for visibility)."""
        self.open()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT DISTINCT printer_id FROM prints "
                "WHERE state != 'running' AND printer_id IS NOT NULL AND printer_id != ''").fetchall()
        return {row[0] for row in rows}

    def recent_history(self, limit: int) -> list:
        """The newest `limit` finished prints, newest first, without decoding the rest."""
        if limit <= 0:
            return []
        self.open()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT data FROM prints WHERE state != 'running' "
                "ORDER BY ended_at IS NULL, ended_at DESC, seq DESC LIMIT ?",
                (limit,)).fetchall()
        return _decode_history(rows)

    def get_history_entry(self, entry_id: str) -> dict | None:
        self.open()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT data FROM prints WHERE id = ? AND state != 'running'",
                (entry_id,)).fetchone()
        decoded = _decode_history([row] if row is not None else [])
        return decoded[0] if decoded else None

    def _query_where(self, *, printer_id: str | None = None,
                     printer_ids: set[str] | None = None, from_ts=None, to_ts=None,
                     result: str | None = None, material: str | None = None,
                     text: str | None = None, reference: str | None = None,
                     ended_after=None) -> tuple[str, list]:
        where = ["state != 'running'", "ended_at IS NOT NULL"]
        args: list = []
        if printer_id:
            where.append("printer_id = ?")
            args.append(printer_id)
        elif printer_ids is not None:
            ids = sorted(printer_ids)
            if ids:
                where.append("(printer_id IS NULL OR printer_id = '' OR printer_id IN ("
                             + ", ".join("?" for _ in ids) + "))")
                args.extend(ids)
            else:
                where.append("(printer_id IS NULL OR printer_id = '')")
        lo = _query_epoch(from_ts)
        if lo is not None:
            where.append("ended_at >= ?")
            args.append(lo)
        hi = _query_epoch(to_ts, end_of_day=True)
        if hi is not None:
            where.append("ended_at <= ?")
            args.append(hi)
        if ended_after not in (None, ""):
            # Inclusive: a client syncing by the last ended_at must not miss a
            # print written in the same second; it de-duplicates by id.
            where.append("ended_at >= ?")
            args.append(_ended_after_epoch(ended_after))
        if result:
            where.append("result = ?")
            args.append(result)
        if material:
            where.append("material = ?")
            args.append(material)
        if reference not in (None, ""):
            where.append("reference = ?")
            args.append(reference)
        if text:
            # LIKE folds ASCII only ('Ø' != 'ø'); casefold both sides so Nordic
            # and German names match too. ß folds to ss, as str.casefold does.
            pattern = _like(str(text).casefold())
            where.append("(casefold(filename) LIKE ? ESCAPE '\\' "
                         "OR casefold(reference) LIKE ? ESCAPE '\\')")
            args.extend((pattern, pattern))
        return " AND ".join(where), args

    def query(self, *, printer_id: str | None = None, printer_ids: set[str] | None = None,
              from_ts=None, to_ts=None, result: str | None = None,
              material: str | None = None, text: str | None = None,
              reference: str | None = None, ended_after=None,
              newest_first: bool = False, limit: int | None = None) -> list:
        """Finished prints matching a filter, oldest first unless `newest_first`.

        `result` is complete/cancelled/error, using the same fallback as
        ``stats.end_state_of``. `text` matches filename or reference
        (case-insensitive); `reference` is exact. A date-only `to_ts` covers
        the whole day. `printer_ids` is a visibility set: an entry with no
        printer id stays in, the way ``_visible_history`` keeps it. `ended_after`
        is inclusive.

        Entries without a readable timestamp are left out, as in
        ``stats.filter_entries``. Only the matching rows are decoded.
        """
        self.open()
        where, args = self._query_where(
            printer_id=printer_id, printer_ids=printer_ids, from_ts=from_ts, to_ts=to_ts,
            result=result, material=material, text=text, reference=reference,
            ended_after=ended_after)
        order = "ended_at DESC, seq DESC" if newest_first else "ended_at ASC, seq ASC"
        sql = "SELECT data FROM prints WHERE " + where + " ORDER BY " + order
        if limit is not None:
            sql += " LIMIT ?"
            args.append(max(0, int(limit)))
        with self.connection() as conn:
            rows = conn.execute(sql, tuple(args)).fetchall()
        return _decode_history(rows)

    def query_page(self, *, printer_id: str | None = None,
                   printer_ids: set[str] | None = None, from_ts=None, to_ts=None,
                   result: str | None = None, material: str | None = None,
                   text: str | None = None, reference: str | None = None,
                   ended_after=None, newest_first: bool = False,
                   limit: int = 50, offset: int = 0) -> tuple[list, int]:
        """One page of ``query`` and the total number of matches, both done in
        SQL so only the page's rows are decoded. Prints ending in the same
        second are ordered by their permanent id (the documented cursor
        tie-break)."""
        self.open()
        where, args = self._query_where(
            printer_id=printer_id, printer_ids=printer_ids, from_ts=from_ts, to_ts=to_ts,
            result=result, material=material, text=text, reference=reference,
            ended_after=ended_after)
        order = "ended_at DESC, id DESC" if newest_first else "ended_at ASC, id ASC"
        with self.connection() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM prints WHERE " + where, tuple(args)).fetchone()[0]
            rows = conn.execute(
                "SELECT data FROM prints WHERE " + where + " ORDER BY " + order
                + " LIMIT ? OFFSET ?",
                (*args, max(0, int(limit)), max(0, int(offset)))).fetchall()
        return _decode_history(rows), int(total)

    def append_history(self, entry: dict, ledger_entries: list | None = None) -> list:
        """Append one print; return the entries that fell off the retention cap.

        `ledger_entries` are written in the same transaction, so a print can never
        end up in history without the deductions that belong to it.
        """
        entry = _with_id(entry)
        entry.setdefault("revision", 0)
        self.open(wait_out_restore=True)
        with self.connection(wait_out_restore=True) as conn:
            dropped = []
            with conn:
                # Re-appending an id that is already finished (a retried orphan)
                # updates it in place and keeps its place in the list. A running
                # row must move to the end, so it still goes through REPLACE.
                updated = conn.execute(
                    "UPDATE prints SET printer_id = ?, ended_at = ?, result = ?, filename = ?, "
                    "reference = ?, material = ?, data = ? "
                    "WHERE id = ? AND state = 'finished'",
                    (entry.get("printer_id"), *_project(entry), json.dumps(entry), entry["id"]))
                if updated.rowcount == 0:
                    keep = True
                    present = conn.execute(
                        "SELECT 1 FROM prints WHERE id = ?", (entry["id"],)).fetchone()
                    if present is None and self.max_entries > 0:
                        count = conn.execute(
                            "SELECT COUNT(*) FROM prints WHERE state != 'running'").fetchone()[0]
                        oldest = conn.execute(
                            "SELECT ended_at FROM prints WHERE state != 'running' "
                            "ORDER BY ended_at IS NULL, ended_at, seq LIMIT 1").fetchone()
                        if count >= self.max_entries and oldest is not None:
                            ended = _epoch(entry.get("timestamp"))
                            new_key = (ended is None, ended if ended is not None else 0.0)
                            old_key = (oldest[0] is None,
                                       oldest[0] if oldest[0] is not None else 0.0)
                            # A retried old print must not come back and evict a
                            # newer one when the history is already full.
                            keep = not new_key < old_key
                    if keep:
                        conn.execute(
                            "INSERT OR REPLACE INTO prints(id, printer_id, state, ended_at, result, "
                            "filename, reference, material, data) "
                            "VALUES (?, ?, 'finished', ?, ?, ?, ?, ?, ?)",
                            (entry["id"], entry.get("printer_id"), *_project(entry),
                             json.dumps(entry)))
                for ledger_entry in ledger_entries or []:
                    ledger_store.merge(conn, ledger_entry)
                count = conn.execute(
                    "SELECT COUNT(*) FROM prints WHERE state != 'running'").fetchone()[0]
                overflow = max(0, count - self.max_entries)
                if overflow:
                    # Oldest print time first, not seq: a re-imported row gets a
                    # new seq, so seq would keep a stale old print and drop a
                    # newer one. Rows without a time go last, matching load_history.
                    oldest = ("SELECT seq FROM prints WHERE state != 'running' "
                              "ORDER BY ended_at IS NULL, ended_at, seq LIMIT ?")
                    rows = conn.execute(
                        "SELECT data FROM prints WHERE state != 'running' "
                        "AND seq IN (" + oldest + ") ORDER BY ended_at IS NULL, ended_at, seq",
                        (overflow,)).fetchall()
                    conn.execute("DELETE FROM prints WHERE seq IN (" + oldest + ")",
                                 (overflow,))
                    dropped = [json.loads(data) for (data,) in rows]
        return dropped

    def update_history_entry(self, entry_id: str, fields: dict) -> bool:
        """Merge `fields` into one finished entry. False if it is no longer in the
        store (or is still the running row)."""
        self.open()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT data FROM prints WHERE id = ? AND state != 'running'",
                (entry_id,)).fetchone()
            if row is None:
                return False
            entry = json.loads(row[0])
            entry.update(fields)
            entry["revision"] = int(entry.get("revision") or 0) + 1
            with conn:
                conn.execute("UPDATE prints SET ended_at = ?, result = ?, filename = ?, "
                             "reference = ?, material = ?, data = ? "
                             "WHERE id = ? AND state != 'running'",
                             (*_project(entry), json.dumps(entry), entry_id))
            return True

    def attach_deductions(self, print_id: str, spools: list, ledger_entries: list) -> bool:
        """Attach `spools` to a finished print and write its ledger entries in one
        transaction. False if the print is no longer in history; its deductions
        are still recorded so the filament is not lost."""
        self.open(wait_out_restore=True)
        with self.connection(wait_out_restore=True) as conn:
            with conn:
                row = conn.execute(
                    "SELECT data FROM prints WHERE id = ? AND state != 'running'",
                    (print_id,)).fetchone()
                if row is not None:
                    entry = json.loads(row[0])
                    if not entry.get("spools") and (spools or "spools" not in entry):
                        entry["spools"] = spools
                        entry["revision"] = int(entry.get("revision") or 0) + 1
                        conn.execute(
                            "UPDATE prints SET data = ? WHERE id = ? AND state != 'running'",
                            (json.dumps(entry), print_id))
                for ledger_entry in ledger_entries:
                    ledger_store.merge(conn, ledger_entry)
            return row is not None

    def backfill_ids(self) -> int:
        """Give an id to any row that predates them. The import already does this for
        history.json, so this only catches a hand-edited store; it is a no-op."""
        changed = 0
        self.open()
        with self.connection() as conn:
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

    # ── the running print ───────────────────────────────────────────────────

    def save_running(self, printer_id: str, data: dict) -> None:
        """Write this printer's running print. One row per print: a second save
        updates it, and a finished row with the same id is never overwritten."""
        print_id = data.get("print_id") if isinstance(data, dict) else None
        if not print_id:
            raise ValueError("a running print needs a print_id")
        self.open()
        with self.connection() as conn, conn:
            # Upsert first: a late save for an already-finished id is a no-op
            # and must not delete the live print's running row below.
            written = conn.execute(
                "INSERT INTO prints(id, printer_id, state, data) "
                "VALUES (?, ?, 'running', ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "printer_id = excluded.printer_id, state = 'running', data = excluded.data "
                "WHERE prints.state = 'running'",
                (print_id, printer_id, json.dumps(data))).rowcount
            if written:
                # A missed end must not leave a second invisible running row.
                conn.execute(
                    "DELETE FROM prints WHERE printer_id = ? AND state = 'running' AND id != ?",
                    (printer_id, print_id))

    def load_running(self, printer_id: str) -> dict | None:
        self.open()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT data FROM prints WHERE printer_id = ? AND state = 'running' "
                "ORDER BY seq DESC LIMIT 1", (printer_id,)).fetchone()
        return _decode_row(row)

    def load_running_by_id(self, print_id: str) -> tuple[str, dict] | None:
        self.open()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT printer_id, data FROM prints WHERE id = ? AND state = 'running'",
                (print_id,)).fetchone()
        if row is None:
            return None
        data = _decode_row((row[1],))
        return None if data is None else (row[0], data)

    def clear_running(self, printer_id: str, print_id: str) -> None:
        """Drop one print's running row. Scoped by print id, not just printer:
        an older finish must not delete the running row a newer print has."""
        self.open(wait_out_restore=True)
        with self.connection(wait_out_restore=True) as conn, conn:
            conn.execute(
                "DELETE FROM prints WHERE printer_id = ? AND id = ? AND state = 'running'",
                (printer_id, print_id))

    def import_active(self) -> int:
        """Import 2.x's running print once, so an upgrade mid-print keeps its
        accounting and the filament is still deducted when the print ends.

        Digest-gated like history.json, so a file written by a 2.x downgrade
        after a fresh 3.x start is still picked up. Rows imported by an earlier
        attempt are remembered; rows skipped by an id conflict keep the import
        unmarked so the next start retries them."""
        self.open()
        with self.connection() as conn:
            imported_before = conn.execute(
                "SELECT 1 FROM meta WHERE key = ?", (_ACTIVE_IMPORTED_KEY,)).fetchone() is not None
            raw, readable = _read_active_bytes(self.active_file)
            if not readable:
                return 0
            skip_stat = _meta(conn, _ACTIVE_SKIP_STAT_KEY)
            if skip_stat is not None:
                try:
                    st = self.active_file.stat()
                    if skip_stat == f"{st.st_mtime_ns}:{st.st_size}":
                        return 0
                except OSError:
                    pass
            if raw is None:
                if not imported_before:
                    with conn:
                        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                     (_ACTIVE_IMPORTED_KEY, "1"))
                return 0
            digest = hashlib.sha256(raw).hexdigest()
            if imported_before and _meta(conn, _ACTIVE_IMPORTED_DIGEST_KEY) == digest:
                return 0
            entries = _parse_active_file(raw, self.active_file)
            if entries is None:
                return 0
            try:
                prior = set(json.loads(_meta(conn, _ACTIVE_IMPORTED_IDS_KEY) or "[]"))
            except (TypeError, json.JSONDecodeError):
                prior = set()
            imported = 0
            skipped = 0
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
                    if data["print_id"] in prior:
                        continue
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO prints(id, printer_id, state, data) "
                        "VALUES (?, ?, 'running', ?)",
                        (data["print_id"], printer_id, json.dumps(data)))
                    if cur.rowcount == 0:
                        skipped += 1
                        _log.warning("[Store] Could not import running print %s for %s: "
                                     "its id already exists; will retry next start",
                                     data["print_id"], printer_id)
                    else:
                        prior.add(data["print_id"])
                        imported += cur.rowcount
                if skipped:
                    conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                        (_ACTIVE_IMPORTED_IDS_KEY, json.dumps(sorted(prior))))
                else:
                    for key, value in ((_ACTIVE_IMPORTED_KEY, "1"),
                                       (_ACTIVE_IMPORTED_DIGEST_KEY, digest)):
                        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                     (key, value))
                    conn.execute("DELETE FROM meta WHERE key IN (?, ?)",
                                 (_ACTIVE_IMPORTED_IDS_KEY, _ACTIVE_SKIP_STAT_KEY))
            if imported:
                _log.info("[Store] Imported the running print of %d printer(s) from %s",
                          imported, self.active_file.name)
            return imported

    def labels_repaired(self) -> bool:
        """Whether the one-time print label repair (#240 step 3) completed a pass."""
        self.open()
        with self.connection() as conn:
            return _meta(conn, _LABELS_REPAIRED_KEY) is not None

    def mark_labels_repaired(self) -> None:
        """The label repair ran to the end; a later start does not repeat it."""
        self.open()
        with self.connection() as conn, conn:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (_LABELS_REPAIRED_KEY, "1"))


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
    "9p", "afs", "ceph", "glusterfs", "fuse.glusterfs", "afpfs", "webdav",
    # Windows' GetDriveType only says "remote", not which protocol.
    "remote",
})
MOUNTS_FILE = Path("/proc/self/mounts")


def _longest_mount(target: str, mounts: list[tuple[str, str]]) -> str | None:
    """The filesystem of the longest mount point containing the target."""
    best, best_len = None, -1
    for mount, fs in mounts:
        if ((mount == "/" or target == mount or target.startswith(mount.rstrip("/") + "/"))
                and len(mount) > best_len):
            best, best_len = fs, len(mount)
    return best


def _proc_mounts_type(path: Path, mounts_file: Path) -> str | None:
    """Linux's /proc/self/mounts: "device mount fstype options"."""
    try:
        lines = mounts_file.read_text().splitlines()
    except OSError:
        return None
    target = str(Path(path).resolve())
    mounts = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = parts[1].replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n")
        mounts.append((mount, parts[2]))
    return _longest_mount(target, mounts)


def _macos_filesystem_type(path: Path, mount_output: str | None = None) -> str | None:
    """macOS `mount`: "device on /Volumes/My Share (smbfs, nodev, ...)"."""
    if mount_output is None:
        try:
            mount_output = subprocess.run(["mount"], capture_output=True, text=True,
                                          timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return None
    target = str(Path(path).resolve())
    mounts = []
    for line in mount_output.splitlines():
        _, sep, rest = line.partition(" on ")
        if not sep:
            continue
        mount, sep, options = rest.partition(" (")
        if not sep:
            continue
        fs = options.split(",", 1)[0].strip().rstrip(")").strip()
        if mount and fs:
            mounts.append((mount, fs))
    return _longest_mount(target, mounts)


def _windows_filesystem_type(path: Path, drive_type=None) -> str | None:
    """Windows drive roots: DRIVE_REMOTE is a network share, the rest is local.

    `drive_type` is injectable for tests; by default it is kernel32's
    GetDriveTypeW. UNC paths are remote without asking."""
    text = str(path)
    if text.startswith("\\\\"):
        return "remote"
    drive = text[:2] if len(text) >= 2 and text[1] == ":" else ""
    if not drive:
        return None
    if drive_type is None:
        import ctypes
        drive_type = cast(Any, ctypes).windll.kernel32.GetDriveTypeW
    kind = drive_type(drive + "\\")
    if kind == 4:                     # DRIVE_REMOTE
        return "remote"
    if kind in (2, 3, 5, 6):          # removable, fixed, CD-ROM, RAM disk
        return "local"
    return None


def filesystem_type(path: Path, mounts_file: Path | None = None) -> str | None:
    """The filesystem type the path lives on, from the platform's mount list;
    None when that can't be read or no mount matches.

    An explicit `mounts_file` always uses the Linux format (tests). Otherwise
    Linux reads /proc/self/mounts, macOS parses `mount`, and Windows asks for
    the drive type."""
    if mounts_file is not None:
        return _proc_mounts_type(path, mounts_file)
    if sys.platform == "win32":
        return _windows_filesystem_type(path)
    if sys.platform == "darwin":
        return _macos_filesystem_type(path)
    return _proc_mounts_type(path, MOUNTS_FILE)


def network_filesystem(path: Path, mounts_file: Path | None = None) -> str | None:
    """The filesystem type when it is a network share, else None."""
    fs = filesystem_type(path, mounts_file)
    return fs if fs in NETWORK_FILESYSTEMS else None


def backup_to(db_path: Path, dest_path: Path) -> None:
    """Write a consistent copy of the store, without migrating it.

    Safe while the server runs: the lock keeps a write from slipping into the
    copy, and the result is one clean file with no WAL beside it. When the
    store is open, SQLite's VACUUM INTO copies it. Before open_store (the
    pre-upgrade backup), `_open` would migrate the live database as a side
    effect, so a plain SQLite connection copies the old schema as it is with
    the backup API instead. The target must not exist yet."""
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    if dest_path.exists():
        raise FileExistsError(dest_path)
    with _locked_store():
        if _conn is not None and _conn_path == str(db_path):
            conn = _open(db_path)
            conn.commit()
            conn.execute("VACUUM INTO ?", (str(dest_path),))
            return
        src = sqlite3.connect(str(db_path), timeout=30.0)
        try:
            dst = sqlite3.connect(str(dest_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()


def after_restore(db_path: Path, history_file: Path | None = None,
                  ledger_file: Path | None = None, max_entries: int = 0,
                  active_file: Path | None = None) -> None:
    """Open the restored store and prepare it for this machine.

    The running print in a backup belongs to the machine that made it, so it is
    dropped here. A 2.x backup has no database: it is rebuilt from the restored
    JSON files in the same step, so no later write can win the import race.
    Corrupt legacy JSON fails the restore instead of silently leaving an empty
    store; the local 2.x active_prints.json is marked already seen by digest."""
    global _suspended
    with _db_lock:
        _suspended = False
        conn = _open(db_path)
        _prepare_restored(conn, history_file, ledger_file, max_entries, strict=True)
        if active_file is not None:
            _mark_local_active_seen(conn, active_file)
        _restore_done.set()


def _prepare_restored(conn: sqlite3.Connection, history_file: Path | None,
                      ledger_file: Path | None, max_entries: int,
                      strict: bool = False) -> None:
    """Import a 2.x backup's JSON and drop the backup's running print."""
    if history_file is not None:
        _ensure_imported(conn, history_file, max_entries, strict=strict)
    if ledger_file is not None:
        _ensure_ledger_imported(conn, ledger_file, strict=strict)
    with conn:
        # The backup has no running print (backups exclude it), so the local
        # 2.x active_prints.json is stale and must not be imported after this
        # restore.
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_ACTIVE_IMPORTED_KEY, "1"))
        conn.execute("DELETE FROM prints WHERE state = 'running'")


def _mark_local_active_seen(conn: sqlite3.Connection, active_file: Path) -> None:
    """Remember the local 2.x active file as already seen by digest (or by stat
    while unreadable), so a restore never imports a stale running print."""
    active_digest = None
    active_skip_stat = None
    raw, readable = _read_active_bytes(active_file)
    if not readable:
        try:
            st = active_file.stat()
            active_skip_stat = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            active_skip_stat = "unreadable"
    elif raw is not None:
        active_digest = hashlib.sha256(raw).hexdigest()
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_ACTIVE_IMPORTED_KEY, "1"))
        if active_digest is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (_ACTIVE_IMPORTED_DIGEST_KEY,))
        else:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (_ACTIVE_IMPORTED_DIGEST_KEY, active_digest))
        if active_skip_stat is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (_ACTIVE_SKIP_STAT_KEY,))
        else:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                         (_ACTIVE_SKIP_STAT_KEY, active_skip_stat))
        conn.execute("DELETE FROM meta WHERE key = ?", (_ACTIVE_IMPORTED_IDS_KEY,))


def prepare_restore_file(db_path: Path, history_file: Path | None = None,
                         ledger_file: Path | None = None, max_entries: int = 0) -> None:
    """Open, migrate and prepare a scratch copy for a restore before it replaces
    anything live: the running row is dropped and a 2.x backup's JSON is imported
    here, so a failing migration or import never swaps over the live store."""
    conn = _connect(db_path)
    try:
        _prepare_restored(conn, history_file, ledger_file, max_entries, strict=True)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)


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


def _connect(db_path: Path) -> sqlite3.Connection:
    """Open and migrate one database file on its own connection."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    try:
        # A real casefold for text search: SQLite's LIKE folds ASCII only, while
        # Spooler's users name files with Æ/Ø/Å and ß. Deterministic, so SQLite
        # may still fold it into a query where that applies.
        conn.create_function(
            "casefold", 1,
            lambda value: None if value is None else str(value).casefold(),
            deterministic=True)
        # Check a version-0 file before WAL mode, which would rewrite its header;
        # the authoritative check runs again under the write lock below.
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            _refuse_foreign_store(conn, db_path)
        mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            # WAL is unsafe on a network share. Don't refuse to start, but say
            # it once: the data directory is meant to be local disk.
            _log.warning("[Store] Journal mode is %s, not WAL: keep DATA_DIR on a local "
                         "filesystem, not a network share", mode)
        # FULL, not NORMAL: a finished print that was committed survives a power
        # cut, which is what the atomic JSON write gave us before.
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                _refuse_foreign_store(conn, db_path)
                _create_schema(conn)
            elif version < 1 or version > SCHEMA_VERSION:
                raise _schema_version_error(db_path, version)
            else:
                if version == 1:
                    _migrate_v1(conn)
                    version = 2
                if version == 2:
                    _migrate_v2(conn)
                    version = 3
                if version == 3:
                    _migrate_v3(conn)
                    version = 4
                if version == 4:
                    _migrate_v4(conn)
                    version = 5
                if version != SCHEMA_VERSION:
                    raise _schema_version_error(db_path, version)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        _lock_down(str(db_path))
        fs = network_filesystem(db_path.parent)
        if fs:
            _log.warning("[Store] DATA_DIR is on a network filesystem (%s); SQLite's WAL is unsafe "
                         "there. Keep DATA_DIR on local disk.", fs)
    except Exception:
        conn.close()
        raise
    return conn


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
    conn = _connect(db_path)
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


_QUERY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS prints_ended ON prints(ended_at)",
    "CREATE INDEX IF NOT EXISTS prints_printer_ended ON prints(printer_id, ended_at)",
    "CREATE INDEX IF NOT EXISTS prints_result ON prints(result)",
    "CREATE INDEX IF NOT EXISTS prints_material ON prints(material)",
)

_PRINTS_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS prints (
        seq        INTEGER PRIMARY KEY AUTOINCREMENT,
        id         TEXT NOT NULL UNIQUE,
        printer_id TEXT,
        state      TEXT NOT NULL DEFAULT 'finished',
        ended_at   REAL,
        result     TEXT,
        filename   TEXT,
        reference  TEXT,
        material   TEXT,
        data       TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS prints_running ON prints(printer_id, state)",
    *_QUERY_INDEXES,
    """
    CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)


def _schema_version_error(db_path: Path, version: int) -> RuntimeError:
    return RuntimeError(
        f"the data store at {db_path} has schema version {version}; "
        f"this Spooler needs {SCHEMA_VERSION}")


def _refuse_foreign_store(conn: sqlite3.Connection, db_path: Path) -> None:
    """A version-0 file may only be a brand-new store: refuse anything with schema."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN "
        "('table', 'index', 'view', 'trigger') LIMIT 1").fetchone():
        raise RuntimeError(
            f"the data store at {db_path} has schema version 0 but already contains tables; "
            "it is not a Spooler database (or a half-created file). Move it aside, or remove "
            "it if it is an empty leftover.")


def _create_schema(conn: sqlite3.Connection) -> None:
    for statement in _PRINTS_SCHEMA:
        conn.execute(statement)
    ledger_store.ensure_schema(conn)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    """Add the running-print columns to a slice-1 store."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(prints)")}
    if "printer_id" not in existing:
        conn.execute("ALTER TABLE prints ADD COLUMN printer_id TEXT")
    if "state" not in existing:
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
    ledger_store.ensure_schema(conn)


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """Add the query columns and backfill them from the stored print records."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(prints)")}
    for name, column_type in (("ended_at", "REAL"), ("result", "TEXT"), ("filename", "TEXT"),
                              ("reference", "TEXT"), ("material", "TEXT")):
        if name not in existing:
            conn.execute(f"ALTER TABLE prints ADD COLUMN {name} {column_type}")
    for seq, data in conn.execute("SELECT seq, data FROM prints").fetchall():
        try:
            entry = json.loads(data)
        except json.JSONDecodeError as e:
            _log.warning("[Store] Skipping an unreadable print row %s during migration: %s", seq, e)
            continue
        if not isinstance(entry, dict):
            continue
        conn.execute(
            "UPDATE prints SET ended_at = ?, result = ?, filename = ?, reference = ?, "
            "material = ? WHERE seq = ?", (*_project(entry), seq))
    for statement in _QUERY_INDEXES:
        conn.execute(statement)


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """Add the queue job id to the ledger (schema v4 -> v5), and backfill it.

    A deduction's history row still names the queue job, so rows whose print
    is still in the store get the direct join too. A trimmed print leaves the
    row null: the id it would have pointed at is gone.
    """
    existing = {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
    if not existing:
        raise RuntimeError("the data store has no ledger table; cannot migrate it to schema 5")
    if "job_id" not in existing:
        conn.execute("ALTER TABLE ledger ADD COLUMN job_id TEXT")
    for entry_id, data in conn.execute(
            "SELECT ledger.id, prints.data FROM ledger JOIN prints ON prints.id = ledger.history_id "
            "WHERE ledger.job_id IS NULL").fetchall():
        try:
            job_id = json.loads(data).get("queue_job_id")
        except (json.JSONDecodeError, AttributeError) as e:
            _log.warning("[Store] Skipping an unreadable print row during ledger migration: %s", e)
            continue
        if job_id:
            conn.execute("UPDATE ledger SET job_id = ? WHERE id = ?", (job_id, entry_id))
    ledger_store.ensure_job_index(conn)


def _import_id(entry: dict) -> str:
    """A deterministic id for an id-less 2.x entry. If the import flag is ever
    lost, re-importing the same file must not create a second copy."""
    stable = json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(stable.encode()).hexdigest()[:32]


def _with_id(entry: dict, *, stable: bool = False) -> dict:
    if entry.get("id"):
        return entry
    return {**entry, "id": _import_id(entry) if stable else uuid.uuid4().hex}


def _parse_legacy(raw: bytes, legacy_file: Path, what: str) -> list | None:
    """A 2.x JSON list, or None when it can't be read (retry next start)."""
    try:
        entries = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", legacy_file.name, e)
        return None
    if not isinstance(entries, list):
        _log.warning("[Store] %s is not a list of %s entries; leaving it alone",
                     legacy_file.name, what)
        return None
    return entries


def _read_legacy(legacy_file: Path, what: str) -> list | None:
    """A 2.x JSON list, or None when it can't be read (retry next start)."""
    try:
        raw = legacy_file.read_bytes()
    except FileNotFoundError:
        return []
    return _parse_legacy(raw, legacy_file, what)


def _meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


_LEGACY_MUTABLE_FIELDS = frozenset(
    {"id", "revision", "reference", "project", "note", "verdict", "snapshot"})


def _legacy_key(entry: dict) -> str:
    """The printed facts of a 2.x entry without an id; a label or verdict edit
    does not change it, while two different prints stay distinct."""
    stable = {k: v for k, v in entry.items() if k not in _LEGACY_MUTABLE_FIELDS}
    return json.dumps(stable, sort_keys=True, separators=(",", ":"), default=str)


def _stored_legacy_keys(conn: sqlite3.Connection) -> set[str]:
    keys = set()
    for (data,) in conn.execute("SELECT data FROM prints WHERE state != 'running'"):
        try:
            existing = json.loads(data)
        except json.JSONDecodeError:
            _log.warning("[Store] Skipping an unreadable print row while checking a legacy duplicate")
            continue
        if isinstance(existing, dict):
            keys.add(_legacy_key(existing))
    return keys


def _ensure_imported(conn: sqlite3.Connection, history_file: Path, max_entries: int,
                     strict: bool = False) -> int:
    """Import history.json, and re-import entries a 2.x downgrade appended.

    The first import runs once; the file is never written. A 2.x downgrade
    appends to the same file, so a later start merges only the ids the store
    does not have yet (`INSERT OR IGNORE`: the store never overwrites a print
    it already has). The file is read and hashed on open (and on restore); the
    digest skips the import when the content did not change. A stat shortcut is
    not used: a copy can preserve size, mtime and ctime, and would then hide
    the new entries. Old stores may still carry a ``history_imported_stat`` row
    from the removed shortcut; nothing reads it.

    The flag is written even when the file is missing; a file that appears
    later is imported then, because that is how a 2.x run (or a copy while
    Spooler was stopped) leaves its prints. A backup restore goes through
    ``after_restore``, which imports the restored file in the same step. A
    corrupt file is not flagged, so a fixed one is picked up on the next start.
    """
    imported_before = conn.execute(
        "SELECT 1 FROM meta WHERE key = ?", (_IMPORTED_KEY,)).fetchone() is not None
    try:
        raw = history_file.read_bytes()
    except FileNotFoundError:
        if not imported_before:
            with conn:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                             (_IMPORTED_KEY, "1"))
        return 0
    if strict:
        validate_legacy_json(history_file.name, raw)
    digest = hashlib.sha256(raw).hexdigest()
    if imported_before and _meta(conn, _IMPORTED_DIGEST_KEY) == digest:
        return 0
    entries = _parse_legacy(raw, history_file, "history")
    if entries is None:
        if strict:
            validate_legacy_json(history_file.name, raw)
        return 0
    if len(entries) > max_entries:
        _log.info("[Store] Importing the last %d of %d history entries",
                  max_entries, len(entries))
        entries = entries[-max_entries:]
    imported = 0
    legacy_keys: set[str] | None = None
    with conn:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            had_id = bool(entry.get("id"))
            entry = _with_id(entry, stable=True)
            if not had_id:
                if legacy_keys is None:
                    legacy_keys = _stored_legacy_keys(conn)
                key = _legacy_key(entry)
                if key in legacy_keys:
                    continue
                legacy_keys.add(key)
            cur = conn.execute(
                "INSERT OR IGNORE INTO prints(id, printer_id, state, ended_at, result, "
                "filename, reference, material, data) "
                "VALUES (?, ?, 'finished', ?, ?, ?, ?, ?, ?)",
                (entry["id"], entry.get("printer_id"), *_project(entry), json.dumps(entry)),
            )
            imported += cur.rowcount
        if max_entries > 0:
            rows = conn.execute(
                "SELECT seq, data FROM prints WHERE state != 'running'").fetchall()
            overflow = len(rows) - max_entries
            if overflow > 0:
                # Oldest print time first, not seq: a re-imported row gets a new
                # seq, so seq would keep a stale old print and drop a newer one.
                def _ended_at(row) -> float:
                    try:
                        value = json.loads(row[1]).get("timestamp")
                        return datetime.fromisoformat(str(value)).timestamp() if value else 0
                    except (TypeError, ValueError, json.JSONDecodeError):
                        return 0

                drop = sorted(rows, key=lambda row: (_ended_at(row), row[0]))[:overflow]
                conn.executemany("DELETE FROM prints WHERE seq = ?",
                                 [(row[0],) for row in drop])
        for key, value in ((_IMPORTED_KEY, "1"), (_IMPORTED_DIGEST_KEY, digest)):
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
    if imported:
        _log.info("[Store] Imported %d history entr%s from %s",
                  imported, "y" if imported == 1 else "ies", history_file.name)
    return imported


def _read_active_bytes(path: Path) -> tuple[bytes | None, bool]:
    """(bytes, readable): missing is (None, True); an unreadable file logs and
    returns (None, False) so it is retried instead of aborting startup."""
    try:
        return path.read_bytes(), True
    except FileNotFoundError:
        return None, True
    except OSError as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", path.name, e)
        return None, False


def _parse_active_file(raw: bytes, path: Path) -> dict | None:
    """2.x's active_prints.json: {printer_id: accounting}, or None when it
    can't be read (retry next start)."""
    try:
        entries = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        _log.warning("[Store] Could not read %s (%s); leaving it alone", path.name, e)
        return None
    if not isinstance(entries, dict):
        _log.warning("[Store] %s is not a {printer: accounting} object; leaving it alone", path.name)
        return None
    return entries


def validate_legacy_json(name: str, raw: bytes) -> None:
    """The one validator for a 2.x JSON list in a backup (history/ledger)."""
    try:
        entries = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{name} is not valid JSON: {e}") from e
    if not isinstance(entries, list):
        raise ValueError(f"{name} is not a list of entries.")


def _ensure_ledger_imported(conn: sqlite3.Connection, ledger_file: Path,
                            strict: bool = False) -> int:
    """Import spoolman_ledger.json once and leave it alone.

    Unlike history.json, ledger rows are never re-imported: a downgrade writes
    to this file too and would need reconciling by hand, which the README says.
    """
    if strict:
        try:
            validate_legacy_json(ledger_file.name, ledger_file.read_bytes())
        except FileNotFoundError:
            pass
    if conn.execute("SELECT 1 FROM meta WHERE key = ?", (_LEDGER_IMPORTED_KEY,)).fetchone():
        return 0
    entries = _read_legacy(ledger_file, "ledger")
    if entries is None:
        if strict:
            validate_legacy_json(ledger_file.name, ledger_file.read_bytes())
        return 0
    imported = 0
    with conn:
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id") or not entry.get("history_id"):
                continue
            if not entry.get("status"):
                continue
            cur = ledger_store.insert(conn, entry)
            imported += cur.rowcount
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     (_LEDGER_IMPORTED_KEY, "1"))
    if imported:
        _log.info("[Store] Imported %d ledger entr%s from %s",
                  imported, "y" if imported == 1 else "ies", ledger_file.name)
    return imported


def _decode_history(rows) -> list:
    decoded = []
    for (data,) in rows:
        try:
            decoded.append(json.loads(data))
        except json.JSONDecodeError:
            _log.warning("[Store] Skipping an unreadable print row")
    return decoded


def _decode_row(row) -> dict | None:
    if row is None:
        return None
    try:
        data = json.loads(row[0])
    except json.JSONDecodeError:
        _log.warning("[Store] Skipping an unreadable running print row")
        return None
    return data if isinstance(data, dict) else None
