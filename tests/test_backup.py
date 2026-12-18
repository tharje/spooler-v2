"""backup.py — zip creation, validation, restore, and auto-backup scheduling."""

import json
import os
import stat
import time
import zipfile

import pytest

import backup
import config
import features
import persistence


def _write(name: str, content):
    path = persistence.DATA_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content) if not isinstance(content, str) else content)


# ── create_backup_zip ────────────────────────────────────────────────────────

def test_create_backup_zip_includes_only_existing_files():
    _write("printers.json", [])
    # history.json intentionally not created
    manifest = backup.create_backup_zip(persistence.DATA_DIR / "b.zip", include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert names == {"printers.json"}


def test_create_backup_zip_checksums_match_content():
    _write("printers.json", [{"id": "p1"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    manifest = backup.create_backup_zip(zip_path, include_secrets=True)
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read("printers.json")
    entry = next(f for f in manifest["files"] if f["name"] == "printers.json")
    assert entry["sha256"] == backup._sha256(raw)


def test_create_backup_zip_redacts_access_code_by_default():
    _write("printers.json", [{"id": "p1", "access_code": "secret"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=False)
    with zipfile.ZipFile(zip_path) as zf:
        data = json.loads(zf.read("printers.json"))
    assert data[0]["access_code"] == ""
    assert data[0]["id"] == "p1"  # rest of the entry is untouched


def test_create_backup_zip_keeps_access_code_when_requested():
    _write("printers.json", [{"id": "p1", "access_code": "secret"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    with zipfile.ZipFile(zip_path) as zf:
        data = json.loads(zf.read("printers.json"))
    assert data[0]["access_code"] == "secret"


# ── validate_backup_zip ──────────────────────────────────────────────────────

def _make_manifest_zip(path, manifest, extra_members=None):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for name, content in (extra_members or {}).items():
            zf.writestr(name, content)


def test_validate_accepts_well_formed_backup():
    _write("printers.json", [{"id": "p1"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    manifest = backup.validate_backup_zip(zip_path)
    assert manifest["files"]


def test_validate_rejects_not_a_zip():
    bad = persistence.DATA_DIR / "notazip.zip"
    bad.write_text("this is not a zip file")
    with pytest.raises(backup.RestoreError, match="valid zip"):
        backup.validate_backup_zip(bad)


def test_validate_rejects_missing_manifest():
    path = persistence.DATA_DIR / "b.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("printers.json", "[]")
    with pytest.raises(backup.RestoreError, match="manifest"):
        backup.validate_backup_zip(path)


def test_validate_rejects_unrecognised_declared_filename():
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False,
                "files": [{"name": "../../etc/passwd", "sha256": "x"}]}
    _make_manifest_zip(path, manifest)
    with pytest.raises(backup.RestoreError, match="Unrecognised"):
        backup.validate_backup_zip(path)


def test_validate_rejects_extra_undeclared_member():
    """Zip-slip style attack: a member not listed in the manifest at all --
    must be rejected rather than silently ignored or extracted."""
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False, "files": []}
    _make_manifest_zip(path, manifest, extra_members={"../../etc/cron.d/evil": "* * * * * root rm -rf /"})
    with pytest.raises(backup.RestoreError, match="Unexpected extra content"):
        backup.validate_backup_zip(path)


def test_validate_rejects_checksum_mismatch():
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False,
                "files": [{"name": "printers.json", "sha256": "0" * 64}]}
    _make_manifest_zip(path, manifest, extra_members={"printers.json": "[]"})
    with pytest.raises(backup.RestoreError, match="Checksum mismatch"):
        backup.validate_backup_zip(path)


def test_validate_rejects_newer_spooler_version():
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "999.0.0", "created_at": "x", "includes_secrets": False, "files": []}
    _make_manifest_zip(path, manifest)
    with pytest.raises(backup.RestoreError, match="newer Spooler version"):
        backup.validate_backup_zip(path)


def test_validate_accepts_older_spooler_version():
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "0.0.1", "created_at": "x", "includes_secrets": False, "files": []}
    _make_manifest_zip(path, manifest)
    backup.validate_backup_zip(path)  # must not raise


def test_validate_rejects_missing_declared_file():
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False,
                "files": [{"name": "printers.json", "sha256": "0" * 64}]}
    _make_manifest_zip(path, manifest)  # declared but never actually written
    with pytest.raises(backup.RestoreError, match="missing declared file"):
        backup.validate_backup_zip(path)


# ── restore_from_zip ─────────────────────────────────────────────────────────

def test_restore_round_trip_produces_identical_content():
    _write("printers.json", [{"id": "p1", "name": "Printer A"}])
    _write("history.json", [{"filename": "a.gcode", "id": "h1"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    (persistence.DATA_DIR / "printers.json").unlink()
    (persistence.DATA_DIR / "history.json").unlink()

    backup.restore_from_zip(zip_path)

    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [
        {"id": "p1", "name": "Printer A"}
    ]
    assert json.loads((persistence.DATA_DIR / "history.json").read_text()) == [
        {"filename": "a.gcode", "id": "h1"}
    ]


def test_plugin_notification_consent_is_backed_up_and_restored():
    _write("notification_plugins.json", {"example": True})
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    (persistence.DATA_DIR / "notification_plugins.json").unlink()
    backup.restore_from_zip(zip_path)

    assert json.loads((persistence.DATA_DIR / "notification_plugins.json").read_text()) == {
        "example": True}


def test_restore_takes_a_safety_backup_first():
    _write("printers.json", [{"id": "old"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    _write("printers.json", [{"id": "current-before-restore"}])
    backup.restore_from_zip(zip_path)

    pre_restore = list(backup.BACKUP_DIR.glob("pre-restore-*.zip"))
    assert len(pre_restore) == 1
    with zipfile.ZipFile(pre_restore[0]) as zf:
        snapshotted = json.loads(zf.read("printers.json"))
    assert snapshotted == [{"id": "current-before-restore"}]


def test_restore_rejects_invalid_backup_and_writes_nothing():
    _write("printers.json", [{"id": "untouched"}])
    bad = persistence.DATA_DIR / "bad.zip"
    bad.write_text("not a zip")
    with pytest.raises(backup.RestoreError):
        backup.restore_from_zip(bad)
    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "untouched"}]


def test_restore_aborts_when_the_safety_backup_cannot_be_written(monkeypatch):
    _write("printers.json", [{"id": "old"}])
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    _write("printers.json", [{"id": "current"}])

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(backup, "create_backup_zip", broken)
    with pytest.raises(backup.RestoreError, match="nothing was changed"):
        backup.restore_from_zip(zip_path)
    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "current"}]


def _zip_with_store(path, raw):
    import hashlib
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("spooler.db", raw)
        zf.writestr("manifest.json", json.dumps({
            "spooler_version": persistence.current_version(),
            "files": [{"name": "spooler.db", "sha256": hashlib.sha256(raw).hexdigest()}],
        }))


def test_restore_refuses_a_damaged_database_before_replacing_the_live_one():
    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})
    bad = persistence.DATA_DIR / "bad-store.zip"
    _zip_with_store(bad, b"this is not a database")

    with pytest.raises(backup.RestoreError, match="not usable"):
        backup.restore_from_zip(bad)

    assert [e["filename"] for e in persistence.load_history()] == ["live.gcode"]


def test_restore_refuses_a_database_from_a_newer_schema():
    import sqlite3
    import store

    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})
    newer = persistence.DATA_DIR / "newer.db"
    with sqlite3.connect(newer) as conn:
        conn.execute(f"PRAGMA user_version={store.SCHEMA_VERSION + 1}")
        conn.execute("CREATE TABLE prints (id TEXT)")
    bad = persistence.DATA_DIR / "newer-store.zip"
    _zip_with_store(bad, newer.read_bytes())

    with pytest.raises(backup.RestoreError, match="not usable"):
        backup.restore_from_zip(bad)

    assert [e["filename"] for e in persistence.load_history()] == ["live.gcode"]


def _manifest_zip(path, members, version=None):
    """A valid backup zip carrying exactly `members` (name -> bytes)."""
    files = []
    with zipfile.ZipFile(path, "w") as zf:
        for name, raw in members.items():
            if isinstance(raw, str):
                raw = raw.encode()
            zf.writestr(name, raw)
            files.append({"name": name, "sha256": backup._sha256(raw)})
        zf.writestr("manifest.json", json.dumps({
            "spooler_version": version or persistence.current_version(),
            "files": files,
        }))


@pytest.mark.parametrize("name,bad", [
    ("history.json", b"[{not json"),
    ("spoolman_ledger.json", b"[{not json"),
    ("printers.json", b"[{not json"),
])
def test_restore_refuses_an_unreadable_json_member(name, bad):
    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})
    _write("printers.json", [{"id": "live"}])
    zip_path = persistence.DATA_DIR / "bad-json.zip"
    members = {name: bad}
    if name != "printers.json":
        members["printers.json"] = b'[{"id": "restored"}]'
    _manifest_zip(zip_path, members)

    with pytest.raises(backup.RestoreError, match=name):
        backup.restore_from_zip(zip_path)

    assert [e["filename"] for e in persistence.load_history()] == ["live.gcode"]
    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "live"}]


def test_restore_keeps_opaque_json_files_that_are_not_spoolers():
    _write("printers.json", [{"id": "live"}])
    request = "requests/" + "a" * 32 + "/notes.json"
    plugin_file = "plugin-data/example/files/blob.json"
    for name, raw in ((request, b"\xff not json"), (plugin_file, b"not json")):
        path = persistence.DATA_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True, include_files=True)
    for name in (request, plugin_file):
        (persistence.DATA_DIR / name).unlink()

    backup.restore_from_zip(zip_path)

    assert (persistence.DATA_DIR / request).read_bytes() == b"\xff not json"
    assert (persistence.DATA_DIR / plugin_file).read_bytes() == b"not json"


def test_restore_refuses_a_history_file_that_is_not_a_list():
    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})
    zip_path = persistence.DATA_DIR / "bad-history.zip"
    _manifest_zip(zip_path, {"history.json": b"null"})

    with pytest.raises(backup.RestoreError, match=r"history\.json"):
        backup.restore_from_zip(zip_path)

    assert [e["filename"] for e in persistence.load_history()] == ["live.gcode"]


def test_a_failed_migration_rolls_back_the_restore():
    import sqlite3

    _write("printers.json", [{"id": "live-printer"}])
    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})
    rejected = persistence.DATA_DIR / "rejected.db"
    with sqlite3.connect(rejected) as conn:
        conn.executescript(
            "CREATE TABLE prints (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,"
            " printer_id TEXT, state TEXT NOT NULL DEFAULT 'finished', data TEXT NOT NULL);"
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "PRAGMA user_version=4;")
    zip_path = persistence.DATA_DIR / "rejected.zip"
    _manifest_zip(zip_path, {
        "spooler.db": rejected.read_bytes(),
        "printers.json": b'[{"id": "restored-printer"}]',
    })

    with pytest.raises(backup.RestoreError, match="not usable"):
        backup.restore_from_zip(zip_path)

    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "live-printer"}]
    assert [e["filename"] for e in persistence.load_history()] == ["live.gcode"]


def test_an_error_after_the_swap_rolls_back_every_file_and_the_store(monkeypatch):
    _write("printers.json", [{"id": "in-backup"}])
    persistence.append_history({"id": "b" * 32, "filename": "old.gcode"})
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    _write("printers.json", [{"id": "live-printer"}])
    persistence.append_history({"id": "a" * 32, "filename": "live.gcode"})

    def fail(*args, **kwargs):
        raise RuntimeError("cannot open the restored store")

    monkeypatch.setattr(backup.store, "after_restore", fail)
    with pytest.raises(backup.RestoreError, match="could not be opened"):
        backup.restore_from_zip(zip_path)

    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "live-printer"}]
    assert [e["filename"] for e in persistence.load_history()] == ["old.gcode", "live.gcode"]


def test_a_print_finishing_during_extraction_waits_for_the_restore(monkeypatch):
    import threading

    persistence.append_history({"id": "a" * 32, "filename": "before.gcode"})
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    entered, release = threading.Event(), threading.Event()
    real_stage = backup._stage_members

    def slow_stage(*args, **kwargs):
        entered.set()
        release.wait(5)
        return real_stage(*args, **kwargs)

    monkeypatch.setattr(backup, "_stage_members", slow_stage)
    result = {}

    def restore():
        try:
            backup.restore_from_zip(zip_path)
            result["ok"] = True
        except Exception as e:
            result["error"] = e

    restorer = threading.Thread(target=restore)
    restorer.start()
    assert entered.wait(5)
    writer_done = threading.Event()
    written = {}

    def finish_print():
        try:
            persistence.append_history({"id": "d" * 32, "filename": "during.gcode"})
        except Exception as e:
            written["error"] = e
        finally:
            writer_done.set()

    writer = threading.Thread(target=finish_print)
    writer.start()
    assert not writer_done.wait(0.2)
    release.set()
    restorer.join(5)
    writer.join(5)
    assert result.get("ok") is True, result
    assert "error" not in written
    assert [e["filename"] for e in persistence.load_history()] == ["before.gcode", "during.gcode"]


# ── Automatic backups: retention, version-change, daily ─────────────────────

def test_cleanup_old_backups_keeps_newest_by_mtime():
    backup.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(5):
        p = backup.BACKUP_DIR / f"daily-{i}.zip"
        p.write_text("x")
        os_time = time.time() + i  # ensure strictly increasing mtimes
        import os
        os.utime(p, (os_time, os_time))
        paths.append(p)
    backup.cleanup_old_backups(keep=2)
    remaining = {p.name for p in backup.BACKUP_DIR.glob("*.zip")}
    assert remaining == {"daily-3.zip", "daily-4.zip"}


def test_make_automatic_backup_creates_a_file():
    _write("printers.json", [])
    path = backup.make_automatic_backup("daily")
    assert path is not None
    assert path.exists()
    assert path.parent == backup.BACKUP_DIR


def test_check_startup_backup_skips_on_fresh_install():
    backup.check_startup_backup()
    assert list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip")) == []
    assert backup._VERSION_MARKER.read_text().strip() == persistence.current_version()


def test_check_startup_backup_backs_up_on_version_change():
    backup._VERSION_MARKER.write_text("0.0.1")
    _write("printers.json", [])
    backup.check_startup_backup()
    assert len(list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip"))) == 1
    assert backup._VERSION_MARKER.read_text().strip() == persistence.current_version()


def test_pre_upgrade_backup_is_stamped_with_the_version_it_protects(monkeypatch):
    backup._VERSION_MARKER.write_text("0.0.1")
    _write("printers.json", [])
    backup.check_startup_backup()
    [zip_path] = list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip"))
    with zipfile.ZipFile(zip_path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["spooler_version"] == "0.0.1"
    backup.validate_backup_zip(zip_path)              # new version accepts it
    monkeypatch.setattr(backup, "current_version", lambda: "0.0.1")
    backup.validate_backup_zip(zip_path)              # the old version can restore it too


def test_other_backups_are_stamped_with_the_running_version():
    manifest = backup.create_backup_zip(persistence.DATA_DIR / "b.zip", include_secrets=True)
    assert manifest["spooler_version"] == persistence.current_version()


def test_check_startup_backup_no_backup_when_version_unchanged():
    backup._VERSION_MARKER.write_text(persistence.current_version())
    backup.check_startup_backup()
    assert list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip")) == []


def test_maybe_daily_backup_runs_when_no_marker():
    backup.maybe_daily_backup()  # default interval is 1 day, no marker yet
    assert len(list(backup.BACKUP_DIR.glob("daily-*.zip"))) == 1


def test_maybe_daily_backup_skips_when_recent():
    backup._DAILY_MARKER.write_text(str(time.time()))
    backup.maybe_daily_backup()
    assert list(backup.BACKUP_DIR.glob("daily-*.zip")) == []


def test_maybe_daily_backup_respects_interval_disabled_via_config():
    config.set("backup.interval_days", 0)
    backup.maybe_daily_backup()
    assert list(backup.BACKUP_DIR.glob("daily-*.zip")) == []


def test_maybe_daily_backup_respects_custom_interval():
    config.set("backup.interval_days", 3)
    backup._DAILY_MARKER.write_text(str(time.time() - 2 * 24 * 3600))  # 2 days ago
    backup.maybe_daily_backup()
    assert list(backup.BACKUP_DIR.glob("daily-*.zip")) == []  # not due yet (needs 3)

    backup._DAILY_MARKER.write_text(str(time.time() - 4 * 24 * 3600))  # 4 days ago
    backup.maybe_daily_backup()
    assert len(list(backup.BACKUP_DIR.glob("daily-*.zip"))) == 1  # now it's due


def test_list_auto_backups_reports_name_size_modified():
    backup.make_automatic_backup("daily")
    entries = backup.list_auto_backups()
    assert len(entries) == 1
    assert set(entries[0]) == {"name", "size", "modified"}
    assert entries[0]["size"] > 0


# ── Gated by the "backup" feature flag ───────────────────────────────────────

def test_backup_feature_defaults_on():
    assert features.is_enabled("backup") is True


def test_create_backup_zip_takes_the_backup_lock(monkeypatch):
    class LockSpy:
        entered = 0

        def __enter__(self):
            self.entered += 1
            return self

        def __exit__(self, *exc):
            return False

    spy = LockSpy()
    monkeypatch.setattr(backup, "_backup_lock", spy)
    backup.create_backup_zip(persistence.DATA_DIR / "b.zip", include_secrets=True)
    assert spy.entered >= 1


def test_a_failed_pre_upgrade_backup_keeps_the_version_marker(monkeypatch):
    backup._VERSION_MARKER.write_text("0.0.1")
    real = backup.make_automatic_backup
    monkeypatch.setattr(backup, "make_automatic_backup", lambda prefix, version=None: None)
    backup.check_startup_backup()
    assert backup._VERSION_MARKER.read_text().strip() == "0.0.1"

    # The next start tries again and only then advances the marker.
    monkeypatch.setattr(backup, "make_automatic_backup", real)
    backup.check_startup_backup()
    assert backup._VERSION_MARKER.read_text().strip() == persistence.current_version()
    assert len(list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip"))) == 1


def test_a_failed_daily_backup_keeps_the_daily_marker(monkeypatch):
    backup._DAILY_MARKER.write_text("1")
    monkeypatch.setattr(backup, "make_automatic_backup", lambda prefix, version=None: None)
    backup.maybe_daily_backup()
    assert backup._DAILY_MARKER.read_text().strip() == "1"
    assert list(backup.BACKUP_DIR.glob("daily-*.zip")) == []


def test_server_takes_the_pre_upgrade_backup_before_opening_the_store():
    from pathlib import Path
    main = (Path(__file__).resolve().parent.parent / "server.py").read_text().split("async def main", 1)[1]
    assert main.index("check_startup_backup") < main.index("open_store")


def test_the_pre_upgrade_snapshot_does_not_migrate_the_store(tmp_path):
    import sqlite3
    import store
    store.close()
    db = persistence.STORE_FILE
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                printer_id TEXT, state TEXT NOT NULL DEFAULT 'finished',
                ended_at REAL, result TEXT, filename TEXT, reference TEXT,
                material TEXT, data TEXT NOT NULL);
            CREATE TABLE ledger (id TEXT PRIMARY KEY, history_id TEXT);
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        conn.execute("PRAGMA user_version=4")
        conn.execute("INSERT INTO prints(id, printer_id, state, data) VALUES (?, ?, ?, ?)",
                     ("a" * 32, "p1", "finished",
                      json.dumps({"id": "a" * 32, "filename": "old.gcode", "printer_id": "p1"})))
    backup._VERSION_MARKER.write_text("0.0.1")

    backup.check_startup_backup()

    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert "job_id" not in {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
    [zip_path] = list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip"))
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read("spooler.db")
    copy = tmp_path / "snapshot.db"
    copy.write_bytes(raw)
    with sqlite3.connect(copy) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert "job_id" not in {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
        assert json.loads(conn.execute("SELECT data FROM prints").fetchone()[0])["filename"] == "old.gcode"


def test_check_startup_backup_skipped_when_feature_off():
    features.set_enabled("backup", False)
    backup._VERSION_MARKER.write_text("0.0.1")  # version changed -- would normally back up
    _write("printers.json", [])
    backup.check_startup_backup()
    assert list(backup.BACKUP_DIR.glob("pre-upgrade-*.zip")) == []
    # Marker deliberately NOT updated while the feature is off, so turning it
    # back on still catches the version change it missed this time.
    assert backup._VERSION_MARKER.read_text().strip() == "0.0.1"


def test_maybe_daily_backup_skipped_when_feature_off():
    features.set_enabled("backup", False)
    backup.maybe_daily_backup()
    assert list(backup.BACKUP_DIR.glob("daily-*.zip")) == []


# ── what a backup covers ─────────────────────────────────────────────────────

HEX = "0123456789abcdef" * 2


def _bytes(name: str, data: bytes):
    path = persistence.DATA_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_the_queue_users_and_settings_are_always_in_a_backup():
    for name in ("users.json", "features.json", "integrations.json", "buttons.json",
                 "queue/queue.json", "requests/requests.json"):
        _write(name, {"name": name})
    _bytes(f"queue/{HEX}.gcode", b"G28\n")
    manifest = backup.create_backup_zip(persistence.DATA_DIR / "b.zip", include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert {"users.json", "features.json", "integrations.json", "buttons.json",
            "queue/queue.json", "requests/requests.json"} <= names
    assert f"queue/{HEX}.gcode" not in names and manifest["includes_files"] is False


def test_files_come_along_when_asked_and_are_restored():
    _write("queue/queue.json", [{"id": HEX}])
    files = {f"queue/{HEX}.gcode": b"G28\n" * 1000, f"queue/{HEX}.thumb.png": b"\x89PNG",
             f"requests/{HEX}/model (2).stl": b"solid x", f"snapshots/{HEX}.jpg": b"\xff\xd8jpeg"}
    for name, data in files.items():
        _bytes(name, data)
    _bytes("queue/stray.tmp", b"not a queue file")                   # left out: matches no pattern
    zip_path = persistence.DATA_DIR / "b.zip"
    manifest = backup.create_backup_zip(zip_path, include_files=True)
    names = {f["name"] for f in manifest["files"]}
    assert set(files) <= names and "queue/stray.tmp" not in names and manifest["includes_files"] is True

    for name in files:
        (persistence.DATA_DIR / name).unlink()
    backup.restore_from_zip(zip_path)
    for name, data in files.items():
        assert (persistence.DATA_DIR / name).read_bytes() == data


@pytest.mark.parametrize("name", [
    "queue/../../etc/passwd.gcode", f"queue/{HEX}.gcode/../../x", f"requests/{HEX}/..",
    f"requests/{HEX}/../../../x.stl", f"snapshots/{HEX}.jpg.sh", "queue/queue.json/../x", "/etc/passwd",
    f"requests/{HEX}/.hidden.stl", f"queue/{HEX[:-1]}.gcode",
])
def test_names_outside_the_patterns_are_refused(name):
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False,
                "files": [{"name": name, "sha256": "x"}]}
    _make_manifest_zip(path, manifest, extra_members={name: "x"})
    with pytest.raises(backup.RestoreError, match="Unrecognised"):
        backup.validate_backup_zip(path)


# ── nothing Spooler keeps in DATA_DIR is left out by mistake ─────────────────

def _names_written_in_data_dir() -> set:
    """Every name the code puts directly under DATA_DIR: DATA_DIR / "x" and
    DATA_DIR / f"x{...}y" (the {...} part becomes *), in every module."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    pattern = re.compile(r"""DATA_DIR\s*/\s*(f?)(["'])([^"']+)\2""")
    names = set()
    for py in root.rglob("*.py"):
        rel = py.relative_to(root).parts
        if rel[0] in ("tests", "venv", ".venv", "scripts") or "site-packages" in rel:
            continue
        for fstring, _, name in pattern.findall(py.read_text(encoding="utf-8")):
            names.add(re.sub(r"\{[^}]*\}", "*", name) if fstring else name)
    return names


def _covered(name: str) -> bool:
    import fnmatch
    if name in backup.BACKUP_FILES or any(fnmatch.fnmatch(name, ex) for ex in backup.BACKUP_EXCLUDED):
        return True
    folder = name + "/"           # a folder: covered when files in it are backed up or it is excluded
    return (folder in backup.BACKUP_EXCLUDED
            or any(f.startswith(folder) for f in backup.BACKUP_FILES)
            or any(p.pattern.startswith(folder) for p, _ in backup.OPTIONAL_FILES))


def test_every_file_spooler_writes_in_data_dir_is_backed_up_or_left_out_on_purpose():
    """When a feature gets its own file in DATA_DIR, add it to BACKUP_FILES,
    OPTIONAL_FILES or BACKUP_EXCLUDED (with the reason) in backup.py."""
    names = _names_written_in_data_dir()
    assert {"printers.json", "users.json", "queue", "cc2_serial_*.txt"} <= names   # the scan itself works
    missing = sorted(n for n in names if not _covered(n))
    assert missing == [], f"Not in the backup and not left out on purpose: {missing}"



# ── the 3.x store in the zip ────────────────────────────────────────────────

def test_the_backup_snapshots_the_store():
    import sqlite3

    import printaccount
    from printaccount import PrintAccounting

    persistence.append_history({"id": "a" * 32, "filename": "a.gcode", "printer_id": "p1"})
    printaccount.save_active("p1", PrintAccounting(filename="running.gcode"))
    zip_path = persistence.DATA_DIR / "b.zip"

    manifest = backup.create_backup_zip(zip_path, include_secrets=True)

    assert "spooler.db" in {f["name"] for f in manifest["files"]}
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read("spooler.db")
    copy = persistence.DATA_DIR / "snapshot.db"
    copy.write_bytes(raw)
    with sqlite3.connect(copy) as conn:
        states = [row[0] for row in conn.execute("SELECT state FROM prints ORDER BY seq")]
    assert states == ["finished", "running"]


def test_restore_opens_the_restored_store():
    import ledger
    import printaccount
    from printaccount import PrintAccounting

    persistence.append_history({"id": "a" * 32, "filename": "old.gcode", "printer_id": "p1"})
    ledger.add("a" * 32, "p1", 7, 1.0, 30.0)
    printaccount.save_active("p1", PrintAccounting(filename="old.gcode"))
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    persistence.append_history({"id": "b" * 32, "filename": "new.gcode", "printer_id": "p1"})
    backup.restore_from_zip(zip_path)

    assert [e["id"] for e in persistence.load_history()] == ["a" * 32]
    assert [e["id"] for e in ledger.all_entries()] == ["a" * 32 + ":7"]
    assert printaccount.load_active("p1") is None          # the restored running row is dropped


def test_restoring_a_2x_backup_does_not_import_a_stale_local_running_print():
    import printaccount
    from printaccount import PrintAccounting

    _write("history.json", [{"id": "h" * 32, "filename": "old.gcode"}])
    zip_path = persistence.DATA_DIR / "old.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    persistence.ACTIVE_FILE.write_text(json.dumps({
        "p1": PrintAccounting(filename="stale.gcode").to_dict()}))

    backup.restore_from_zip(zip_path)

    assert printaccount.migrate_active_prints() == 0
    assert printaccount.load_active("p1") is None


def test_restoring_a_2x_backup_drops_the_store():
    _write("history.json", [{"id": "h" * 32, "filename": "old.gcode"}])
    zip_path = persistence.DATA_DIR / "old.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)     # no store exists yet: a 2.x backup

    persistence.append_history({"id": "n" * 32, "filename": "new.gcode"})
    assert (persistence.DATA_DIR / "spooler.db").exists()

    backup.restore_from_zip(zip_path)

    # The database is rebuilt from the restored JSON; the newer print is gone.
    assert [e["id"] for e in persistence.load_history()] == ["h" * 32]


# ── plugin data, secrets and the instance key (#144 §7) ─────────────────────

def _plugin_data_secret(plugin_id="example"):
    from plugins import data as plugin_data
    from plugins import manifest as plugin_manifest

    d = persistence.DATA_DIR / "plugins" / plugin_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.py").write_text("def setup(core):\n    pass\n")
    (d / "plugin.toml").write_text(
        f'id = "{plugin_id}"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        '[settings]\nschema = 1\n'
        '[[settings.fields]]\nkey = "token"\ntype = "password"\nlabel = "Token"\n')
    spec = plugin_manifest.load(d).settings
    return plugin_data.PluginData(plugin_id, spec)


def test_plugin_data_and_the_instance_key_are_in_a_backup():
    data = _plugin_data_secret()
    data.set_secret("token", "s3cret-value")
    data.storage_set("prefs", {"a": 1})
    files = data.storage_path("cache/a.bin")
    files.parent.mkdir(parents=True, exist_ok=True)
    files.write_bytes(b"binary-data")
    zip_path = persistence.DATA_DIR / "b.zip"

    manifest = backup.create_backup_zip(zip_path, include_secrets=True)

    names = {f["name"] for f in manifest["files"]}
    assert {
        "instance.key",
        "plugin-data/example/secrets.json",
        "plugin-data/example/storage.json",
        "plugin-data/example/files/cache/a.bin",
    } <= names
    assert manifest["includes_plugin_secrets"] is True
    with zipfile.ZipFile(zip_path) as zf:
        assert len(zf.read("instance.key")) == 32
        assert zf.read("plugin-data/example/files/cache/a.bin") == b"binary-data"


def test_a_backup_without_plugin_secrets_leaves_the_key_out_but_keeps_the_data():
    data = _plugin_data_secret()
    data.set_secret("token", "s3cret-value")
    zip_path = persistence.DATA_DIR / "b.zip"

    manifest = backup.create_backup_zip(zip_path, include_secrets=True,
                                        include_plugin_secrets=False)

    names = {f["name"] for f in manifest["files"]}
    assert "instance.key" not in names
    assert "plugin-data/example/secrets.json" in names
    assert manifest["includes_plugin_secrets"] is False
    with zipfile.ZipFile(zip_path) as zf:
        assert "s3cret-value" not in zf.read("plugin-data/example/secrets.json").decode()


def test_restore_brings_plugin_data_and_decrypts_with_the_restored_key():
    data = _plugin_data_secret()
    data.set_secret("token", "s3cret-value")
    data.storage_set("prefs", {"a": 1})
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)

    # Change both the data and the key, then restore over them.
    data.set_secret("token", "other-value")
    (persistence.DATA_DIR / "instance.key").unlink()
    data.set_secret("token", "newer-value")

    backup.restore_from_zip(zip_path)

    restored = _plugin_data_secret()
    assert restored.secret("token") == "s3cret-value"
    assert restored.storage_get("prefs") == {"a": 1}
    assert stat.S_IMODE((persistence.DATA_DIR / "instance.key").stat().st_mode) == 0o600
    assert stat.S_IMODE(
        (persistence.DATA_DIR / "plugin-data/example/secrets.json").stat().st_mode) == 0o600


def test_restoring_a_backup_without_the_key_forces_every_secret_to_be_set_again():
    data = _plugin_data_secret()
    data.set_secret("token", "s3cret-value")
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True, include_plugin_secrets=False)
    assert (persistence.DATA_DIR / "instance.key").exists()

    backup.restore_from_zip(zip_path)

    assert not (persistence.DATA_DIR / "instance.key").exists()
    restored = _plugin_data_secret()
    assert restored.secret("token") is None
    token = next(f for f in restored.settings_view()["fields"] if f["key"] == "token")
    assert token["set"] is False and "set it again" in token["error"]


def test_backup_skips_plugin_files_over_the_cap_and_keeps_the_rest(monkeypatch, caplog):
    monkeypatch.setattr(backup, "PLUGIN_MAX_FILES_BYTES", 100)
    data = _plugin_data_secret()
    data.set_secret("token", "s3cret-value")
    data.storage_set("prefs", {"a": 1})
    big = data.storage_path("big.bin")
    big.write_bytes(b"x" * 101)
    zip_path = persistence.DATA_DIR / "b.zip"

    with caplog.at_level("WARNING"):
        manifest = backup.create_backup_zip(zip_path, include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert manifest["skipped"] == [
        {"name": "plugin-data/example/files/", "reason": "over 100 bytes"}]
    assert "plugin-data/example/files/big.bin" not in names
    assert {
        "instance.key",
        "plugin-data/example/secrets.json",
        "plugin-data/example/storage.json",
    } <= names
    assert "Skipped plugin example files/" in caplog.text
    with zipfile.ZipFile(zip_path) as zf:
        assert "plugin-data/example/files/big.bin" not in zf.namelist()
        assert json.loads(zf.read("manifest.json"))["skipped"] == manifest["skipped"]

    # A backup that skips over-cap files still restores, and automatic backups
    # are not stopped by one plugin's files/.
    backup.restore_from_zip(zip_path)
    assert _plugin_data_secret().secret("token") == "s3cret-value"
    assert backup.make_automatic_backup("daily") is not None


@pytest.mark.parametrize("name", [
    "plugin-data/example/files/../x", "plugin-data/example/other.json",
    "plugin-data/Bad/settings.json", "plugin-data/example/files/",
    "plugin-data/example/files/a/../../x", "plugin-data/example/files\\evil",
    "plugin-data/example/nested/settings.json",
])
def test_plugin_data_member_names_outside_the_pattern_are_refused(name):
    path = persistence.DATA_DIR / "b.zip"
    manifest = {"spooler_version": "1.0.0", "created_at": "x", "includes_secrets": False,
                "files": [{"name": name, "sha256": "x"}]}
    _make_manifest_zip(path, manifest, extra_members={name: "x"})
    with pytest.raises(backup.RestoreError, match="Unrecognised"):
        backup.validate_backup_zip(path)


# ── private backup database copies and staging (#274) ──────────────────────

def _make_store_row():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode", "printer_id": "p1"})


def test_a_store_snapshot_is_private_while_it_exists():
    _make_store_row()
    snap_dir = persistence.DATA_DIR / "snapdir"
    snap_dir.mkdir()
    snap = backup._store_snapshot(snap_dir)
    try:
        assert snap is not None
        assert stat.S_IMODE(snap.stat().st_mode) == 0o600
        # VACUUM INTO creates its target itself; its directory is private too.
        assert stat.S_IMODE(snap.parent.stat().st_mode) == 0o700
    finally:
        if snap is not None:
            snap.unlink(missing_ok=True)
            snap.parent.rmdir()


def test_create_backup_zip_leaves_no_snapshot_file_or_directory_behind():
    _make_store_row()
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    assert "spooler.db" in {f["name"] for f in backup.validate_backup_zip(zip_path)["files"]}
    assert list(persistence.DATA_DIR.glob(".backup-db.*")) == []
    assert stat.S_IMODE(zip_path.stat().st_mode) == 0o600


def test_restore_stages_the_database_with_mode_0600(monkeypatch):
    _make_store_row()
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    # A stale staging file must not keep its old permissions when reused.
    stale = persistence.DATA_DIR / "spooler.db.restoring"
    stale.write_bytes(b"old")
    os.chmod(stale, 0o644)

    seen = {}
    real = backup.store.check_restore_file

    def spy(path):
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        return real(path)

    monkeypatch.setattr(backup.store, "check_restore_file", spy)
    backup.restore_from_zip(zip_path)

    assert seen["mode"] == 0o600
    assert stat.S_IMODE((persistence.DATA_DIR / "spooler.db").stat().st_mode) == 0o600
    assert not stale.exists()


def test_the_backups_directory_is_private_and_an_existing_one_is_tightened():
    backup.BACKUP_DIR.mkdir(parents=True)
    os.chmod(backup.BACKUP_DIR, 0o755)
    backup.ensure_backup_dir()
    assert stat.S_IMODE(backup.BACKUP_DIR.stat().st_mode) == 0o700

    backup.BACKUP_DIR.rmdir()
    backup.ensure_backup_dir()
    assert stat.S_IMODE(backup.BACKUP_DIR.stat().st_mode) == 0o700


def test_restore_tightens_an_existing_backups_directory():
    _make_store_row()
    zip_path = persistence.DATA_DIR / "b.zip"
    backup.create_backup_zip(zip_path, include_secrets=True)
    backup.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(backup.BACKUP_DIR, 0o755)
    backup.restore_from_zip(zip_path)
    assert stat.S_IMODE(backup.BACKUP_DIR.stat().st_mode) == 0o700
    for item in backup.BACKUP_DIR.glob("pre-restore-*.zip"):
        assert stat.S_IMODE(item.stat().st_mode) == 0o600
