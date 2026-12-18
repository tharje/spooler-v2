"""The one printer-visibility rule, for Python filtering and SQL."""

import pytest

from visibility import ALL_PRINTERS, PrinterScope, clean_printers


def test_unrestricted_scope_allows_every_printer_and_builds_no_sql():
    scope = PrinterScope.from_value(ALL_PRINTERS)
    assert scope.unrestricted and scope.allows("p1") and scope.allows(None)
    assert scope.sql_clause() == ("", [])


def test_restricted_scope_keeps_entries_without_a_printer_id():
    scope = PrinterScope(frozenset({"p1"}))
    assert scope.allows("p1") and scope.allows(None) and scope.allows("")
    assert not scope.allows("p2")
    clause, args = scope.sql_clause()
    assert "IS NULL" in clause and "= ''" in clause and args == ["p1"]


def test_an_empty_scope_only_allows_entries_without_a_printer_id():
    scope = PrinterScope(frozenset())
    assert scope.allows(None) and scope.allows("") and not scope.allows("p1")
    clause, args = scope.sql_clause()
    assert "IN" not in clause and args == []


def test_clean_printers_is_the_one_normaliser():
    assert clean_printers(None) == ALL_PRINTERS
    assert clean_printers("*") == ALL_PRINTERS
    assert clean_printers(["p1", 2]) == ["p1", "2"]
    with pytest.raises(ValueError):
        clean_printers(42)


def test_store_query_keeps_a_falsy_printer_id_visible():
    import persistence
    persistence.append_history({"id": "1" * 32, "printer_id": "p1", "filename": "mine.gcode",
                                "timestamp": "2026-10-05T09:00:00"})
    persistence.append_history({"id": "2" * 32, "printer_id": "p2", "filename": "theirs.gcode",
                                "timestamp": "2026-10-05T09:01:00"})
    persistence.append_history({"id": "3" * 32, "printer_id": "", "filename": "legacy.gcode",
                                "timestamp": "2026-10-05T09:02:00"})

    rows = persistence.query_history(printer_ids={"p1"})
    assert [e["id"] for e in rows] == ["1" * 32, "3" * 32]
