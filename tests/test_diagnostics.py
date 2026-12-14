import sys
from pathlib import Path

import diagnostics
import features
import state
from printers.cc2 import CC2Connection


def _printer():
    p = CC2Connection("pid", "192.0.2.10", "My Secret Printer", mainboard_id="F013B3B8WZZ9K11",
                      access_code="hunter2code")
    p.attrs = {"Model": "Centauri Carbon 2", "FirmwareVersion": "1.2.3",
               "Hostname": "elegoo-abcd", "MainboardID": "F013B3B8WZZ9K11"}
    p.status = {"note": "talks to 192.0.2.10 as hunter2code", "mac": "aa:bb:cc:dd:ee:ff"}
    return p


def test_redact_patterns():
    out = diagnostics.redact("ip 10.0.0.5 mac aa:bb:cc:dd:ee:ff tok abcdefghijklmnopqrstuvwxyz0123 "
                             'password="s3cret" cookie: abc', [])
    assert "10.0.0.5" not in out and "aa:bb" not in out and "abcdefghijklmnopqrstuvwxyz0123" not in out
    assert "s3cret" not in out and "cookie: <redacted>" in out


def test_report_has_no_known_secrets(monkeypatch):
    monkeypatch.setattr(state, "printers", {"pid": _printer()})
    diagnostics._buffer.clear()
    diagnostics._buffer.append("12:00:00 [Printer My Secret Printer] connected to 192.0.2.10 code hunter2code SN F013B3B8WZZ9K11")
    report = diagnostics.build_report()
    for secret in ("192.0.2.10", "hunter2code", "My Secret Printer", "F013B3B8WZZ9K11",
                   "elegoo-abcd", "aa:bb:cc:dd:ee:ff"):
        assert secret not in report
    assert "Centauri Carbon 2" in report and "1.2.3" in report and "Spooler version" in report


def test_log_capture_keeps_lines_and_passes_through(capsys):
    diagnostics._buffer.clear()
    real = sys.stdout
    try:
        sys.stdout = diagnostics._Tee(real)
        print("hello")
        print("part", end="")
        print("ial")
    finally:
        sys.stdout = real
    lines = diagnostics.recent_log_lines()
    assert lines[0].endswith("hello") and lines[1].endswith("partial")


def test_feature_registered_and_endpoint_gated():
    import http_handler
    assert features.FEATURES["report_problem"].default is True
    assert http_handler.SPHandler._handle_diagnostics._feature_gate == "report_problem"


def test_report_names_a_network_data_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: "nfs4")
    assert "Data store filesystem: nfs4 (NETWORK" in diagnostics.build_report()

    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: "ext4")
    assert "Data store filesystem: ext4" in diagnostics.build_report()


def test_report_says_when_filesystem_detection_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: None)

    report = diagnostics.build_report()

    assert ("Data store filesystem: unknown "
            "(filesystem detection is not available on this platform)") in report


def test_the_log_tee_is_omitted_on_request(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    diagnostics._buffer.clear()
    diagnostics._buffer.append("12:00:00 printing secret-part.gcode now")

    without = diagnostics.build_report(include_logs=False)

    assert "secret-part.gcode" not in without
    assert "log lines omitted" in without
    assert "secret-part.gcode" in diagnostics.build_report()      # default keeps the tee


def test_the_report_lists_plugin_status(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    status = {
        "plugins": [
            {"id": "print-log", "directory": "print-log", "name": "Print log",
             "version": "1.0.0", "api_version": 1, "state": "started", "error": None,
             "suspended_reason": None},
            {"id": "broken", "directory": "broken", "name": "Broken", "version": "0.1",
             "api_version": 1, "state": "disabled", "error": "RuntimeError: nope",
             "suspended_reason": None},
        ],
        "refused": [{"id": None, "directory": "half", "state": "refused",
                     "error": "half/plugin.toml has no 'name'"}],
    }

    report = diagnostics.build_report(plugins=status)

    assert "== Plugins ==" in report
    assert '"state": "disabled"' in report and "RuntimeError: nope" in report
    assert "half/plugin.toml" in report


def test_plugin_status_is_redacted(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    status = {"plugins": [{"id": "x", "state": "failed",
                           "error": "connect to 10.0.0.5 failed"}],
              "refused": []}

    report = diagnostics.build_report(plugins=status)

    assert "10.0.0.5" not in report and "<ip>" in report


def test_a_home_or_data_path_is_redacted(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)

    out = diagnostics.redact(f"{Path.home()}/notes.gcode {tmp_path}/secret.db", [])

    assert str(Path.home()) not in out and str(tmp_path) not in out
    assert "<home>" in out and "<data>" in out
