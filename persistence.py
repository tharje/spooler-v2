"""
File-backed persistence: printers list, print history, filament utilities.
"""

import contextlib
import fcntl
import json
import logging
import re
import math
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

DATA_DIR      = Path(os.getenv("DATA_DIR", Path(__file__).parent))
DATA_DIR.mkdir(parents=True, exist_ok=True)
PRINTERS_FILE = DATA_DIR / "printers.json"
HISTORY_FILE  = DATA_DIR / "history.json"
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
_instance_lock_fd: int | None = None


@contextlib.contextmanager
def file_lock(path: Path):
    """Exclusive cross-process lock for one data file (threads too).

    The lock is taken on a sibling `.lock` file, released automatically if the
    process dies. Every read-modify-write of a shared JSON file uses it so two
    Spooler processes sharing DATA_DIR cannot overwrite or double-send each
    other's records.
    """
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def instance_lock_path() -> Path:
    return DATA_DIR / ".spooler.lock"


def try_acquire_instance_lock() -> bool:
    """Take the one-instance lock for this DATA_DIR, without waiting. The
    descriptor stays open for the process lifetime, so the kernel releases it
    if the process crashes."""
    global _instance_lock_fd
    if _instance_lock_fd is not None:
        return True
    path = instance_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    _instance_lock_fd = fd
    return True


def acquire_instance_lock(on_wait=None) -> None:
    """Wait until this process owns DATA_DIR's instance lock. A rolling
    deployment's new process waits here while the old one shuts down, then
    takes over before touching printers or files."""
    waited = False
    while True:
        if try_acquire_instance_lock():
            return
        if not waited and on_wait is not None:
            on_wait()
        waited = True
        time.sleep(0.2)


def release_instance_lock() -> None:
    global _instance_lock_fd
    fd, _instance_lock_fd = _instance_lock_fd, None
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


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


def load_history() -> list:
    if not HISTORY_FILE.exists():
        return []
    try:
        return json.loads(HISTORY_FILE.read_text())
    except Exception:
        return []


def get_history_entry(entry_id: str) -> dict | None:
    """One history entry by id, or None. The JSON file has no index, so this
    reads the file once; the 3.x store makes it a single row read."""
    return next((e for e in load_history() if e.get("id") == entry_id), None)


def load_tray_map() -> dict:
    try:
        return json.loads(TRAY_MAP_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_tray_map(tray_map: dict) -> None:
    with _TRAY_MAP_LOCK:
        _atomic_write(TRAY_MAP_FILE, json.dumps(tray_map, indent=2))


def append_history(entry: dict) -> None:
    dropped = []
    with _HISTORY_LOCK, file_lock(HISTORY_FILE):
        history = load_history()
        # A retried write (restart/crash, overlapping process) for the same
        # print id must not append a second history row.
        if entry.get("id") and any(e.get("id") == entry["id"] for e in history):
            return
        history.append(entry)
        if len(history) > HISTORY_MAX_ENTRIES:
            dropped = history[:-HISTORY_MAX_ENTRIES]
            history = history[-HISTORY_MAX_ENTRIES:]
        _atomic_write(HISTORY_FILE, json.dumps(history, indent=2))
    # The pictures of entries that just fell off the end go with them, so
    # snapshots/ can't grow past what the history itself holds.
    delete_snapshots([e.get("id") for e in dropped if e.get("snapshot")])


def update_history_entry(entry_id: str, fields: dict) -> bool:
    """Merge `fields` into the history entry with this id. False if it's gone
    (e.g. trimmed in the meantime)."""
    with _HISTORY_LOCK, file_lock(HISTORY_FILE):
        history = load_history()
        for e in history:
            if e.get("id") == entry_id:
                e.update(fields)
                _atomic_write(HISTORY_FILE, json.dumps(history, indent=2))
                return True
    return False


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
    that predates it (added alongside end_state/stop_reason/etc.). Safe to
    call on every startup — a no-op once every entry already has one.

    The read and the write happen under one hold of _HISTORY_LOCK so no
    append can slip in between them and be overwritten. load_history() does
    not take the lock itself, so calling it while holding it is fine; just
    don't call this from code that already holds _HISTORY_LOCK (the lock isn't
    reentrant).
    """
    with _HISTORY_LOCK, file_lock(HISTORY_FILE):
        history = load_history()
        changed = False
        for entry in history:
            if "id" not in entry:
                entry["id"] = uuid.uuid4().hex
                changed = True
        if changed:
            _atomic_write(HISTORY_FILE, json.dumps(history, indent=2))
