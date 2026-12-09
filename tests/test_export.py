"""Exporting the history as the 2.x history.json: the documented downgrade path."""

import json

import export
import persistence


def _seed():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode", "printer_id": "p1"})
    persistence.append_history({"id": "b" * 32, "filename": "b.gcode", "printer_id": "p1"})


def test_the_export_is_the_same_json_the_old_file_had():
    _seed()
    text = export.history_json()
    assert json.loads(text) == persistence.load_history()
    assert text == json.dumps(persistence.load_history(), indent=2)


def test_cli_writes_the_file(tmp_path):
    _seed()
    out = tmp_path / "history.json"
    assert export.export_history(["server.py", "--export-history", str(out)]) == 0
    assert json.loads(out.read_text()) == persistence.load_history()


def test_cli_prints_to_stdout_without_a_file(capsys):
    _seed()
    assert export.export_history(["server.py", "--export-history"]) == 0
    assert json.loads(capsys.readouterr().out) == persistence.load_history()


def test_cli_refuses_a_missing_folder(tmp_path, capsys):
    _seed()
    out = tmp_path / "missing" / "history.json"
    assert export.export_history(["server.py", "--export-history", str(out)]) == 1
    assert "does not exist" in capsys.readouterr().err
    assert not out.exists()
