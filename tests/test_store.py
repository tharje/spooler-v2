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


# ── the running print ───────────────────────────────────────────────────────

def _acct(print_id, **fields):
    data = {"print_id": print_id, "job_id": "j1", "owner": "sam", "filename": "box.gcode",
            "started_at": 1000.0, "carry_mm": 0.0, "last_raw_mm": 120.0,
            "snapshot_mm": 0.0, "resets": 0, "per_spool": [], "current_spool": None,
            "start_spool": None}
    data.update(fields)
    return data


def _save_running(printer_id, data):
    store.save_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                       persistence.HISTORY_MAX_ENTRIES, printer_id, data)


def test_a_running_print_is_a_row_and_not_history():
    data = _acct("r" * 32)
    _save_running("p1", data)
    assert store.load_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                              persistence.HISTORY_MAX_ENTRIES, "p1") == data
    assert persistence.load_history() == []
    assert len(_rows()) == 1


def test_saving_again_replaces_the_previous_running_row_for_that_printer():
    _save_running("p1", _acct("a" * 32))
    _save_running("p1", _acct("b" * 32, last_raw_mm=250.0))
    assert store.load_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                              persistence.HISTORY_MAX_ENTRIES, "p1")["print_id"] == "b" * 32
    assert len(_rows()) == 1


def test_a_finished_print_replaces_the_running_row():
    print_id = "r" * 32
    _save_running("p1", _acct(print_id))
    persistence.append_history({"id": print_id, "printer_id": "p1", "filename": "box.gcode",
                                "end_state": "complete"})
    assert store.load_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                              persistence.HISTORY_MAX_ENTRIES, "p1") is None
    assert [e["id"] for e in persistence.load_history()] == [print_id]


def test_clearing_running_leaves_history_alone():
    persistence.append_history({"id": "h" * 32, "filename": "done.gcode"})
    _save_running("p1", _acct("r" * 32))
    store.clear_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                        persistence.HISTORY_MAX_ENTRIES, "p1")
    assert store.load_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                              persistence.HISTORY_MAX_ENTRIES, "p1") is None
    assert len(persistence.load_history()) == 1


def test_running_rows_do_not_count_toward_retention(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 1)
    _save_running("p1", _acct("r" * 32))
    persistence.append_history({"id": "a" * 32, "filename": "a"})
    persistence.append_history({"id": "b" * 32, "filename": "b"})
    assert [e["id"] for e in persistence.load_history()] == ["b" * 32]
    assert store.load_running(persistence.STORE_FILE, persistence.HISTORY_FILE,
                              persistence.HISTORY_MAX_ENTRIES, "p1")["print_id"] == "r" * 32


def test_a_running_row_is_found_by_print_id():
    _save_running("p1", _acct("r" * 32))
    found = store.load_running_by_id(persistence.STORE_FILE, persistence.HISTORY_FILE,
                                     persistence.HISTORY_MAX_ENTRIES, "r" * 32)
    assert found[0] == "p1" and found[1]["print_id"] == "r" * 32
    assert store.load_running_by_id(persistence.STORE_FILE, persistence.HISTORY_FILE,
                                    persistence.HISTORY_MAX_ENTRIES, "nope") is None


def test_a_version_1_store_is_migrated(tmp_path):
    db = tmp_path / "v1.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta(key, value) VALUES ('history_imported', '1');
            INSERT INTO prints(id, data) VALUES ('a', '{"id": "a", "printer_id": "p1"}');
            """
        )
        conn.execute("PRAGMA user_version=1")
        conn.commit()

    history = store.load_history(db, tmp_path / "history.json", 1000)

    assert history == [{"id": "a", "printer_id": "p1"}]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert conn.execute("SELECT printer_id, state FROM prints").fetchone() == ("p1", "finished")
