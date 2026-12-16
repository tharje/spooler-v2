"""Install a plugin from an uploaded .zip (#324).

The upload is staged and validated first: zip rules (paths, links, file types,
sizes, one manifest root), the startup loader's manifest and import checks,
and plugin dependency requirements. Nothing enters ``plugins/<id>/`` until the
browser confirms the preview. A confirmed upload is moved into place, loaded
hot through the host, and an upgrade rolls the old folder back if the new copy
cannot start.

Staging lives under ``plugins/.staging/<token>/``: the host skips dot-folders
and the whole plugins folder is excluded from backups.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import stat
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import diagnostics

from . import manifest as manifest_mod
from .host import PluginHost, PluginLoadError, PluginNotFound, PluginRequired, STARTED, is_downgrade

log = logging.getLogger(__name__)

MAX_ZIP_BYTES = 20 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000
STAGE_TTL_S = 10 * 60
MAX_FIELD_BYTES = 64 * 1024
ALLOWED_EXTENSIONS = frozenset({
    ".py", ".toml", ".json", ".md", ".txt",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
})
MANIFEST_NAME = manifest_mod.MANIFEST_NAME


class PluginInstallError(ValueError):
    """An upload or install that cannot proceed, with a message a person can act on."""


class PluginTooLarge(PluginInstallError):
    """The zip or multipart body is over its limit (HTTP 413)."""


class UploadDisabled(PluginInstallError):
    """SPOOLER_PLUGIN_UPLOAD=0 turns zip uploads off."""


class NoSuchUpload(LookupError):
    """No unexpired staged upload with that token."""


@dataclass(frozen=True)
class Staged:
    token: str
    root: Path
    plugin_dir: Path
    created: float
    filename: str


_staged: dict[str, Staged] = {}
_lock = threading.Lock()
# One install/upgrade/remove at a time per host and event loop: the host's
# folder swap and load must not interleave with another one.
_op_locks: dict[tuple[int, int], asyncio.Lock] = {}


def _host_lock(host: PluginHost) -> asyncio.Lock:
    key = (id(host), id(asyncio.get_running_loop()))
    lock = _op_locks.get(key)
    if lock is None:
        lock = _op_locks[key] = asyncio.Lock()
    return lock


def upload_enabled() -> bool:
    """Plugin zip upload is on by default; SPOOLER_PLUGIN_UPLOAD=0 turns it off."""
    raw = os.getenv("SPOOLER_PLUGIN_UPLOAD", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def staging_root(host: PluginHost) -> Path:
    return host.directory / ".staging"


def _remove_tree(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("[Plugins] could not remove staging path %s: %s", path.name, e)


def _sweep(host: PluginHost) -> None:
    now = time.time()
    root = staging_root(host)
    with _lock:
        for token, staged in list(_staged.items()):
            if now - staged.created > STAGE_TTL_S:
                _staged.pop(token, None)
                _remove_tree(staged.root)
        active = {staged.root.resolve() for staged in _staged.values()}
    if not root.is_dir():
        return
    for path in list(root.iterdir()):
        if not path.is_dir() or path.resolve() in active:
            continue
        try:
            old = now - path.stat().st_mtime > STAGE_TTL_S
        except OSError:
            old = False
        if old:
            _remove_tree(path)


# ── zip validation and extraction ──────────────────────────────────────────

def _bad(message: str) -> PluginInstallError:
    return PluginInstallError(message)


def _member_parts(name: str) -> tuple[bool, list[str]]:
    """Validate one zip member name and return (is_directory, parts)."""
    if not isinstance(name, str) or not name or "\x00" in name:
        raise _bad("The zip has an invalid file path.")
    if "\\" in name:
        raise _bad("The zip has a file path with a backslash.")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise _bad("The zip has an absolute file path.")
    is_dir = name.endswith("/")
    raw = name[:-1] if is_dir else name
    parts = raw.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise _bad("The zip has a file path that climbs out of the plugin folder.")
    return is_dir, parts


def _check_mode(info: zipfile.ZipInfo, is_dir: bool) -> None:
    mode = info.external_attr >> 16
    kind = stat.S_IFMT(mode)
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise _bad("Plugin zips may not contain links or special files.")
    if is_dir and kind == stat.S_IFREG:
        raise _bad("The zip has a directory entry marked as a regular file.")
    if kind == stat.S_IFDIR and not is_dir:
        raise _bad("The zip has a directory marked as a file.")


def _manifest_layout(entries: list[tuple[zipfile.ZipInfo, bool, list[str]]]) -> str | None:
    """The wrapper folder to strip, or None when plugin.toml is at the root."""
    manifests = [(info, parts) for info, is_dir, parts in entries
                 if not is_dir and parts[-1] == MANIFEST_NAME]
    if not manifests:
        raise _bad("The zip has no plugin.toml at its root or in one top-level folder.")
    root_manifests = [parts for _, parts in manifests if len(parts) == 1]
    if root_manifests:
        if len(manifests) != 1:
            raise _bad("The zip has more than one plugin.toml.")
        return None
    if len(manifests) != 1 or len(manifests[0][1]) != 2:
        raise _bad("plugin.toml must be at the zip's root or inside one top-level folder.")
    tops = {parts[0] for _, _, parts in entries}
    if len(tops) != 1:
        raise _bad("plugin.toml must be at the zip's root or inside one top-level folder.")
    wrapper = manifests[0][1][0]
    if next(iter(tops)) != wrapper:
        raise _bad("plugin.toml must be at the zip's root or inside one top-level folder.")
    return wrapper


def _extract_zip(zip_path: Path, dest: Path) -> None:
    """Validate and unpack a plugin zip into an empty staging directory."""
    if zip_path.stat().st_size > MAX_ZIP_BYTES:
        raise PluginTooLarge(f"The zip is too large (more than {MAX_ZIP_BYTES // (1024 * 1024)} MB).")
    try:
        zf = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as e:
        raise _bad("That is not a valid zip file.") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            raise _bad(f"The zip has more than {MAX_FILES} entries.")
        entries: list[tuple[zipfile.ZipInfo, bool, list[str]]] = []
        seen: set[tuple[str, ...]] = set()
        declared_total = 0
        for info in infos:
            if info.flag_bits & 0x1:
                raise _bad("Encrypted zips are not supported.")
            is_dir, parts = _member_parts(info.filename)
            if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
                continue                    # macOS archive junk beside the plugin
            _check_mode(info, is_dir)
            if tuple(parts) in seen:
                raise _bad("The zip contains duplicate file names.")
            seen.add(tuple(parts))
            if not is_dir:
                suffix = Path(parts[-1]).suffix.lower()
                if suffix not in ALLOWED_EXTENSIONS:
                    raise _bad(
                        f"The zip contains an unsupported file type: {info.filename!r} "
                        f"(allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}).")
                declared_total += max(0, info.file_size)
                if declared_total > MAX_UNPACKED_BYTES:
                    raise _bad(
                        f"The zip is too large: it unpacks to more than "
                        f"{MAX_UNPACKED_BYTES // (1024 * 1024)} MB.")
            entries.append((info, is_dir, parts))

        wrapper = _manifest_layout(entries)
        dest.mkdir(parents=True, exist_ok=False)
        total = 0
        for info, is_dir, parts in entries:
            rel = parts[1:] if wrapper is not None else parts
            if not rel:
                continue
            target = dest.joinpath(*rel)
            try:
                if is_dir:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, open(target, "xb") as out:
                    while True:
                        chunk = src.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_UNPACKED_BYTES:
                            raise _bad(
                                f"The zip is too large: it unpacks to more than "
                                f"{MAX_UNPACKED_BYTES // (1024 * 1024)} MB.")
                        out.write(chunk)
            except PluginInstallError:
                raise
            except (FileExistsError, NotADirectoryError, IsADirectoryError) as e:
                raise _bad("The zip has conflicting file and folder names.") from e
            except (OSError, zipfile.BadZipFile, RuntimeError) as e:
                raise _bad(f"The zip could not be unpacked: {e}") from e


# ── preview and staging ─────────────────────────────────────────────────────

def _ui_entries(m: manifest_mod.Manifest) -> list[dict]:
    out: list[dict] = []
    nav = m.ui.nav_page
    if nav is not None:
        entry: dict[str, Any] = {
            "slot": "nav.page", "label": nav.label, "permission": nav.permission,
        }
        if nav.icon:
            entry["icon"] = nav.icon
        out.append(entry)
    for action in m.ui.card_actions:
        entry = {
            "slot": "printer.card.actions", "action": action.action, "label": action.label,
            "permission": action.permission, "when": action.when,
        }
        if action.icon:
            entry["icon"] = action.icon
        if action.confirm:
            entry["confirm"] = action.confirm
        out.append(entry)
    return out


def _asks(m: manifest_mod.Manifest, host: PluginHost) -> dict:
    permissions: set[str] = set()
    if m.settings is not None:
        permissions.add("settings.manage")
    if m.ui.nav_page is not None:
        permissions.add(m.ui.nav_page.permission)
    permissions.update(a.permission for a in m.ui.card_actions)
    # `checks` joined the manifest in #332; a branch before that has none.
    permissions.update(c.permission for c in getattr(m, "checks", ()))
    return {
        "capabilities": list(m.capability_requires),
        "plugin_requires": list(m.plugin_requires),
        "activation": host.activation_for(m),
        "ui": _ui_entries(m),
        "permissions": sorted(permissions),
    }


def _preview(token: str, m: manifest_mod.Manifest, host: PluginHost,
             existing: Any) -> dict:
    out: dict[str, Any] = {
        "token": token,
        "manifest": {
            "id": m.id, "name": m.name, "version": m.version,
            "api_version": m.api_version, "requires": list(m.requires),
            "entry": m.entry, "has_settings": m.settings is not None,
            "checks": [c.name for c in getattr(m, "checks", ())],
        },
        "asks": _asks(m, host),
        "upgrade_from": existing.manifest.version if existing is not None else None,
        "downgrade": bool(existing is not None and is_downgrade(existing.manifest.version, m.version)),
        "reinstall": bool(existing is not None and existing.manifest.version == m.version),
        "expires_in_s": STAGE_TTL_S,
    }
    return out


def _existing_for(m: manifest_mod.Manifest, host: PluginHost) -> tuple[Any, bool]:
    """(loaded plugin this id replaces or None, whether an old folder must be
    moved aside). A refused folder of this id is replaced by a validated upload."""
    existing = host.plugins.get(m.id)
    target = host.directory / m.id
    if existing is not None:
        try:
            same = existing.manifest.directory.resolve() == target.resolve()
        except OSError:
            same = False
        if not same:
            raise _bad(
                f"plugin id {m.id!r} is already installed from directory "
                f"{existing.manifest.directory.name!r}.")
        if not target.is_dir():
            raise _bad(f"the installed folder for {m.id!r} is missing.")
        return existing, True
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            raise _bad(f"a file named {m.id!r} already exists in plugins; remove it first.")
        return None, True
    return None, False


def _checked_manifest(host: PluginHost, directory: Path) -> manifest_mod.Manifest:
    try:
        m = host.validate_manifest(directory)
    except (manifest_mod.PluginError, PluginLoadError) as e:
        raise _bad(str(e)) from e
    missing = host.missing_plugin_requires(m)
    if missing:
        raise _bad(f"{m.id!r} requires plugin {missing[0]!r}, which is not installed.")
    return m


def _prepare_install(host: PluginHost, directory: Path) -> tuple[manifest_mod.Manifest, Any, bool]:
    """Manifest/dependency/folder checks, all blocking: run in a thread."""
    m = _checked_manifest(host, directory)
    existing, replace = _existing_for(m, host)
    return m, existing, replace


def _mkdir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def stage(host: PluginHost, zip_path: Path, filename: str) -> dict:
    """Check an uploaded zip and stage it; returns the preview (token included)."""
    if not upload_enabled():
        raise UploadDisabled("Plugin upload is disabled (SPOOLER_PLUGIN_UPLOAD=0).")
    if not filename.lower().endswith(".zip"):
        raise _bad("Choose a .zip file.")
    _sweep(host)
    token = secrets.token_urlsafe(24)
    root = staging_root(host)
    stage_dir = root / token
    plugin_dir = stage_dir / "plugin"
    try:
        root.mkdir(parents=True, exist_ok=True)
        stage_dir.mkdir(parents=False, exist_ok=False)
        _extract_zip(zip_path, plugin_dir)
        m = _checked_manifest(host, plugin_dir)
        existing, _replace = _existing_for(m, host)
        preview = _preview(token, m, host, existing)
        staged = Staged(token=token, root=stage_dir, plugin_dir=plugin_dir,
                        created=time.time(), filename=filename)
        with _lock:
            _staged[token] = staged
        return preview
    except BaseException:
        _remove_tree(stage_dir)
        raise


def discard(token: str) -> bool:
    """Drop a staged upload and its files; False when it was already gone/expired."""
    now = time.time()
    with _lock:
        staged = _staged.pop(token, None)
        if staged is not None and now - staged.created > STAGE_TTL_S:
            _remove_tree(staged.root)
            return False
    if staged is None:
        return False
    _remove_tree(staged.root)
    return True


async def confirm(host: PluginHost, token: str, *, user: str = "") -> dict:
    """Install (or upgrade) a confirmed staged upload, with rollback on failure."""
    async with _host_lock(host):
        return await _confirm(host, token, user=user)


async def _confirm(host: PluginHost, token: str, *, user: str = "") -> dict:
    now = time.time()
    with _lock:
        staged = _staged.pop(token, None)
    if staged is None or now - staged.created > STAGE_TTL_S:
        if staged is not None:
            _remove_tree(staged.root)
        raise NoSuchUpload("That upload has expired or was already confirmed.")
    backup = staged.root / "old"
    try:
        try:
            m, existing, replace = await asyncio.to_thread(
                _prepare_install, host, staged.plugin_dir)
        except PluginInstallError:
            raise
        target = host.directory / m.id
        await asyncio.to_thread(_mkdir, target.parent)
        moved_old = moved_new = False
        try:
            if existing is not None:
                await host.stop(m.id)
                await asyncio.to_thread(os.replace, target, backup)
                moved_old = True
            elif replace:
                await asyncio.to_thread(os.replace, target, backup)
                moved_old = True
            await asyncio.to_thread(os.replace, staged.plugin_dir, target)
            moved_new = True
            if existing is not None:
                loaded = await host.reload(m.id)
            else:
                loaded = await host.load_one(target)
            if loaded.state != STARTED:
                raise PluginInstallError(
                    f"plugin {m.id!r} did not start: {loaded.error or loaded.state}")
        except BaseException as e:
            rollback_error = None
            old_loaded = existing is not None
            try:
                if host.plugins.get(m.id) is not None and (moved_new or old_loaded):
                    await host.discard(m.id)
                if moved_new and target.exists():
                    await asyncio.to_thread(_remove_tree, target)
                if moved_old and backup.exists():
                    await asyncio.to_thread(os.replace, backup, target)
                    if old_loaded:
                        restored = await host.load_one(target)
                        if restored.state != STARTED:
                            rollback_error = restored.error or str(restored.state)
                elif old_loaded and not moved_old and target.exists():
                    restored = await host.load_one(target)
                    if restored.state != STARTED:
                        rollback_error = restored.error or str(restored.state)
            except BaseException as re:
                rollback_error = f"{type(re).__name__}: {re}"
            detail = str(e) if isinstance(e, ValueError) else (
                f"{type(e).__name__}: {e}")
            if rollback_error:
                raise PluginInstallError(
                    f"Could not install {m.id!r}: {detail}; restoring the old plugin "
                    f"also failed: {rollback_error}") from e
            raise PluginInstallError(f"Could not install {m.id!r}: {detail}") from e
        if backup.exists():
            await asyncio.to_thread(_remove_tree, backup)
        if existing is None:
            diagnostics.record(
                "plugin", "installed",
                f"{m.id} {m.version} installed by {user or '?'}")
        elif existing.manifest.version == m.version:
            diagnostics.record(
                "plugin", "reinstalled",
                f"{m.id} {m.version} reinstalled by {user or '?'}")
        elif is_downgrade(existing.manifest.version, m.version):
            diagnostics.record(
                "plugin", "downgraded",
                f"{m.id} {existing.manifest.version} -> {m.version} downgraded by {user or '?'}")
        else:
            diagnostics.record(
                "plugin", "upgraded",
                f"{m.id} {existing.manifest.version} -> {m.version} upgraded by {user or '?'}")
        return {"ok": True, "state": str(loaded.state), "id": m.id, "version": m.version}
    finally:
        if backup.exists():
            # A failed rollback must not delete the only copy of the old plugin.
            log.error("[Plugins] rollback left the old %s folder in %s", token,
                      backup.parent.name)
        else:
            await asyncio.to_thread(_remove_tree, staged.root)


async def uninstall(host: PluginHost, plugin_id: str, *, remove_data: bool = False,
                    user: str = "") -> dict:
    async with _host_lock(host):
        return await _uninstall(host, plugin_id, remove_data=remove_data, user=user)


async def _uninstall(host: PluginHost, plugin_id: str, *, remove_data: bool = False,
                     user: str = "") -> dict:
    loaded = host.plugins.get(plugin_id)
    if loaded is None:
        if await host.remove_refused(plugin_id):
            diagnostics.record(
                "plugin", "removed",
                f"refused folder {plugin_id} removed by {user or '?'}")
            return {"ok": True, "refused": True}
        raise PluginNotFound(plugin_id)
    version = loaded.manifest.version
    try:
        await host.uninstall(plugin_id, remove_files=True, remove_data=remove_data)
    except PluginRequired as e:
        raise PluginInstallError(str(e)) from e
    diagnostics.record(
        "plugin", "removed",
        f"{plugin_id} {version} removed by {user or '?'}"
        + (" (data deleted)" if remove_data else ""))
    return {"ok": True}
