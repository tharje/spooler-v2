"""The SQLite store: one row per print, and history.json is imported once and
then left alone."""

import json
import sqlite3
from pathlib import Path

import pytest

import ledger
import persistence
import store


def _rows():
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        return conn.execute("SELECT id, data FROM prints ORDER BY seq").fetchall()


def test_appending_writes_a_row_and_not_the_json_file():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    assert persistence.load_history() == [{"id": "a" * 32, "filename": "a.gcode", "revision": 0}]
    assert len(_rows()) == 1
    assert not persistence.HISTORY_FILE.exists()


def test_legacy_history_is_imported_and_left_untouched():
    entries = [{"id": "a" * 32, "filename": "a.gcode"}, {"filename": "old.gcode"}]
    persistence.HISTORY_FILE.write_text(json.dumps(entries))
    before = persistence.HISTORY_FILE.read_text()

    loaded = persistence.load_history()

    assert [e["filename"] for e in loaded] == ["a.gcode", "old.gcode"]
    assert len(loaded[1]["id"]) == 32          # backfilled on import, as the old migration did
    assert persistence.HISTORY_FILE.read_text() == before


def _restarted() -> store.Store:
    """A fresh store object, the way the next start opens the same files."""
    return store.Store(persistence.STORE_FILE, persistence.HISTORY_FILE,
                       persistence.LEDGER_FILE, persistence.ACTIVE_FILE,
                       persistence.HISTORY_MAX_ENTRIES)


def test_new_entries_from_a_2x_downgrade_are_imported_without_overwriting():
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "a" * 32, "filename": "a.gcode"},
        {"filename": "old.gcode"},
    ]))
    imported = persistence.load_history()
    assert [e["filename"] for e in imported] == ["a.gcode", "old.gcode"]

    # 2.x ran on the exported file: it appended b and edited a (which must not
    # overwrite what 3.x has), while old's id stays deterministic.
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "a" * 32, "filename": "a-edited-in-2x.gcode"},
        {"filename": "old.gcode"},
        {"id": "b" * 32, "filename": "b.gcode"},
    ]))

    after = _restarted().load_history()

    assert [e["filename"] for e in after] == ["a.gcode", "old.gcode", "b.gcode"]
    assert [e["id"] for e in after[:2]] == [e["id"] for e in imported]


def test_new_entries_without_ids_are_imported_without_duplicating():
    persistence.HISTORY_FILE.write_text(json.dumps([{"filename": "old.gcode"}]))
    assert len(persistence.load_history()) == 1

    persistence.HISTORY_FILE.write_text(json.dumps([
        {"filename": "old.gcode"}, {"filename": "new.gcode"},
    ]))

    after = _restarted().load_history()
    assert [e["filename"] for e in after] == ["old.gcode", "new.gcode"]
    assert all(len(e["id"]) == 32 for e in after)


def test_a_store_from_before_the_digest_still_picks_up_a_new_entry():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}]))
    persistence.load_history()
    # A released store had the import flag and nothing else.
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        conn.execute("DELETE FROM meta WHERE key != 'history_imported'")

    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}, {"id": "b" * 32}]))

    assert [e["id"] for e in _restarted().load_history()] == ["a" * 32, "b" * 32]


def test_a_history_file_that_appears_after_the_first_start_is_imported():
    assert persistence.load_history() == []
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}]))

    assert [e["id"] for e in _restarted().load_history()] == ["a" * 32]


def test_a_reimport_respects_the_history_cap(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "a" * 32}, {"id": "b" * 32},
    ]))
    assert [e["id"] for e in persistence.load_history()] == ["a" * 32, "b" * 32]

    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "a" * 32}, {"id": "b" * 32}, {"id": "c" * 32},
    ]))

    assert [e["id"] for e in _restarted().load_history()] == ["b" * 32, "c" * 32]


def test_a_reimport_keeps_the_newest_prints_by_time_not_insertion_order(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    persistence.append_history({"id": "b" * 32, "timestamp": "2026-10-06T09:00:00"})
    persistence.append_history({"id": "c" * 32, "timestamp": "2026-10-07T09:00:00"})

    # 2.x's stale file ends with an old print. It must not push b out just
    # because its row got the newest seq during the merge.
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "b" * 32, "timestamp": "2026-10-06T09:00:00"},
        {"id": "c" * 32, "timestamp": "2026-10-07T09:00:00"},
        {"id": "a" * 32, "timestamp": "2026-10-01T09:00:00"},
    ]))

    assert [e["id"] for e in _restarted().load_history()] == ["b" * 32, "c" * 32]


def test_a_rerun_import_then_append_evicts_and_orders_by_print_time(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 3)
    persistence.append_history({"id": "b" * 32, "timestamp": "2026-10-06T09:00:00"})
    persistence.append_history({"id": "c" * 32, "timestamp": "2026-10-07T09:00:00"})

    # A stale older print comes back from 2.x's history.json.
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"id": "a" * 32, "timestamp": "2026-10-01T09:00:00"},
    ]))
    restarted = _restarted()

    # A new print then goes over the cap: the oldest by print time (A) must
    # be evicted, not B just because A's row has the newest seq.
    restarted.append_history({"id": "d" * 32, "timestamp": "2026-10-08T09:00:00"})

    assert [e["id"] for e in restarted.load_history()] == ["b" * 32, "c" * 32, "d" * 32]
    assert [e["id"] for e in restarted.recent_history(3)] == ["d" * 32, "c" * 32, "b" * 32]


def test_print_time_order_puts_entries_without_a_time_last():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    persistence.append_history({"id": "b" * 32, "filename": "b.gcode",
                                "timestamp": "2026-10-06T09:00:00"})
    persistence.append_history({"id": "c" * 32, "filename": "c.gcode"})

    assert [e["id"] for e in persistence.load_history()] == ["b" * 32, "a" * 32, "c" * 32]
    assert [e["id"] for e in persistence.get_store().recent_history(3)] == [
        "b" * 32, "c" * 32, "a" * 32]


def test_rewriting_an_unchanged_file_does_not_import_again():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}]))
    store_ = persistence.get_store()
    assert store_.import_history() == 1

    persistence.HISTORY_FILE.write_text(persistence.HISTORY_FILE.read_text())

    assert store_.import_history() == 0


def test_a_legacy_stat_shortcut_does_not_hide_new_entries():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}]))
    persistence.load_history()
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}, {"id": "b" * 32}]))

    # The removed shortcut looked at this row. Write the new file's stat into
    # it: the old code would call the file unchanged, the digest must not.
    st = persistence.HISTORY_FILE.stat()
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('history_imported_stat', ?)",
                     (f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}",))

    assert [e["id"] for e in _restarted().load_history()] == ["a" * 32, "b" * 32]


def test_a_corrupt_file_after_the_import_is_retried_not_flagged():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}]))
    assert [e["id"] for e in persistence.load_history()] == ["a" * 32]

    persistence.HISTORY_FILE.write_text("{not json")
    assert [e["id"] for e in _restarted().load_history()] == ["a" * 32]

    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}, {"id": "b" * 32}]))
    assert [e["id"] for e in _restarted().load_history()] == ["a" * 32, "b" * 32]


def test_import_runs_twice_without_duplicating():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32}, {"id": "b" * 32}]))
    first = persistence.get_store().import_history()
    second = persistence.get_store().import_history()
    assert (first, second) == (2, 0)
    assert len(_rows()) == 2


def test_open_store_runs_the_one_time_history_and_ledger_imports():
    persistence.HISTORY_FILE.write_text(json.dumps([{"id": "a" * 32, "filename": "a.gcode"}]))
    old = {"id": "h" * 32 + ":7", "history_id": "h" * 32, "printer_id": "p1", "spool_id": 7,
           "grams": 12.5, "mm": 400.0, "created_at": 1000, "status": "pending", "attempts": 0,
           "last_error": None, "sent_at": None, "next_try_at": 0, "location": "Workshop",
           "note": None}
    persistence.LEDGER_FILE.write_text(json.dumps([old]))

    persistence.open_store()

    assert [e["filename"] for e in persistence.load_history()] == ["a.gcode"]
    assert ledger.get(old["id"]) == {**old, "job_id": None, "check": None, "moved_to": None}


def test_reimport_after_a_lost_flag_does_not_duplicate_entries_without_ids():
    persistence.HISTORY_FILE.write_text(json.dumps([{"filename": "old.gcode"}]))
    assert len(persistence.load_history()) == 1

    with sqlite3.connect(persistence.STORE_FILE) as conn:
        conn.execute("DELETE FROM meta WHERE key = 'history_imported'")

    # A restart opens the store again, now without the flag.
    restarted = store.Store(persistence.STORE_FILE, persistence.HISTORY_FILE,
                            persistence.LEDGER_FILE, persistence.ACTIVE_FILE,
                            persistence.HISTORY_MAX_ENTRIES)
    assert len(restarted.load_history()) == 1


def test_update_changes_one_row_and_keeps_the_order():
    for name in ("a", "b", "c"):
        persistence.append_history({"id": name * 32, "filename": name + ".gcode"})

    assert persistence.update_history_entry("b" * 32, {"verdict": "failed"})

    history = persistence.load_history()
    assert [e["filename"] for e in history] == ["a.gcode", "b.gcode", "c.gcode"]
    assert history[1]["verdict"] == "failed" and history[1]["revision"] == 1
    assert len(_rows()) == 3


def test_reappending_a_finished_print_updates_it_in_place():
    for name in ("a", "b"):
        persistence.append_history({"id": name * 32, "filename": name + ".gcode"})
    persistence.append_history({"id": "a" * 32, "filename": "a-retried.gcode"})

    history = persistence.load_history()
    assert [e["filename"] for e in history] == ["a-retried.gcode", "b.gcode"]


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
        _for(future, tmp_path).load_history()


def test_check_restore_file_accepts_a_real_store_and_refuses_damage_and_newer_schemas(tmp_path):
    persistence.load_history()
    store.check_restore_file(persistence.STORE_FILE)          # no raise

    damaged = tmp_path / "damaged.db"
    damaged.write_bytes(b"this is not a database")
    with pytest.raises(ValueError, match="damaged"):
        store.check_restore_file(damaged)

    newer = tmp_path / "newer.db"
    with sqlite3.connect(newer) as conn:
        conn.execute(f"PRAGMA user_version={store.SCHEMA_VERSION + 1}")
        conn.execute("CREATE TABLE prints (id TEXT)")
    with pytest.raises(ValueError, match="newer"):
        store.check_restore_file(newer)


def test_entries_without_an_id_get_their_own_row():
    persistence.append_history({"filename": "one.gcode"})
    persistence.append_history({"filename": "two.gcode"})
    history = persistence.load_history()
    assert len(history) == 2
    assert len({e["id"] for e in history}) == 2


# ── querying the history ────────────────────────────────────────────────────

def _query_fixture():
    entries = [
        {"id": "a" * 32, "printer_id": "p1", "filename": "Cube.gcode", "reference": "042",
         "material": "PLA", "timestamp": "2026-10-05T09:00:00", "end_state": "complete"},
        {"id": "b" * 32, "printer_id": "p2", "filename": "box.gcode", "reference": "7",
         "material": "PETG", "timestamp": "2026-10-06T10:00:00", "end_state": "error"},
        {"id": "c" * 32, "printer_id": "p1", "filename": "old.gcode", "completed": False,
         "timestamp": "2026-10-06T23:30:00"},
        {"id": "d" * 32, "printer_id": None, "filename": "ancient.gcode"},
        {"id": "e" * 32, "printer_id": None, "filename": "unattributed.gcode",
         "timestamp": "2026-10-05T12:00:00", "end_state": "complete"},
    ]
    for entry in entries:
        persistence.append_history(entry)
    return entries


def test_query_filters_and_order():
    _query_fixture()
    cases = [
        ({}, ["a" * 32, "e" * 32, "b" * 32, "c" * 32]),
        ({"printer_id": "p1"}, ["a" * 32, "c" * 32]),
        ({"from_ts": "2026-10-06", "to_ts": "2026-10-06"}, ["b" * 32, "c" * 32]),
        ({"result": "cancelled"}, ["c" * 32]),
        ({"material": "PETG"}, ["b" * 32]),
        ({"text": "cube"}, ["a" * 32]),
        ({"reference": "7"}, ["b" * 32]),
        ({"ended_after": "2026-10-06T09:00:00"}, ["b" * 32, "c" * 32]),
        ({"ended_after": "2026-10-06T10:00:00"}, ["b" * 32, "c" * 32]),
        ({"newest_first": True}, ["c" * 32, "b" * 32, "e" * 32, "a" * 32]),
        ({"newest_first": True, "limit": 1}, ["c" * 32]),
    ]
    for kwargs, expected in cases:
        assert [e["id"] for e in persistence.query_history(**kwargs)] == expected, kwargs


def test_query_text_escapes_like_wildcards():
    rows = [
        ("1" * 32, "100% done.gcode"),
        ("2" * 32, "1000 done.gcode"),
        ("3" * 32, "a_b.gcode"),
        ("4" * 32, "axb.gcode"),
        ("5" * 32, "back\\slash.gcode"),
    ]
    for print_id, filename in rows:
        persistence.append_history({"id": print_id, "filename": filename,
                                    "timestamp": "2026-10-05T09:00:00"})

    assert [e["id"] for e in persistence.query_history(text="100%")] == ["1" * 32]
    assert [e["id"] for e in persistence.query_history(text="a_b")] == ["3" * 32]
    assert [e["id"] for e in persistence.query_history(text="back\\slash")] == ["5" * 32]


@pytest.mark.parametrize("kwargs", [
    {"from_ts": "banana"},
    {"to_ts": "banana"},
    {"ended_after": "banana"},
])
def test_query_rejects_unreadable_bounds(kwargs):
    with pytest.raises(ValueError):
        persistence.query_history(**kwargs)


def test_a_non_object_history_row_is_skipped():
    persistence.load_history()
    with sqlite3.connect(persistence.STORE_FILE) as conn:
        conn.execute("INSERT INTO prints(id, state, data) VALUES ('bad1', 'finished', 'null')")
        conn.execute("INSERT INTO prints(id, state, data) VALUES ('bad2', 'finished', '[]')")

    assert persistence.load_history() == []


def test_query_result_and_stats_agree_on_old_entry_end_states():
    import stats
    ts = "2026-10-05T09:00:00"
    persistence.append_history({"id": "1" * 32, "filename": "ok.gcode",
                                "timestamp": ts, "completed": True})
    persistence.append_history({"id": "2" * 32, "filename": "stopped.gcode",
                                "timestamp": ts, "completed": False})
    persistence.append_history({"id": "3" * 32, "filename": "failed.gcode",
                                "timestamp": ts, "end_state": "error", "completed": True})

    rows = persistence.query_history()
    assert stats.compute_stats(rows)["results"] == {
        "complete": 1, "cancelled": 1, "error": 1}
    assert [e["id"] for e in persistence.query_history(result="complete")] == ["1" * 32]
    assert [e["id"] for e in persistence.query_history(result="cancelled")] == ["2" * 32]
    assert [e["id"] for e in persistence.query_history(result="error")] == ["3" * 32]


def test_query_page_counts_and_slices_in_the_store():
    _query_fixture()
    rows, total = persistence.query_history_page(newest_first=True, limit=1, offset=1)
    assert total == 4 and [e["id"] for e in rows] == ["b" * 32]
    rows, total = persistence.query_history_page(printer_ids={"p2"}, limit=10)
    assert total == 2 and [e["id"] for e in rows] == ["e" * 32, "b" * 32]
    rows, total = persistence.query_history_page(printer_ids=set(), limit=10)
    assert total == 1 and [e["id"] for e in rows] == ["e" * 32]


def test_load_history_filters_by_visible_printers_in_the_store():
    _query_fixture()
    assert [e["id"] for e in persistence.load_history(printer_ids={"p2"})] == [
        "e" * 32, "b" * 32, "d" * 32]
    assert [e["id"] for e in persistence.load_history(printer_ids=set())] == [
        "e" * 32, "d" * 32]
    assert persistence.history_printer_ids() == {"p1", "p2"}


def test_query_text_search_folds_non_ascii_case():
    print_id = "a" * 32
    persistence.append_history({"id": print_id, "filename": "Ørken-Æble-Å.gcode",
                                "reference": "Straße", "timestamp": "2026-10-05T09:00:00"})

    for query in ("ørken", "ØRKEN", "æble", "ÆBLE", "å", "Å"):
        assert [e["id"] for e in persistence.query_history(text=query)] == [print_id], query
    assert [e["id"] for e in persistence.query_history(text="strasse")] == [print_id]


def test_query_by_visible_set_keeps_entries_without_a_printer():
    _query_fixture()
    assert [e["id"] for e in persistence.query_history(printer_ids={"p2"})] == [
        "e" * 32, "b" * 32]
    assert [e["id"] for e in persistence.query_history(printer_ids=set())] == ["e" * 32]


def test_the_query_columns_follow_an_update():
    print_id = "a" * 32
    persistence.append_history({"id": print_id, "printer_id": "p1", "filename": "old.gcode",
                                "reference": "1", "material": "PLA", "end_state": "complete",
                                "timestamp": "2026-10-05T09:00:00"})

    assert [e["id"] for e in persistence.query_history(material="PLA")] == [print_id]

    assert persistence.update_history_entry(print_id, {
        "filename": "new.gcode", "reference": "9", "material": "ABS", "end_state": "error"})

    assert [e["id"] for e in persistence.query_history(material="ABS")] == [print_id]
    assert [e["id"] for e in persistence.query_history(result="error")] == [print_id]
    assert [e["id"] for e in persistence.query_history(text="new")] == [print_id]
    assert [e["id"] for e in persistence.query_history(reference="9")] == [print_id]
    assert persistence.query_history(material="PLA") == []


def test_a_version_3_store_is_backfilled_for_queries(tmp_path):
    db = tmp_path / "v3.db"
    entry = {"id": "a", "printer_id": "p1", "timestamp": "2026-10-05T09:00:00",
             "end_state": "error", "filename": "x.gcode", "material": "PLA"}
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE ledger (
                id TEXT PRIMARY KEY, history_id TEXT NOT NULL, printer_id TEXT,
                spool_id INTEGER, grams REAL NOT NULL, mm REAL NOT NULL, created_at INTEGER,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                sent_at INTEGER, next_try_at INTEGER, location TEXT, note TEXT
            );
            INSERT INTO meta(key, value) VALUES ('history_imported', '1');
            """
        )
        conn.execute("INSERT INTO prints(id, printer_id, state, data) VALUES (?, ?, ?, ?)",
                     ("a", "p1", "finished", json.dumps(entry)))
        conn.execute("PRAGMA user_version=3")
        conn.commit()

    assert [e["id"] for e in _for(db, tmp_path).query(printer_id="p1", result="error")] == ["a"]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert conn.execute(
            "SELECT result, filename, material FROM prints").fetchone() == ("error", "x.gcode", "PLA")


# ── the running print ───────────────────────────────────────────────────────

def _acct(print_id, **fields):
    data = {"print_id": print_id, "job_id": "j1", "owner": "sam", "filename": "box.gcode",
            "started_at": 1000.0, "carry_mm": 0.0, "last_raw_mm": 120.0,
            "snapshot_mm": 0.0, "resets": 0, "per_spool": [], "current_spool": None,
            "start_spool": None}
    data.update(fields)
    return data


def _for(db_path, tmp_path):
    return store.Store(db_path, tmp_path / "history.json", tmp_path / "ledger.json",
                       tmp_path / "active_prints.json", 1000)


def _save_running(printer_id, data):
    persistence.get_store().save_running(printer_id, data)


def test_a_write_waits_for_a_restore_without_a_timeout(monkeypatch):
    import threading

    waits = []
    real_wait = store._restore_done.wait

    def spy(timeout=None):
        waits.append(timeout)
        return real_wait(timeout=0.01)     # quick tick for the test; _locked_store asked for no timeout

    monkeypatch.setattr(store._restore_done, "wait", spy)
    store.suspend()
    result = []

    def write():
        persistence.append_history({"id": "a" * 32, "filename": "restored.gcode"})
        result.append("written")

    thread = threading.Thread(target=write)
    thread.start()
    thread.join(timeout=0.05)
    assert thread.is_alive() and result == []
    store.resume()
    thread.join(timeout=5)
    assert not thread.is_alive() and result == ["written"]
    assert waits and all(timeout is None for timeout in waits)


def test_a_write_waits_for_a_restore_to_finish():
    import threading

    store.suspend()
    results = []

    def write():
        try:
            persistence.append_history({"id": "a" * 32, "filename": "during-restore.gcode"})
            results.append("written")
        except Exception as e:
            results.append(e)

    thread = threading.Thread(target=write)
    thread.start()
    thread.join(timeout=0.2)
    assert thread.is_alive() and results == []      # waiting, not failed

    store.resume()
    thread.join(timeout=5)
    assert not thread.is_alive() and results == ["written"]
    assert persistence.load_history()[0]["filename"] == "during-restore.gcode"


def test_a_2x_running_print_is_imported_once_and_the_file_is_kept():
    import printaccount
    from printaccount import PrintAccounting

    old = PrintAccounting(filename="running.gcode").to_dict()
    persistence.ACTIVE_FILE.write_text(json.dumps({"p1": old}))

    assert printaccount.migrate_active_prints() == 1
    assert printaccount.migrate_active_prints() == 0
    loaded = printaccount.load_active("p1")
    assert loaded is not None and loaded.filename == "running.gcode"
    assert persistence.ACTIVE_FILE.exists()          # left alone, like history.json


def test_a_2x_running_print_does_not_replace_a_newer_3x_one():
    import printaccount
    from printaccount import PrintAccounting

    printaccount.save_active("p1", PrintAccounting(filename="newer.gcode"))
    old = PrintAccounting(filename="old.gcode").to_dict()
    persistence.ACTIVE_FILE.write_text(json.dumps({"p1": old}))

    assert printaccount.migrate_active_prints() == 0
    loaded = printaccount.load_active("p1")
    assert loaded is not None and loaded.filename == "newer.gcode"


def test_a_corrupt_active_prints_file_is_retried_next_start():
    import printaccount
    from printaccount import PrintAccounting

    persistence.ACTIVE_FILE.write_text("{not json")
    assert printaccount.migrate_active_prints() == 0

    persistence.ACTIVE_FILE.write_text(json.dumps({
        "p1": PrintAccounting(filename="running.gcode").to_dict()}))
    assert printaccount.migrate_active_prints() == 1


def test_an_unreadable_active_prints_file_is_retried_not_fatal():
    import printaccount
    from printaccount import PrintAccounting

    persistence.ACTIVE_FILE.write_bytes(b"\xff\xfe not utf-8")
    assert printaccount.migrate_active_prints() == 0

    persistence.ACTIVE_FILE.write_text(json.dumps({
        "p1": PrintAccounting(filename="running.gcode").to_dict()}))
    assert printaccount.migrate_active_prints() == 1


def test_an_active_prints_file_appearing_after_a_fresh_start_is_imported():
    import printaccount
    from printaccount import PrintAccounting

    assert printaccount.migrate_active_prints() == 0       # fresh 3.x install, no file
    persistence.ACTIVE_FILE.write_text(json.dumps({
        "p1": PrintAccounting(filename="from-2x.gcode").to_dict()}))

    assert printaccount.migrate_active_prints() == 1
    assert printaccount.load_active("p1").filename == "from-2x.gcode"


def test_an_active_import_skipped_by_an_id_conflict_is_not_marked_done():
    import printaccount
    from printaccount import PrintAccounting

    old = PrintAccounting(filename="running.gcode").to_dict()
    persistence.append_history({"id": old["print_id"], "filename": "done.gcode"})
    persistence.ACTIVE_FILE.write_text(json.dumps({"p1": old}))
    assert printaccount.migrate_active_prints() == 0

    persistence.ACTIVE_FILE.write_text(json.dumps({
        "p1": PrintAccounting(filename="retry.gcode").to_dict()}))
    assert printaccount.migrate_active_prints() == 1


def test_an_edited_idless_history_entry_is_not_duplicated():
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"filename": "old.gcode", "timestamp": "2026-01-01T09:00:00"}]))
    assert len(persistence.load_history()) == 1

    persistence.HISTORY_FILE.write_text(json.dumps([
        {"filename": "old.gcode", "timestamp": "2026-01-01T09:00:00",
         "reference": "42", "verdict": "ok"}]))

    after = _restarted().load_history()
    assert len(after) == 1 and after[0]["filename"] == "old.gcode"


def test_after_restore_refuses_corrupt_legacy_files(tmp_path):
    bad = tmp_path / "history.json"
    bad.write_text("{not json")
    with pytest.raises(ValueError, match=r"history\.json"):
        store.after_restore(persistence.STORE_FILE, history_file=bad, max_entries=10)
    bad_ledger = tmp_path / "spoolman_ledger.json"
    bad_ledger.write_text("{not json")
    with pytest.raises(ValueError, match=r"spoolman_ledger\.json"):
        store.after_restore(persistence.STORE_FILE, ledger_file=bad_ledger)
    # Even a store that already imported the ledger refuses a corrupt one on restore.
    persistence.get_store().import_ledger()
    with pytest.raises(ValueError, match=r"spoolman_ledger\.json"):
        store.after_restore(persistence.STORE_FILE, ledger_file=bad_ledger)


def test_a_running_print_is_a_row_and_not_history():
    data = _acct("r" * 32)
    _save_running("p1", data)
    assert persistence.get_store().load_running("p1") == data
    assert persistence.load_history() == []
    assert len(_rows()) == 1


def test_saving_again_replaces_the_previous_running_row_for_that_printer():
    _save_running("p1", _acct("a" * 32))
    _save_running("p1", _acct("b" * 32, last_raw_mm=250.0))
    assert persistence.get_store().load_running("p1")["print_id"] == "b" * 32
    assert len(_rows()) == 1


def test_a_finished_print_replaces_the_running_row():
    print_id = "r" * 32
    _save_running("p1", _acct(print_id))
    persistence.append_history({"id": print_id, "printer_id": "p1", "filename": "box.gcode",
                                "end_state": "complete"})
    assert persistence.get_store().load_running("p1") is None
    assert [e["id"] for e in persistence.load_history()] == [print_id]


def test_a_stale_save_for_a_finished_print_does_not_delete_the_live_running_row():
    persistence.append_history({"id": "o" * 32, "printer_id": "p1", "filename": "old.gcode"})
    _save_running("p1", _acct("n" * 32, filename="new.gcode"))
    _save_running("p1", _acct("o" * 32, filename="old.gcode"))   # late save for the finished print
    loaded = persistence.get_store().load_running("p1")
    assert loaded is not None and loaded["print_id"] == "n" * 32
    assert persistence.get_history_entry("o" * 32)["filename"] == "old.gcode"


def test_clearing_running_leaves_history_alone():
    persistence.append_history({"id": "h" * 32, "filename": "done.gcode"})
    _save_running("p1", _acct("r" * 32))
    persistence.get_store().clear_running("p1", "r" * 32)
    assert persistence.get_store().load_running("p1") is None
    assert len(persistence.load_history()) == 1


def test_clearing_running_by_print_id_leaves_a_newer_print_alone():
    _save_running("p1", _acct("n" * 32))
    persistence.get_store().clear_running("p1", "o" * 32)     # an older print's finish
    assert persistence.get_store().load_running("p1")["print_id"] == "n" * 32


def test_running_rows_do_not_count_toward_retention(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 1)
    _save_running("p1", _acct("r" * 32))
    persistence.append_history({"id": "a" * 32, "filename": "a"})
    persistence.append_history({"id": "b" * 32, "filename": "b"})
    assert [e["id"] for e in persistence.load_history()] == ["b" * 32]
    assert persistence.get_store().load_running("p1")["print_id"] == "r" * 32


def test_a_running_row_is_found_by_print_id():
    _save_running("p1", _acct("r" * 32))
    found = persistence.get_store().load_running_by_id("r" * 32)
    assert found[0] == "p1" and found[1]["print_id"] == "r" * 32
    assert persistence.get_store().load_running_by_id("nope") is None


def test_an_interrupted_migration_rolls_back_instead_of_bricking_the_store(tmp_path, monkeypatch):
    db = tmp_path / "v1-interrupted.db"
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

    real_project = store._project

    def fail_v3(entry):
        raise RuntimeError("simulated crash in the v3 backfill")

    monkeypatch.setattr(store, "_project", fail_v3)
    with pytest.raises(RuntimeError, match="simulated crash"):
        _for(db, tmp_path).load_history()

    # The failed chain rolled back as one unit: still a clean version 1 store.
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        columns = {row[1] for row in conn.execute("PRAGMA table_info(prints)")}
        assert "printer_id" not in columns and "state" not in columns
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ledger'").fetchone() is None

    # The next start retries from version 1 and completes.
    monkeypatch.setattr(store, "_project", real_project)
    assert _for(db, tmp_path).load_history() == [{"id": "a", "printer_id": "p1"}]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert conn.execute("SELECT printer_id, state FROM prints").fetchone() == ("p1", "finished")


def test_a_half_migrated_v1_store_completes_without_duplicate_columns(tmp_path):
    # A store left by the old non-atomic chain: v1's ALTERs and v2's ledger
    # committed while user_version is still 1.
    db = tmp_path / "v1-half-migrated.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE ledger (
                id TEXT PRIMARY KEY, history_id TEXT NOT NULL, printer_id TEXT,
                spool_id INTEGER, grams REAL NOT NULL, mm REAL NOT NULL, created_at INTEGER,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                sent_at INTEGER, next_try_at INTEGER, location TEXT, note TEXT
            );
            INSERT INTO meta(key, value) VALUES ('history_imported', '1');
            INSERT INTO prints(id, data) VALUES ('a', '{"id": "a", "printer_id": "p1"}');
            """
        )
        conn.execute("PRAGMA user_version=1")
        conn.commit()

    history = _for(db, tmp_path).load_history()

    assert history == [{"id": "a", "printer_id": "p1"}]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert conn.execute("SELECT printer_id, state FROM prints").fetchone() == ("p1", "finished")


def test_a_foreign_version_0_store_is_refused(tmp_path):
    db = tmp_path / "foreign.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE prints (id TEXT, other TEXT)")
        conn.execute("PRAGMA user_version=0")
        conn.commit()
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]

    with pytest.raises(RuntimeError, match="not a Spooler database"):
        _for(db, tmp_path).load_history()

    assert not Path(str(db) + "-wal").exists()
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == journal_mode
        columns = [row[1] for row in conn.execute("PRAGMA table_info(prints)")]
        assert columns == ["id", "other"]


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

    history = _for(db, tmp_path).load_history()

    assert history == [{"id": "a", "printer_id": "p1"}]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert conn.execute("SELECT printer_id, state FROM prints").fetchone() == ("p1", "finished")


# ── the ledger ──────────────────────────────────────────────────────────────

def test_ledger_entries_live_in_the_store():
    assert ledger.add("h" * 32, "p1", 7, 12.5, 400.0, job_id="job-1",
                      location="Workshop", note="first")
    assert not ledger.add("h" * 32, "p1", 7, 99.0, 999.0)     # same print + spool: no second entry
    entry = ledger.get("h" * 32 + ":7")
    assert entry["printer_id"] == "p1" and entry["spool_id"] == 7
    assert entry["job_id"] == "job-1"
    assert entry["grams"] == 12.5 and entry["mm"] == 400.0
    assert entry["status"] == "pending" and entry["location"] == "Workshop" and entry["note"] == "first"
    assert ledger.all_entries() == [entry]
    assert not (persistence.DATA_DIR / "spoolman_ledger.json").exists()


def test_ledger_entries_join_their_queue_job():
    ledger.add("a" * 32, "p1", 7, 1.0, 30.0, job_id="job-1")
    ledger.add("b" * 32, "p1", 8, 2.0, 60.0, job_id="job-1")
    ledger.add("c" * 32, "p1", 9, 3.0, 90.0, job_id="job-2")

    assert [e["id"] for e in ledger.for_job("job-1")] == ["a" * 32 + ":7", "b" * 32 + ":8"]
    assert [e["id"] for e in ledger.for_job("job-2")] == ["c" * 32 + ":9"]
    assert ledger.for_job("no-such-job") == []


def test_append_history_writes_the_deduction_with_the_entry():
    print_id = "p" * 32
    deduction = ledger.new_entry(print_id, "p1", 7, 12.5, 400.0)
    entry = {"id": print_id, "printer_id": "p1", "filename": "box.gcode",
             "spools": [{"id": 7, "g": 12.5}]}

    persistence.append_history(entry, [deduction])

    assert persistence.load_history()[0]["spools"] == [{"id": 7, "g": 12.5}]
    assert persistence.load_history()[0]["revision"] == 0
    assert [e["id"] for e in ledger.all_entries()] == [print_id + ":7"]


def test_attaching_to_a_missing_print_still_records_the_deduction():
    print_id = "p" * 32
    deduction = ledger.new_entry(print_id, "p1", 7, 12.5, 400.0)

    assert persistence.attach_deductions(print_id, [{"id": 7, "g": 12.5}], [deduction]) is False
    assert ledger.get(print_id + ":7")["status"] == "pending"
    assert ledger.get(print_id + ":7")["grams"] == 12.5


def test_attach_deductions_updates_the_entry_and_the_ledger_together():
    print_id = "p" * 32
    persistence.append_history({"id": print_id, "printer_id": "p1", "filename": "box.gcode"})
    deduction = ledger.new_entry(print_id, "p1", 7, 12.5, 400.0)

    assert persistence.attach_deductions(print_id, [{"id": 7, "g": 12.5}], [deduction])

    assert persistence.load_history()[0]["spools"] == [{"id": 7, "g": 12.5}]
    assert persistence.load_history()[0]["revision"] == 1
    assert ledger.get(print_id + ":7")["status"] == "pending"


def test_attach_deductions_never_overwrites_non_empty_spools():
    print_id = "p" * 32
    persistence.append_history({"id": print_id, "printer_id": "p1", "filename": "box.gcode",
                                "spools": [{"id": 7, "g": 12.5}]})

    assert persistence.attach_deductions(print_id, [], [])

    assert persistence.load_history()[0]["spools"] == [{"id": 7, "g": 12.5}]


def test_reappending_a_print_refreshes_deduction_amounts_without_resetting_its_state():
    print_id = "p" * 32
    persistence.append_history(
        {"id": print_id, "printer_id": "p1", "filename": "box.gcode"},
        [ledger.new_entry(print_id, "p1", 7, 10.0, 320.0, job_id="old-job",
                          location="Old", note="old")])
    failed = ledger.get(print_id + ":7")
    failed.update({"status": "failed", "attempts": 2, "next_try_at": 999})
    persistence.save_ledger_entry(failed)

    persistence.append_history(
        {"id": print_id, "printer_id": "p1", "filename": "box.gcode"},
        [ledger.new_entry(print_id, "p1", 7, 16.0, 512.0, job_id="job-2",
                          location="Bench", note="new")])

    stored = ledger.get(print_id + ":7")
    assert stored["grams"] == 16.0 and stored["mm"] == 512.0
    assert stored["status"] == "failed" and stored["attempts"] == 2 and stored["next_try_at"] == 999
    assert (stored["job_id"], stored["location"], stored["note"]) == ("job-2", "Bench", "new")


@pytest.mark.parametrize("status", ["sent", "sending"])
def test_reappending_does_not_change_the_amount_of_a_sent_or_sending_deduction(status):
    print_id = "p" * 32
    persistence.append_history(
        {"id": print_id, "printer_id": "p1", "filename": "box.gcode"},
        [ledger.new_entry(print_id, "p1", 7, 20.0, 640.0)])
    row = ledger.get(print_id + ":7")
    row.update({"status": status, "attempts": 1, "sent_at": 1234})
    persistence.save_ledger_entry(row)

    persistence.append_history(
        {"id": print_id, "printer_id": "p1", "filename": "box.gcode"},
        [ledger.new_entry(print_id, "p1", 7, 35.0, 1120.0)])

    stored = ledger.get(print_id + ":7")
    assert stored["grams"] == 20.0 and stored["mm"] == 640.0
    assert stored["status"] == status and stored["attempts"] == 1 and stored["sent_at"] == 1234


def test_a_retry_cannot_resurrect_a_trimmed_print_and_evict_a_newer_one(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    a, b, c = "a" * 32, "b" * 32, "c" * 32
    persistence.append_history({"id": a, "filename": "a.gcode",
                                "timestamp": "2026-10-01T09:00:00"},
                               [ledger.new_entry(a, "p1", 7, 10.0, 320.0)])
    persistence.append_history({"id": b, "filename": "b.gcode",
                                "timestamp": "2026-10-06T09:00:00"})
    persistence.get_store().append_history({"id": c, "filename": "c.gcode",
                                            "timestamp": "2026-10-07T09:00:00"})
    assert [e["filename"] for e in persistence.load_history()] == ["b.gcode", "c.gcode"]
    assert ledger.get(a + ":7") is not None

    persistence.get_store().append_history(
        {"id": a, "filename": "a.gcode", "timestamp": "2026-10-01T09:00:00"},
        [ledger.new_entry(a, "p1", 7, 15.0, 480.0)])

    assert [e["filename"] for e in persistence.load_history()] == ["b.gcode", "c.gcode"]
    assert ledger.get(a + ":7")["grams"] == 15.0 and ledger.get(a + ":7")["mm"] == 480.0


def test_a_backdated_reappend_does_not_evict_a_newer_print_without_ledger_rows(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 2)
    a, b, c = "a" * 32, "b" * 32, "c" * 32
    persistence.append_history({"id": b, "filename": "b.gcode",
                                "timestamp": "2026-10-06T09:00:00"})
    persistence.append_history({"id": c, "filename": "c.gcode",
                                "timestamp": "2026-10-07T09:00:00"})

    persistence.get_store().append_history({"id": a, "filename": "a.gcode",
                                            "timestamp": "2026-10-01T09:00:00"})

    assert [e["filename"] for e in persistence.load_history()] == ["b.gcode", "c.gcode"]


def test_a_version_2_store_gains_the_ledger_table(tmp_path):
    db = tmp_path / "v2.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta(key, value) VALUES ('history_imported', '1');
            """
        )
        conn.execute("PRAGMA user_version=2")
        conn.commit()

    entry = ledger.new_entry("h" * 32, "p1", 7, 1.0, 30.0)
    ledger_db = _for(db, tmp_path)
    assert ledger_db.add_ledger_entry(entry)

    assert ledger_db.get_ledger(entry["id"])["spool_id"] == 7
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


def test_a_version_4_store_gains_the_ledger_job_id(tmp_path):
    db = tmp_path / "v4.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                ended_at REAL,
                result TEXT,
                filename TEXT,
                reference TEXT,
                material TEXT,
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE ledger (
                id TEXT PRIMARY KEY, history_id TEXT NOT NULL, printer_id TEXT,
                spool_id INTEGER, grams REAL NOT NULL, mm REAL NOT NULL, created_at INTEGER,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                sent_at INTEGER, next_try_at INTEGER, location TEXT, note TEXT
            );
            INSERT INTO prints(id, printer_id, state, data)
                VALUES ('h', 'p1', 'finished', '{"id": "h", "queue_job_id": "job-1"}');
            INSERT INTO ledger(id, history_id, printer_id, spool_id, grams, mm, status)
                VALUES ('h:1', 'h', 'p1', 1, 5.0, 100.0, 'pending');
            INSERT INTO ledger(id, history_id, printer_id, spool_id, grams, mm, status)
                VALUES ('gone:1', 'gone', 'p1', 2, 2.0, 50.0, 'pending');
            """
        )
        conn.execute("PRAGMA user_version=4")
        conn.commit()

    s = _for(db, tmp_path)
    assert [e["id"] for e in s.load_history()] == ["h"]
    entries = {e["id"]: e for e in s.all_ledger()}

    with sqlite3.connect(tmp_path / "v4.db") as conn:
        assert "job_id" in {row[1] for row in conn.execute("PRAGMA table_info(ledger)")}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    assert entries["h:1"]["job_id"] == "job-1"        # backfilled from the history row
    assert entries["gone:1"]["job_id"] is None        # its history row is gone


def test_a_v4_store_without_a_ledger_table_is_refused(tmp_path):
    db = tmp_path / "v4-no-ledger.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        conn.execute("PRAGMA user_version=4")
        conn.commit()

    with pytest.raises(RuntimeError, match="no ledger table"):
        _for(db, tmp_path).load_history()


def test_a_v5_ledger_gains_the_partial_deduction_columns(tmp_path):
    db = tmp_path / "v5.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE prints (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                printer_id TEXT,
                state TEXT NOT NULL DEFAULT 'finished',
                ended_at REAL, result TEXT, filename TEXT, reference TEXT, material TEXT,
                data TEXT NOT NULL
            );
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE ledger (
                id TEXT PRIMARY KEY, history_id TEXT NOT NULL, job_id TEXT, printer_id TEXT,
                spool_id INTEGER, grams REAL NOT NULL, mm REAL NOT NULL, created_at INTEGER,
                status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                sent_at INTEGER, next_try_at INTEGER, location TEXT, note TEXT
            );
            INSERT INTO ledger (id, history_id, spool_id, grams, mm, status)
                VALUES ('h1:7', 'h1', 7, 12.5, 400.0, 'sent');
            """
        )
        conn.execute("PRAGMA user_version=5")
        conn.commit()

    store_ = _for(db, tmp_path)
    old = store_.get_ledger("h1:7")
    assert old["check"] is None and old["moved_to"] is None and "part" not in old
    assert store_.add_ledger_entry({"id": "h1:7:1", "history_id": "h1", "spool_id": 7, "grams": 10.0,
                                    "mm": 330.0, "status": "pending", "part": 1})
    assert store_.get_ledger("h1:7:1")["part"] == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION == 6


def test_a_moved_part_is_written_together_with_the_part_it_replaces(monkeypatch):
    import ledger_store
    old = {"id": "h1:7:1", "history_id": "h1", "spool_id": 7, "grams": 10.0, "mm": 330.0,
           "status": "pending", "part": 1, "next_try_at": 0}
    assert ledger.add("h1", "p1", 7, 10.0, 330.0, part=1)
    moved = {**old, "id": "h1:7:1>8", "spool_id": 8}
    discarded = {**ledger.get("h1:7:1"), "status": "discarded", "next_try_at": None, "moved_to": 8}

    def fail(conn, entry):
        raise sqlite3.OperationalError("disk I/O error")         # Spooler stops between the two
    monkeypatch.setattr(ledger_store, "insert", fail)
    with pytest.raises(sqlite3.OperationalError):
        persistence.replace_ledger_entry(discarded, moved)
    assert ledger.get("h1:7:1")["status"] == "pending"           # the old part is not lost
    monkeypatch.undo()
    persistence.replace_ledger_entry(discarded, moved)
    assert ledger.get("h1:7:1")["status"] == "discarded" and ledger.get("h1:7:1>8")["spool_id"] == 8


def test_legacy_ledger_json_is_imported_once_and_left_alone():
    old = {"id": "h" * 32 + ":7", "history_id": "h" * 32, "printer_id": "p1", "spool_id": 7,
           "grams": 12.5, "mm": 400.0, "created_at": 1000, "status": "pending", "attempts": 0,
           "last_error": None, "sent_at": None, "next_try_at": 0, "location": "Workshop",
           "note": None}
    persistence.LEDGER_FILE.write_text(json.dumps([old]))
    before = persistence.LEDGER_FILE.read_text()

    assert ledger.all_entries() == [{**old, "job_id": None, "check": None, "moved_to": None}]
    assert persistence.get_store().import_ledger() == 0
    assert persistence.LEDGER_FILE.read_text() == before

    persistence.LEDGER_FILE.write_text("[]")
    assert ledger.all_entries() == [{**old, "job_id": None, "check": None, "moved_to": None}]


def test_updating_a_ledger_entry_keeps_its_place():
    first = "a" * 32
    second = "b" * 32
    ledger.add(first, "p1", 7, 1.0, 30.0)
    ledger.add(second, "p1", 7, 2.0, 60.0)
    ledger.mark_sending(first + ":7")
    ledger.mark_failed(first + ":7", "no", retry=False)
    assert [e["id"] for e in ledger.all_entries()] == [first + ":7", second + ":7"]


# ── backups and the filesystem ──────────────────────────────────────────────

def test_filesystem_type_picks_the_longest_mount(tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/sda1 / ext4 rw,relatime 0 0\n"
        "server:/export /mnt/nas nfs4 rw,relatime 0 0\n"
        "server:/export/spooler /mnt/nas/spooler cifs rw 0 0\n"
    )
    assert store.filesystem_type(tmp_path, mounts) == "ext4"
    assert store.filesystem_type(Path("/mnt/nas/spooler/x"), mounts) == "cifs"
    assert store.filesystem_type(Path("/mnt/nas/other"), mounts) == "nfs4"
    assert store.network_filesystem(Path("/mnt/nas/spooler/x"), mounts) == "cifs"
    assert store.network_filesystem(tmp_path, mounts) is None


def test_filesystem_type_is_none_without_proc(tmp_path):
    assert store.filesystem_type(tmp_path, tmp_path / "missing") is None


def test_macos_mounts_pick_the_longest_mount():
    output = (
        "/dev/disk3s1 on / (apfs, local, journaled)\n"
        "server:/export on /Volumes/nas (nfs, nodev)\n"
        "//sam@server/share on /Volumes/My Share (smbfs, nodev, nosuid)\n"
        "map auto_home on /System/Volumes/Data/home (autofs, automounted)\n"
    )

    assert store._macos_filesystem_type(Path("/Users/sam"), output) == "apfs"
    assert store._macos_filesystem_type(Path("/Volumes/nas/projects/x"), output) == "nfs"
    assert store._macos_filesystem_type(Path("/Volumes/My Share/x.gcode"), output) == "smbfs"
    assert store._macos_filesystem_type(Path("/nfs-only/x"), "server:/x on /nfs-only (nfs)\n") == "nfs"
    assert store._macos_filesystem_type(Path("/nowhere"), "") is None


def test_windows_drive_types_map_remote_and_local():
    assert store._windows_filesystem_type(Path("C:/data"), lambda root: 3) == "local"
    assert store._windows_filesystem_type(Path("E:/usb"), lambda root: 2) == "local"
    assert store._windows_filesystem_type(Path("Z:/share"), lambda root: 4) == "remote"
    assert store._windows_filesystem_type(Path(r"\\server\share\data"), lambda root: 0) == "remote"
    assert store._windows_filesystem_type(Path("Q:/gone"), lambda root: 1) is None


def test_network_filesystems_include_the_platform_names():
    assert {"remote", "afpfs", "webdav"} <= store.NETWORK_FILESYSTEMS


def test_filesystem_type_uses_the_platform_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(store.sys, "platform", "darwin")
    monkeypatch.setattr(store, "_macos_filesystem_type", lambda path: "smbfs")
    assert store.filesystem_type(tmp_path) == "smbfs"
    assert store.network_filesystem(tmp_path) == "smbfs"

    monkeypatch.setattr(store.sys, "platform", "win32")
    monkeypatch.setattr(store, "_windows_filesystem_type", lambda path: "remote")
    assert store.filesystem_type(tmp_path) == "remote"


def test_backup_to_makes_one_clean_copy(tmp_path):
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode", "printer_id": "p1"})
    ledger.add("a" * 32, "p1", 7, 1.0, 30.0)
    _save_running("p1", _acct("r" * 32))
    copy = tmp_path / "copy.db"

    store.backup_to(persistence.STORE_FILE, copy)

    assert copy.exists() and not Path(str(copy) + "-wal").exists()
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT COUNT(*) FROM prints WHERE state = 'running'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == 1


def test_after_restore_drops_the_running_print():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    _save_running("p1", _acct("r" * 32))

    store.after_restore(persistence.STORE_FILE)

    assert persistence.load_history()[0]["id"] == "a" * 32
    assert persistence.get_store().load_running("p1") is None
