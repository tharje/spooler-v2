"""
Backup and restore: zip up what Spooler keeps in DATA_DIR, validate and
restore from a previously-created zip.

Three lists decide what goes in, and tests/test_backup.py checks that every
file the code writes in DATA_DIR is on one of them:

- BACKUP_FILES: always in a backup (settings, history, users, the queue's
  job list ...). Small JSON files.
- OPTIONAL_FILES: only when asked for (include_files): the queue's g-code
  files and previews, the files sent with print requests, the pictures of
  finished prints. They can be large.
- BACKUP_EXCLUDED: written in DATA_DIR on purpose without being backed up,
  each with the reason.

Only names that match these lists are ever read from or written into
DATA_DIR -- this is also what makes restore safe against zip-slip: a zip
member's own path is only used after it has matched an exact name or one of
the strict patterns below (fixed folder, hex id, plain file name).
"""

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from typing import Any
import threading
import time
import zipfile
from pathlib import Path

import config
from features import is_enabled
import persistence
import store
from persistence import DATA_DIR, current_version

log = logging.getLogger(__name__)

BACKUP_DIR = DATA_DIR / "backups"


def ensure_backup_dir() -> None:
    """Create backups/ private and tighten an existing one to 0700: backups
    can carry credentials and history, and every transient copy inside must
    stay inaccessible to other local users even for a moment."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(BACKUP_DIR, 0o700)

# Plugin data layout (#144 §7). Kept here as plain names so backup.py does not
# import the plugin host/data modules (prints imports backup, the host imports
# prints: importing plugins here would close a cycle).
PLUGIN_DATA_DIRNAME = "plugin-data"
PLUGIN_INSTANCE_KEY = "instance.key"
PLUGIN_FILES_DIR = "files"
PLUGIN_MAX_FILES_BYTES = 50 * 1024 * 1024

# The SQLite store is a binary file and is snapshotted with VACUUM INTO instead
# of copied as-is (a live WAL file is not a consistent copy).
STORE_NAME = "spooler.db"

# Every file backup.py will ever read from or write into DATA_DIR. Files that
# don't exist (e.g. vapid_keys.json when pywebpush isn't installed) are
# silently skipped when creating a backup, and silently left untouched on
# restore if the backup doesn't contain them either.
BACKUP_FILES = [
    "printers.json",
    "history.json",
    STORE_NAME,                   # 3.x history + ledger; a VACUUM INTO snapshot, below
    "tray_map.json",
    "notification_settings.json",
    "push_subscriptions.json",
    "notification_prefs.json",
    "notification_channels.json",
    "notification_plugins.json",  # plugin notification consent (#144 §8)
    "vapid_keys.json",
    "auth.json",
    "api_tokens.json",
    "spoolman_ledger.json",
    "service_log.json",
    "users.json",                 # users and roles
    "features.json",              # which features are on
    "integrations.json",          # MQTT, Spoolman address, backup interval ... (config.py)
    "buttons.json",               # webhook buttons
    "control_log.json",           # advanced-control command log
    "firmware_seen.json",         # firmware versions seen per printer
    "gcode_meta.json",            # what the slicer wrote in files sent from Spooler (filament estimates)
    "queue/queue.json",           # the print queue: jobs, projects, notes, priorities, due dates, references
    "requests/requests.json",     # print requests
    "instance.key",               # plugin-secret key (omitted by "Include plugin secrets")
]

# Large content, only in a backup made with include_files: (pattern, what it is).
# Each pattern pins the folder, the id and a plain file name, so a member name
# from a zip can be turned into a path only once it has matched one.
OPTIONAL_FILES = [
    (re.compile(r"queue/[0-9a-f]{32}\.gcode"), "the queue's g-code files"),
    (re.compile(r"queue/[0-9a-f]{32}\.thumb\.(?:png|jpg)"), "the queue's preview pictures"),
    (re.compile(r"requests/[0-9a-f]{32}/[\w.\- ()]{1,120}"), "files sent with print requests"),
    (re.compile(r"snapshots/[0-9a-f]{32}\.jpg"), "pictures of finished prints"),
]

# Written in DATA_DIR on purpose without being backed up. A name ending in /
# is a folder; * matches any part of a name.
BACKUP_EXCLUDED = {
    "raw/": "debug captures: purely diagnostic, can hold serials and access codes",
    "forensics/": "evidence capture sessions: local-only, raw frames can hold printer identifiers",
    "cert.pem": "TLS certificate, made again automatically when missing",
    "key.pem": "TLS key, made again automatically when missing",
    "backups/": "the backups themselves",
    "uploads/": "files on their way to a printer or the queue",
    "active_prints.json": "running total of a print in progress; restored onto another print it would be wrong",
    "planned_starts.json": "a print planned to start later; restored, it would start a print on a plate nobody confirmed clear",
    "update_check.json": "cache of the newest release seen",
    ".last_version": "marker for the backup taken before an upgrade",
    ".last_daily_backup": "marker for the daily backup",
    "cc2_serial_*.txt": "a CC2's serial number, asked from the printer again when missing",
    "plugins/": "installed plugin code, put there by hand; reinstall it after a restore "
                "(plugin-data/ and instance.key are backed up)",
}


def _optional_match(name: str) -> bool:
    if not isinstance(name, str) or "\\" in name or "/." in name or name.startswith(("/", ".")):
        return False
    return any(p.fullmatch(name) for p, _ in OPTIONAL_FILES)


def _optional_present() -> list:
    """The optional files there are now, as names relative to DATA_DIR."""
    found = []
    for folder in ("queue", "requests", "snapshots"):
        base = DATA_DIR / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                name = path.relative_to(DATA_DIR).as_posix()
                if _optional_match(name):
                    found.append(name)
    return found


_PLUGIN_ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,38}[a-z0-9])")


def _plugin_data_name(name) -> bool:
    """A member under plugin-data/<id>/ (settings/secrets/storage or files/...)."""
    if not isinstance(name, str) or "\\" in name or "\x00" in name:
        return False
    parts = name.split("/")
    if len(parts) < 3 or parts[0] != "plugin-data" or not _PLUGIN_ID_RE.fullmatch(parts[1]):
        return False
    if len(parts) == 3:
        return parts[2] in ("settings.json", "secrets.json", "storage.json")
    if parts[2] != "files" or len(parts) < 4:
        return False
    return all(part not in ("", ".", "..") for part in parts[3:])


def _known(name) -> bool:
    return (name in BACKUP_FILES or _optional_match(name)
            or name == PLUGIN_INSTANCE_KEY or _plugin_data_name(name))


def _plugin_data_present() -> list[str]:
    """Every file under DATA_DIR/plugin-data with a safe backup member name."""
    root = DATA_DIR / PLUGIN_DATA_DIRNAME
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        name = path.relative_to(DATA_DIR).as_posix()
        if _plugin_data_name(name):
            found.append(name)
    return found


def _plugin_files_total(plugin_id: str) -> int:
    root = DATA_DIR / PLUGIN_DATA_DIRNAME / plugin_id / PLUGIN_FILES_DIR
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except FileNotFoundError:
            continue
        except OSError as e:
            raise RuntimeError(f"Cannot measure plugin {plugin_id!r} files/: {e}") from e
    return total

# Fields inside specific files to redact when a backup is created without
# secrets. Printer access codes are the only credential-shaped data in the
# files above today (auth.json/vapid_keys.json are this instance's own
# identity, not third-party integration credentials, so they're always
# included in full -- see the module docstring in the project's roadmap notes
# for the reasoning).
_SECRET_FIELDS = {"printers.json": ("access_code",)}

MANIFEST_NAME = "manifest.json"

_backup_lock = threading.RLock()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _redact(filename: str, raw: bytes) -> bytes:
    fields = _SECRET_FIELDS.get(filename)
    if not fields:
        return raw
    try:
        data = json.loads(raw)
    except Exception:
        return raw
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict):
                for f in fields:
                    if f in entry:
                        entry[f] = ""
    return json.dumps(data, indent=2).encode()


def _store_snapshot(dest_dir: Path) -> Path | None:
    """A consistent copy of the store beside the zip, or None when it doesn't
    exist yet (a 2.x install before its first 3.x start).

    VACUUM INTO creates its target itself; it lives in a private 0700 folder
    and is chmodded to 0600 immediately, so the copy is never readable by
    another local user. The caller removes its parent folder after reading."""
    db = DATA_DIR / STORE_NAME
    if not db.exists():
        return None
    private = Path(tempfile.mkdtemp(dir=dest_dir, prefix=".backup-db."))
    path = private / "store.db"
    try:
        store.backup_to(db, path)
        os.chmod(path, 0o600)
    except Exception:
        shutil.rmtree(private, ignore_errors=True)
        raise
    return path


def create_backup_zip(dest_path: Path, include_secrets: bool = False, include_files: bool = False,
                      include_plugin_secrets: bool = True, version: str | None = None) -> dict:
    """Write a backup zip to dest_path. Returns the manifest dict written.

    ``version`` stamps the manifest's ``spooler_version``; it defaults to the
    running version. A pre-upgrade backup passes the version it protects, so
    the old image can restore it as well as the new one.

    Streamed to disk via a temp file and zipfile's own chunked I/O rather
    than building the archive in memory, as include_files can add large
    files (g-code, pictures). Those are written from disk as they are.

    ``include_plugin_secrets=False`` leaves out ``instance.key`` so the
    encrypted plugin secrets cannot be decrypted after a restore; every one
    then has to be entered again. ``plugin-data/<id>/files`` is included in
    every backup, capped at 50 MiB per plugin: an over-cap folder is left out
    of the zip (with a manifest ``skipped`` note and a warning) so one plugin
    cannot stop automatic backups or a restore.

    Every way a backup is made (manual download, automatic, pre-restore)
    takes the same lock, so a download can't mix a pre-restore database with
    post-restore files. The lock is reentrant for the callers that hold it
    across their own backup and replace steps.
    """
    with _backup_lock:
        return _create_backup_zip(dest_path, include_secrets, include_files, include_plugin_secrets, version)


def _create_backup_zip(dest_path: Path, include_secrets: bool, include_files: bool,
                       include_plugin_secrets: bool, version: str | None = None) -> dict:
    manifest: dict[str, Any] = {
        "spooler_version": version or current_version(),
        "created_at":      time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "includes_secrets": include_secrets,
        "includes_plugin_secrets": include_plugin_secrets,
        "includes_files": include_files,
        "files": [],
        "skipped": [],
    }
    tmp_fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".backup.", suffix=".zip.tmp")
    os.close(tmp_fd)
    try:
        with zipfile.ZipFile(tmp_name, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in BACKUP_FILES:
                if name == PLUGIN_INSTANCE_KEY and not include_plugin_secrets:
                    continue
                if name == STORE_NAME:
                    snapshot = _store_snapshot(dest_path.parent)
                    if snapshot is None:
                        continue
                    try:
                        raw = snapshot.read_bytes()
                    finally:
                        shutil.rmtree(snapshot.parent, ignore_errors=True)
                    zf.writestr(name, raw)
                    manifest["files"].append({"name": name, "sha256": _sha256(raw)})
                    continue
                path = DATA_DIR / name
                if not path.exists():
                    continue
                raw = path.read_bytes()
                if not include_secrets and name != PLUGIN_INSTANCE_KEY:
                    raw = _redact(name, raw)
                zf.writestr(name, raw)
                manifest["files"].append({"name": name, "sha256": _sha256(raw)})
            plugin_names = _plugin_data_present()
            over_cap: set[str] = set()
            for plugin_id in sorted({name.split("/")[1] for name in plugin_names}):
                if _plugin_files_total(plugin_id) > PLUGIN_MAX_FILES_BYTES:
                    over_cap.add(plugin_id)
                    if PLUGIN_MAX_FILES_BYTES % (1024 * 1024) == 0:
                        limit = f"{PLUGIN_MAX_FILES_BYTES // (1024 * 1024)} MiB"
                    else:
                        limit = f"{PLUGIN_MAX_FILES_BYTES} bytes"
                    reason = f"over {limit}"
                    skipped_name = f"{PLUGIN_DATA_DIRNAME}/{plugin_id}/{PLUGIN_FILES_DIR}/"
                    manifest["skipped"].append({"name": skipped_name, "reason": reason})
                    log.warning("[Backup] Skipped plugin %s files/: %s", plugin_id, reason)
            for name in plugin_names:
                plugin_id = name.split("/")[1]
                if plugin_id in over_cap and name.split("/")[2:3] == [PLUGIN_FILES_DIR]:
                    continue
                path = DATA_DIR / name
                h = hashlib.sha256()
                with open(path, "rb") as src, zf.open(name, "w", force_zip64=True) as dst:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                        dst.write(chunk)
                manifest["files"].append({"name": name, "sha256": h.hexdigest()})
            if include_files:
                for name in _optional_present():
                    path = DATA_DIR / name
                    h = hashlib.sha256()
                    with open(path, "rb") as src, zf.open(name, "w", force_zip64=True) as dst:
                        for chunk in iter(lambda: src.read(1 << 20), b""):
                            h.update(chunk)
                            dst.write(chunk)
                    manifest["files"].append({"name": name, "sha256": h.hexdigest()})
            zf.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
        os.replace(tmp_name, dest_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return manifest


class RestoreError(Exception):
    pass


def _parse_version(v: str) -> tuple:
    """"2.3.0-beta" and "2.5.0+beta.<sha>" parse as (2, 3, 0) and (2, 5, 0); a suffix is ignored."""
    try:
        return tuple(int(p) for p in re.split(r"[-+]", v)[0].split("."))
    except Exception:
        return (0,)


def validate_backup_zip(zip_path: Path) -> dict:
    """Validate a backup zip without writing anything. Returns the manifest
    dict on success, raises RestoreError with a human-readable reason otherwise.
    """
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile:
        raise RestoreError("Not a valid zip file.")

    with zf:
        names = set(zf.namelist())
        if MANIFEST_NAME not in names:
            raise RestoreError("Missing manifest.json -- not a Spooler backup.")
        try:
            manifest = json.loads(zf.read(MANIFEST_NAME))
        except Exception:
            raise RestoreError("manifest.json is not valid JSON.")

        backup_version = manifest.get("spooler_version", "")
        if _parse_version(backup_version) > _parse_version(current_version()):
            raise RestoreError(
                f"This backup is from a newer Spooler version ({backup_version}) "
                f"than is currently running ({current_version()}). Update Spooler first."
            )

        declared = manifest.get("files")
        if not isinstance(declared, list):
            raise RestoreError("manifest.json is missing its file list.")

        # Allowlist in both directions: every declared file must be one we
        # recognise, and every actual zip member (besides the manifest
        # itself) must have been declared -- an unexpected extra member is
        # treated as suspicious rather than silently ignored. Zip member
        # names are never used as filesystem paths; only as lookup keys
        # against BACKUP_FILES, so directory-traversal names (e.g.
        # "../../etc/cron.d/x") can't escape DATA_DIR regardless.
        declared_names = set()
        for entry in declared:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not _known(name):
                raise RestoreError(f"Unrecognised file in backup: {name!r}")
            declared_names.add(name)

        extra = names - declared_names - {MANIFEST_NAME}
        if extra:
            raise RestoreError(f"Unexpected extra content in backup: {sorted(extra)}")

        for entry in declared:
            name = entry["name"]
            if name not in names:
                raise RestoreError(f"Backup is missing declared file: {name}")
            h = hashlib.sha256()
            with zf.open(name) as member:
                for chunk in iter(lambda: member.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != entry.get("sha256"):
                raise RestoreError(f"Checksum mismatch for {name} -- backup may be corrupt.")

    return manifest


def _sensitive_name(name: str) -> bool:
    """Files whose restored copy must stay owner-only: this instance's own
    credentials/identity (auth hash, printer access codes, VAPID private key,
    plugin settings/secrets/instance key)."""
    return (name in BACKUP_FILES or name == PLUGIN_INSTANCE_KEY
            or (bool(_plugin_data_name(name)) and name.split("/")[2:3] != ["files"]))


def _stage_members(zf: zipfile.ZipFile, manifest: dict, stage: Path) -> dict[str, Path]:
    """Copy every zip member to its own file inside the private staging folder."""
    staged: dict[str, Path] = {}
    for entry in manifest["files"]:
        name = entry["name"]
        dest = stage / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o600 if _sensitive_name(name) else 0o644
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb") as out, zf.open(name) as src:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                out.write(chunk)
        os.chmod(dest, mode)
        staged[name] = dest
    return staged


def _spooler_json(name: str) -> bool:
    """A JSON file Spooler itself reads/writes, not an opaque uploaded or
    plugin file that merely happens to end in .json."""
    if name in BACKUP_FILES:
        return name.endswith(".json")
    return bool(_plugin_data_name(name)) and name.split("/")[2:3] in (
        ["settings.json"], ["secrets.json"], ["storage.json"])


def _validate_staged_json(staged: dict[str, Path]) -> None:
    """Refuse a backup carrying unreadable Spooler JSON before anything live changes."""
    for name, path in staged.items():
        if not _spooler_json(name):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise RestoreError(f"{name} could not be read: {e}") from e
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise RestoreError(f"{name} is not valid JSON: {e}") from e
        if name in ("history.json", "spoolman_ledger.json") and not isinstance(data, list):
            raise RestoreError(f"{name} is not a list of entries.")


def _move_aside(dest: Path, rollback_dir: Path, name: str) -> Path | None:
    if not (dest.exists() or dest.is_symlink()):
        return None
    old = rollback_dir / name
    old.parent.mkdir(parents=True, exist_ok=True)
    os.replace(dest, old)
    return old


def _undo_restore(swaps: list[tuple[Path, Path | None]],
                  removals: list[tuple[Path, Path]]) -> list[str]:
    """Put every live file moved during the swap back, newest change first.
    Returns what could not be rolled back (empty on success)."""
    failures: list[str] = []
    for dest, old in reversed(swaps):
        try:
            dest.unlink(missing_ok=True)
            if old is not None:
                os.replace(old, dest)
        except OSError as e:
            failures.append(f"{dest.name}: {e}")
    for original, moved in reversed(removals):
        try:
            os.replace(moved, original)
        except OSError as e:
            failures.append(f"{original.name}: {e}")
    return failures


def _remove_stage(stage: Path) -> None:
    try:
        shutil.rmtree(stage)
    except OSError as e:
        log.error("[Backup] Could not remove the restore staging folder %s: %s", stage, e)


def restore_from_zip(zip_path: Path) -> dict:
    """Validate, then restore. Takes its own automatic backup of the current
    state first, so a restore is itself reversible. Returns the manifest of
    the restored backup.

    Members are staged in a private folder and the database is migrated and
    imported there before anything live is replaced. The store is suspended
    across extraction, so a print finishing during a restore waits for it and
    lands in the restored store; any failure rolls every live file back.
    """
    manifest = validate_backup_zip(zip_path)

    with _backup_lock:
        ensure_backup_dir()
        pre_restore = BACKUP_DIR / f"pre-restore-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.zip"
        try:
            create_backup_zip(pre_restore, include_secrets=True)
        except Exception as e:
            # A restore that cannot be undone is not offered. The old code
            # logged this and went on, which could leave neither the new nor
            # the old state on disk.
            raise RestoreError(
                f"Could not snapshot the current state before restoring, so nothing was changed: {e}"
            ) from e

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = {entry["name"] for entry in manifest["files"]}
            restoring_store = STORE_NAME in names
            # A backup from before the store has only the JSON files. Rebuilding
            # the database lets the restored history and ledger be imported
            # instead of silently keeping newer data.
            legacy_only = not restoring_store and bool(names & {"history.json", "spoolman_ledger.json"})
            needs_store = restoring_store or legacy_only
            # An old interrupted restore may have left its staging database.
            (DATA_DIR / (STORE_NAME + ".restoring")).unlink(missing_ok=True)
            stage = Path(tempfile.mkdtemp(dir=DATA_DIR, prefix=".restore-"))
            os.chmod(stage, 0o700)
            swaps: list[tuple[Path, Path | None]] = []
            removals: list[tuple[Path, Path]] = []
            old_sidecars = {suffix: False for suffix in ("-wal", "-shm")}
            rollback_dir = stage / ".rollback"
            try:
                if needs_store:
                    # Cover extraction too: a print that finishes while a large
                    # member is being extracted must wait, then write to the
                    # restored store, not to the database about to be replaced.
                    store.suspend()

                staged = _stage_members(zf, manifest, stage)
                _validate_staged_json(staged)

                if restoring_store:
                    try:
                        store.check_restore_file(staged[STORE_NAME])
                        store.prepare_restore_file(staged[STORE_NAME])
                    except Exception as e:
                        raise RestoreError(f"The backup's database is not usable: {e}") from e
                elif legacy_only:
                    history_src = staged.get("history.json", persistence.HISTORY_FILE)
                    ledger_src = staged.get("spoolman_ledger.json", persistence.LEDGER_FILE)
                    try:
                        store.prepare_restore_file(
                            stage / STORE_NAME, history_file=history_src, ledger_file=ledger_src,
                            max_entries=persistence.HISTORY_MAX_ENTRIES)
                    except Exception as e:
                        raise RestoreError(f"The backup's database is not usable: {e}") from e
                    staged[STORE_NAME] = stage / STORE_NAME

                rollback_dir.mkdir(parents=True, exist_ok=True)
                for name, src in staged.items():
                    dest = DATA_DIR / name        # name matched BACKUP_FILES or a strict pattern
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if name == STORE_NAME:
                        old_sidecars = {
                            suffix: (DATA_DIR / (STORE_NAME + suffix)).exists()
                            for suffix in ("-wal", "-shm")}
                        for suffix, existed in old_sidecars.items():
                            side = DATA_DIR / (STORE_NAME + suffix)
                            if existed:
                                moved = rollback_dir / (STORE_NAME + suffix)
                                os.replace(side, moved)
                                removals.append((side, moved))
                    if _sensitive_name(name):
                        os.chmod(src, 0o600)
                    old = _move_aside(dest, rollback_dir, name)
                    swaps.append((dest, old))
                    os.replace(src, dest)

                # A backup made without "Include plugin secrets" carries the
                # encrypted secrets.json but not instance.key. Leave no current
                # key behind to decrypt them: every secret must be set again.
                if (PLUGIN_INSTANCE_KEY not in names
                        and any(_plugin_data_name(n) and n.endswith("/secrets.json")
                                for n in names)):
                    key = DATA_DIR / PLUGIN_INSTANCE_KEY
                    if key.exists():
                        moved = rollback_dir / PLUGIN_INSTANCE_KEY
                        os.replace(key, moved)
                        removals.append((key, moved))

                if needs_store:
                    try:
                        if restoring_store:
                            store.after_restore(DATA_DIR / STORE_NAME,
                                                active_file=persistence.ACTIVE_FILE)
                        else:
                            store.after_restore(
                                DATA_DIR / STORE_NAME,
                                history_file=persistence.HISTORY_FILE,
                                ledger_file=persistence.LEDGER_FILE,
                                max_entries=persistence.HISTORY_MAX_ENTRIES,
                                active_file=persistence.ACTIVE_FILE)
                    except Exception as e:
                        raise RestoreError(f"The restored database could not be opened: {e}") from e
            except Exception as e:
                if needs_store:
                    # after_restore may have opened the rejected live database
                    # before failing; close it and keep the store suspended
                    # until every old file is back.
                    store.suspend()
                failures = _undo_restore(swaps, removals)
                if needs_store:
                    for suffix, existed in old_sidecars.items():
                        if not existed:
                            (DATA_DIR / (STORE_NAME + suffix)).unlink(missing_ok=True)
                    store.resume()          # never leave the server without a store
                if failures:
                    log.error("[Backup] Restore rollback was incomplete: %s", "; ".join(failures))
                    raise RestoreError(
                        f"Restore failed and could not be fully rolled back: {'; '.join(failures)}"
                    ) from e
                raise
            finally:
                _remove_stage(stage)

    return manifest


def list_auto_backups() -> list:
    if not BACKUP_DIR.exists():
        return []
    out = []
    for p in sorted(BACKUP_DIR.glob("*.zip"), reverse=True):
        try:
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "modified": st.st_mtime})
        except OSError:
            continue
    return out


def cleanup_old_backups(keep: int) -> None:
    # Sort by modification time, not filename -- different backup kinds have
    # different filename prefixes ("daily-", "pre-upgrade-", "pre-restore-"),
    # so sorting by name would group by kind instead of true chronological
    # order and could delete a recent backup while keeping an older one.
    files = sorted(BACKUP_DIR.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass


def make_automatic_backup(prefix: str, version: str | None = None) -> Path | None:
    """Create backups/<prefix>-<timestamp>.zip. Returns the path, or None on
    failure (best-effort -- a backup failure must never block startup)."""
    try:
        with _backup_lock:
            ensure_backup_dir()
            dest = BACKUP_DIR / f"{prefix}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.zip"
            create_backup_zip(dest, include_secrets=True, version=version)
            return dest
    except Exception as e:
        log.warning(f"[Backup] Automatic backup failed: {e}")
        return None


# ── Automatic backup scheduling ──────────────────────────────────────────────
#
# Retention count has no settings-UI field yet, so it follows the same
# pattern as every other current env-var-only toggle in this project
# (AUTH_ENABLED, etc.). The interval IS user-configurable, via
# config.py's "backup.interval_days" (Settings -> Backup) -- 0 disables it.
AUTO_BACKUP_KEEP = int(os.getenv("SPOOLER_BACKUP_KEEP", "7"))


def backup_interval_seconds() -> int:
    # Read live (not a module constant) so a change in Settings -> Backup
    # takes effect on the next hourly check, no restart needed.
    return config.get("backup.interval_days") * 24 * 3600


_VERSION_MARKER = DATA_DIR / ".last_version"
_DAILY_MARKER   = DATA_DIR / ".last_daily_backup"


def check_startup_backup() -> None:
    """Back up before any migration runs, if the Spooler version differs from
    the last recorded startup. Skipped on a brand-new install -- with no
    prior version recorded there's nothing meaningful to protect yet.

    Also skipped entirely while the "backup" feature is off -- deliberately
    does NOT update _VERSION_MARKER in that case either, so turning the
    feature back on later still catches the version change it missed instead
    of silently treating it as already-seen.
    """
    if not is_enabled("backup"):
        return
    current = current_version()
    try:
        last = _VERSION_MARKER.read_text().strip()
    except FileNotFoundError:
        last = None
    if last is not None and last != current:
        log.info(f"[Backup] Version changed ({last} -> {current}) — backing up before any migration runs.")
        if make_automatic_backup("pre-upgrade", version=last) is None:
            return              # leave the marker: try again at the next start
        cleanup_old_backups(AUTO_BACKUP_KEEP)
    try:
        _VERSION_MARKER.write_text(current)
    except OSError:
        pass


def maybe_daily_backup() -> None:
    # Both checked every call (not just once) so toggling "backup" off, or
    # changing the interval, in Settings takes effect immediately -- no
    # restart needed.
    interval_s = backup_interval_seconds()
    if interval_s <= 0 or not is_enabled("backup"):
        return
    now = time.time()
    try:
        last = float(_DAILY_MARKER.read_text().strip())
    except (FileNotFoundError, ValueError):
        last = 0.0
    if now - last < interval_s:
        return
    if make_automatic_backup("daily") is None:
        return                  # leave the old time: try again at the next check
    cleanup_old_backups(AUTO_BACKUP_KEEP)
    try:
        _DAILY_MARKER.write_text(str(now))
    except OSError:
        pass


async def daily_backup_loop() -> None:
    """Checks hourly so a long-running process doesn't need to sleep a full
    24h to notice the window has passed; maybe_daily_backup() itself only
    actually backs up once that long has elapsed since the last one."""
    import asyncio
    while True:
        # VACUUM INTO holds the store lock for the whole copy; keep it off the
        # event loop so a print event can still arrive while the backup runs.
        await asyncio.to_thread(maybe_daily_backup)
        await asyncio.sleep(3600)
