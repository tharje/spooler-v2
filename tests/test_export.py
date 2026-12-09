"""Exporting the history as the 2.x history.json: the documented downgrade path."""

import json

import export
import persistence

ENTRY = {
    "id": "a" * 32,
    "timestamp": "2026-12-09T10:00:00",
    "printer_id": "p1",
    "printer_name": "Workshop",
    "filename": "a.gcode",
    "filament_mm": 120.0,
    "filament_g": 0.4,
    "print_time_s": 60,
    "end_state": "complete",
    "revision": 0,
}


def _seed():
    persistence.append_history(dict(ENTRY))
    persistence.append_history({"id": "b" * 32, "filename": "b.gcode", "printer_id": "p1"})


def test_the_export_is_plain_history_json():
    """The contract is the 2.x file: a JSON list of print dicts, oldest first."""
    _seed()
    exported = json.loads(export.history_json())
    assert exported[0] == ENTRY
    assert [e["id"] for e in exported] == ["a" * 32, "b" * 32]
    assert "seq" not in exported[0] and "state" not in exported[0]


def test_cli_writes_the_file():
    _seed()
    out = persistence.DATA_DIR / "history.json"
    assert export.export_history([str(out)]) == 0
    assert json.loads(out.read_text()) == json.loads(export.history_json())
    assert out.stat().st_mode & 0o077 == 0          # owner only, like the other data files


def test_cli_prints_to_stdout_without_a_file(capsys):
    _seed()
    assert export.export_history([]) == 0
    output = capsys.readouterr().out
    # Log lines can share stdout (and may contain "["), so start at the JSON list.
    assert json.loads(output[output.index("[\n"):])[0]["id"] == "a" * 32


def test_cli_refuses_a_missing_folder(tmp_path, capsys):
    _seed()
    out = tmp_path / "missing" / "history.json"
    assert export.export_history([str(out)]) == 1
    assert "does not exist" in capsys.readouterr().err
    assert not out.exists()
