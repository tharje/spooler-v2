"""The SQLite store: one row per print, and history.json is imported once and
then left alone."""

import json
import sqlite3

import pytest

import persistence
import store


def _rows():
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        return conn.execute("SELECT id, data FROM prints ORDER BY seq").fetchall()


def test_appending_writes_a_row_and_not_the_json_file():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    assert persistence.load_history() == [{"id": "a" * 32, "filename": "a.gcode"}]
    assert len(_rows()) == 1
    assert not persistence.HISTORY_FILE.exists()


def test_legacy_history_is_imported_once_and_left_untouched():
    entries = [{"id": "a" * 32, "filename": "a.gcode"}, {"filename": "old.gcode"}]
    persistence.HISTORY_FILE.write_text(json.dumps(entries))
    before = persistence.HISTORY_FILE.read_text()

    loaded = persistence.load_history()

    assert [e["filename"] for e in loaded] == ["a.gcode", "old.gcode"]
    assert len(loaded[1]["id"]) == 32          # backfilled on import, as the old migration did
    assert persistence.HISTORY_FILE.read_text() == before

    # The import is a one-way door: editing the file afterwards changes nothing.
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "b" * 32, "filename": "b.gcode"}]))
    assert persistence.load_history() == loaded


def test_import_runs_twice_without_duplicating():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}, {"id": "b" * 32}]))
    first = store.import_history(persistence.STORE_FILE, persistence.HISTORY_FILE,
                                 persistence.HISTORY_MAX_ENTRIES)
    second = store.import_history(persistence.STORE_FILE, persistence.HISTORY_FILE,
                                  persistence.HISTORY_MAX_ENTRIES)
    assert (first, second) == (2, 0)
    assert len(_rows()) == 2


def test_update_changes_one_row_and_keeps_the_order():
    for name in ("a", "b", "c"):
        persistence.append_history({"id": name * 32, "filename": name + ".gcode"})

    assert persistence.update_history_entry("b" * 32, {"verdict": "failed"})

    history = persistence.load_history()
    assert [e["filename"] for e in history] == ["a.gcode", "b.gcode", "c.gcode"]
    assert history[1]["verdict"] == "failed"
    assert len(_rows()) == 3


def test_retention_deletes_old_rows(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    for name in ("a", "b", "c"):
        persistence.append_history({"id": name * 32, "filename": name})
    assert [e["filename"] for e in persistence.load_history()] == ["b", "c"]
    assert len(_rows()) == 2


def test_schema_version_is_pinned():
    persistence.load_history()
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


def test_a_newer_schema_is_refused(tmp_path):
    future = tmp_path / "future.db"
    with sqlite3.connect(future) as conn:
        conn.execute(f"PRAGMA user_version={store.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="schema version"):
        store.load_history(future, tmp_path / "history.json", 10)


def test_entries_without_an_id_get_their_own_row():
    persistence.append_history({"filename": "one.gcode"})
    persistence.append_history({"filename": "two.gcode"})
    history = persistence.load_history()
    assert len(history) == 2
    assert len({e["id"] for e in history}) == 2
