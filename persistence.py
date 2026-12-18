"""
File-backed persistence: printers list, print history, filament utilities.
"""

import json
import logging
import re
import math
import os
import tempfile
import threading
import time
from pathlib import Path

import store

DATA_DIR      = Path(os.getenv("DATA_DIR", Path(__file__).parent))
DATA_DIR.mkdir(parents=True, exist_ok=True)
PRINTERS_FILE = DATA_DIR / "printers.json"
HISTORY_FILE  = DATA_DIR / "history.json"
LEDGER_FILE   = DATA_DIR / "spoolman_ledger.json"
ACTIVE_FILE   = DATA_DIR / "active_prints.json"
STORE_FILE    = DATA_DIR / "spooler.db"
TRAY_MAP_FILE = DATA_DIR / "tray_map.json"
RAW_DIR       = DATA_DIR / "raw"

# The version, and what the footer's "what's new" shows. At the repo root so release
# tooling and either frontend read the same file.
CHANGELOG_FILE = Path(__file__).parent / "changelog.json"


def current_version() -> str:
    """The running version: changelog.json's first entry, or SPOOLER_VERSION when set.

    beta.yml builds a test image with SPOOLER_VERSION (2.5.0+beta.<sha>) so it does not
    pass for the release (#293). A release image leaves it empty.
    """
    marker = os.getenv("SPOOLER_VERSION", "").strip()
    if marker:
        return marker
    try:
        entries = json.loads(CHANGELOG_FILE.read_text())
        return entries[0]["version"]
    except Exception:
        return "unknown"


def version_channel() -> str | None:
    """The channel of a beta/dev test image ("beta" or "dev"), else None.

    beta.yml sets SPOOLER_VERSION=<changelog version>+<channel>.<short sha>.
    A release image leaves SPOOLER_VERSION unset, so this is None there.
    """
    marker = os.getenv("SPOOLER_VERSION", "").strip()
    if not marker:
        return None
    _, sep, meta = marker.partition("+")
    if not sep:
        return None
    channel, dot, _ = meta.partition(".")
    if not dot or channel not in ("beta", "dev"):
        return None
    return channel

# Set SPOOLER_DEBUG_RAW=1 to dump every raw printer message to RAW_DIR, one
# newline-delimited JSON file per printer. Used to collect real fixtures from
# a printer owner's hardware for tests/fixtures/ — never enabled by default,
# since messages may contain serial numbers or access codes.
DEBUG_RAW = os.getenv("SPOOLER_DEBUG_RAW", "").lower() in ("1", "true", "yes")
_RAW_LOCK = threading.Lock()


def dump_raw_message(printer_id: str, source: str, raw) -> None:
    """Append one raw printer message to RAW_DIR/<printer_id>.ndjson.

    No-op unless SPOOLER_DEBUG_RAW is set. Best-effort: never raises, so a
    debug-dump failure can't take down the printer connection it's attached to.
    """
    if not DEBUG_RAW:
        return
    try:
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        line = json.dumps({"ts": time.time(), "source": source, "raw": text})
        path = RAW_DIR / f"{printer_id}.ndjson"
        with _RAW_LOCK, open(path, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass

FILAMENT_DENSITY    = 1.24   # g/cm³ for 1.75 mm PLA (default)
FILAMENT_RADIUS_CM  = 0.175 / 2  # 1.75 mm → cm

HISTORY_MAX_ENTRIES = 1000

# One lock per data file, so concurrent writers (printer tasks finishing around
# the same time, browser commands triggering saves) serialize instead of
# racing on the same temp file or interleaving a read-modify-write cycle.
# Locks are fixed module-level objects (not a dynamically-keyed dict) since
# the set of files is fixed and known up front — avoids any question of two
# threads momentarily creating two different Lock instances for the same key.
_PRINTERS_LOCK = threading.Lock()
_HISTORY_LOCK  = threading.Lock()
_TRAY_MAP_LOCK = threading.Lock()


def filament_mm_to_grams(mm: float, density: float = FILAMENT_DENSITY) -> float:
    vol_cm3 = math.pi * FILAMENT_RADIUS_CM ** 2 * (mm / 10)
    return round(vol_cm3 * density, 1)


log = logging.getLogger(__name__)


def _atomic_write(path: Path, text: "str | bytes", mode: int | None = None) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if isinstance(text, (bytes, bytearray)) else "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
        if mode is not None:
            os.chmod(path, mode)
        log.debug("[Persistence] %s (%d bytes)", path.name,
                  len(text.encode() if isinstance(text, str) else text))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_printers(printers: dict) -> None:
    data = [
        {
            "id":           p.id,
            "ip":           p.ip,
            "name":         p.name,
            "printer_type": p.printer_type,
            "access_code":  p.access_code,
            "auto_light":   bool(getattr(p, "auto_light", False)),
        }
        for p in printers.values()
    ]
    with _PRINTERS_LOCK:
        _atomic_write(PRINTERS_FILE, json.dumps(data, indent=2), mode=0o600)  # contains access_code


def load_printers() -> list:
    if not PRINTERS_FILE.exists():
        return []
    try:
        return json.loads(PRINTERS_FILE.read_text())
    except Exception:
        return []


_cached_store: store.Store | None = None
_cached_store_key: tuple | None = None


def get_store() -> store.Store:
    """The Store for the current data paths.

    Cached per (paths, cap) so one process/test keeps one open step; the tests
    patch these module constants, which builds a fresh object for the next test.
    """
    global _cached_store, _cached_store_key
    key = (STORE_FILE, HISTORY_FILE, LEDGER_FILE, ACTIVE_FILE, HISTORY_MAX_ENTRIES)
    if _cached_store is None or _cached_store_key != key:
        _cached_store = store.Store(*key)
        _cached_store_key = key
    return _cached_store


def open_store() -> None:
    """Startup step: create/migrate the schema and run the one-time imports."""
    get_store().open()


def load_history(printer_ids: set[str] | None = None) -> list:
    """The finished prints, oldest first, from the SQLite store."""
    return get_store().load_history(printer_ids)


def history_printer_ids() -> set:
    """The printer ids that appear in finished history (for visibility)."""
    return get_store().history_printer_ids()


def recent_history(limit: int) -> list:
    """The newest `limit` finished prints, newest first."""
    return get_store().recent_history(limit)


def get_history_entry(entry_id: str) -> dict | None:
    """One finished print by id, or None."""
    return get_store().get_history_entry(entry_id)


def query_history(**filters) -> list:
    """Finished prints matching the store's query filters (see Store.query)."""
    return get_store().query(**filters)


def query_history_page(**filters) -> tuple[list, int]:
    """One page of query_history and the total matches (see Store.query_page)."""
    return get_store().query_page(**filters)


def load_tray_map() -> dict:
    try:
        return json.loads(TRAY_MAP_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_tray_map(tray_map: dict) -> None:
    with _TRAY_MAP_LOCK:
        _atomic_write(TRAY_MAP_FILE, json.dumps(tray_map, indent=2))


def append_history(entry: dict, ledger_entries: list | None = None) -> None:
    # The store trims to HISTORY_MAX_ENTRIES in the same transaction and hands
    # back what fell off, so their pictures can go with them. Ledger entries
    # ride in that transaction too: a print never lands without its deduction.
    with _HISTORY_LOCK:
        dropped = get_store().append_history(entry, ledger_entries)
    delete_snapshots([e.get("id") for e in dropped if e.get("snapshot")])


def attach_deductions(print_id: str, spools: list, ledger_entries: list) -> bool:
    """Attach a print's spools and write its deductions in one transaction.
    False if the history entry is gone; the deductions are still written."""
    with _HISTORY_LOCK:
        return get_store().attach_deductions(print_id, spools, ledger_entries)


def update_history_entry(entry_id: str, fields: dict) -> bool:
    """Merge `fields` into the history entry with this id. False if it's gone
    (e.g. trimmed in the meantime)."""
    with _HISTORY_LOCK:
        return get_store().update_history_entry(entry_id, fields)


def labels_repaired() -> bool:
    """Whether the one-time print label repair (#240 step 3) completed a pass."""
    return get_store().labels_repaired()


def mark_labels_repaired() -> None:
    """Record that the label repair reached the end, so it does not run again."""
    get_store().mark_labels_repaired()


def backup_store(dest_path: Path) -> None:
    """A consistent copy of the store, for a step that rewrites history in place.

    VACUUM INTO, like a backup: one clean file with no WAL beside it, taken
    under the store lock so no write slips in between. Refuses an existing
    target (SQLite's rule); raises if the copy cannot be made."""
    store.backup_to(get_store().db_path, dest_path)


# ── the running print ───────────────────────────────────────────────────────

def save_running(printer_id: str, data: dict) -> None:
    get_store().save_running(printer_id, data)


def load_running(printer_id: str) -> dict | None:
    return get_store().load_running(printer_id)


def load_running_by_id(print_id: str) -> tuple[str, dict] | None:
    return get_store().load_running_by_id(print_id)


def clear_running(printer_id: str, print_id: str) -> None:
    get_store().clear_running(printer_id, print_id)


def import_active() -> int:
    """One-time 2.x upgrade step: copy active_prints.json into running rows."""
    return get_store().import_active()


# ── the filament ledger ─────────────────────────────────────────────────────

def add_ledger_entry(entry: dict) -> bool:
    return get_store().add_ledger_entry(entry)


def save_ledger_entry(entry: dict) -> None:
    get_store().save_ledger_entry(entry)


def replace_ledger_entry(old: dict, new: dict) -> None:
    get_store().replace_ledger_entry(old, new)


def get_ledger_entry(entry_id: str) -> dict | None:
    return get_store().get_ledger(entry_id)


def all_ledger_entries() -> list:
    return get_store().all_ledger()


def ledger_for_job(job_id: str) -> list:
    return get_store().ledger_for_job(job_id)


def due_ledger_entries(now: float) -> list:
    return get_store().due_ledger(now)


def delete_ledger_entries(entry_ids: list) -> int:
    return get_store().delete_ledger_entries(entry_ids)


# ── Print snapshots (one picture per finished print, T13) ────────────────────

_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{32}$")


def snapshot_dir() -> Path:
    return DATA_DIR / "snapshots"


def snapshot_path(entry_id: str) -> Path | None:
    """Where this entry's picture lives, or None if the id isn't a plain
    32-hex history id (never lets a request name an arbitrary path)."""
    if not isinstance(entry_id, str) or not _SNAPSHOT_ID.match(entry_id):
        return None
    return snapshot_dir() / f"{entry_id}.jpg"


def save_snapshot(entry_id: str, jpeg: bytes) -> bool:
    path = snapshot_path(entry_id)
    if path is None or not jpeg:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, jpeg)
    return True


def delete_snapshots(entry_ids) -> None:
    for entry_id in entry_ids:
        path = snapshot_path(entry_id) if entry_id else None
        if path is not None:
            path.unlink(missing_ok=True)


def cleanup_orphan_snapshots() -> int:
    """Remove pictures whose history entry no longer exists (startup)."""
    folder = snapshot_dir()
    if not folder.is_dir():
        return 0
    keep = {e.get("id") for e in load_history()}
    removed = 0
    for f in folder.iterdir():
        if f.suffix == ".jpg" and f.stem not in keep:
            f.unlink(missing_ok=True)
            removed += 1
        elif f.suffix != ".jpg":
            f.unlink(missing_ok=True)   # leftover temp files
            removed += 1
    return removed


def migrate_history_ids() -> None:
    """One-time startup migration: backfill a uuid4 "id" on any history entry
    that predates it. The JSON import already does this for history.json, so on
    a normal start this only catches a hand-edited store and is a no-op.

    The old mechanism rewrote history.json under _HISTORY_LOCK; now the store
    owns the rows and serializes them itself. Kept as a named startup step so
    the call order in server.py stays readable.
    """
    with _HISTORY_LOCK:
        get_store().backfill_ids()
