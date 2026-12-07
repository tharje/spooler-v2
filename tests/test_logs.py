"""Logging setup: level, format and where the records go."""

import logging

import logs


def test_level_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "warning")
    logs.setup()
    assert logging.getLogger().level == logging.WARNING


def test_an_unknown_level_falls_back_to_info(monkeypatch):
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "chatty")
    logs.setup()
    assert logging.getLogger().level == logging.INFO


def test_the_pre_logging_debug_switch_still_means_debug(monkeypatch):
    """Deployments set DEBUG=1 before this refactor; it must keep working as a
    shorthand, but the new variable wins when both are set."""
    monkeypatch.delenv("SPOOLER_LOG_LEVEL", raising=False)
    monkeypatch.setenv("DEBUG", "1")
    logs.setup()
    assert logging.getLogger().level == logging.DEBUG

    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "WARNING")
    logs.setup()
    assert logging.getLogger().level == logging.WARNING


def test_lines_reach_the_stream_stdout_points_at(monkeypatch, capsys):
    """A container supervisor and pytest both replace sys.stdout; the handler
    resolves it per record instead of binding the one alive at setup."""
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "INFO")
    logs.setup()
    logging.getLogger("spooler.test").info("[Test] hello")
    assert "[Test] hello" in capsys.readouterr().out


def test_debug_lines_stay_quiet_at_info(monkeypatch, capsys):
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "INFO")
    logs.setup()
    logging.getLogger("spooler.test").debug("[Test] not now")
    assert "not now" not in capsys.readouterr().out


def test_the_format_can_be_overridden(monkeypatch, capsys):
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "INFO")
    monkeypatch.setenv("SPOOLER_LOG_FORMAT", "%(name)s|%(message)s")
    logs.setup()
    logging.getLogger("spooler.test").info("plain")
    assert "spooler.test|plain" in capsys.readouterr().out


def test_setup_replaces_only_its_own_handler(monkeypatch):
    """The test harness and deployments may add handlers of their own; a
    re-setup must not remove them (pytest's capture handler lives there)."""
    marker = logging.NullHandler()
    root = logging.getLogger()
    root.addHandler(marker)
    try:
        logs.setup()
        logs.setup()
        assert marker in root.handlers
        assert len([h for h in root.handlers if getattr(h, "_spooler_handler", False)]) == 1
    finally:
        root.removeHandler(marker)


def test_reset_removes_the_console_handler(monkeypatch):
    logs.setup()
    logs.reset()
    assert not [h for h in logging.getLogger().handlers
                if getattr(h, "_spooler_handler", False)]


def test_log_lines_reach_the_bug_report_buffer(monkeypatch, capsys):
    """The "Report problem" button shows recent log lines; the console handler
    writes through the stream diagnostics wraps, so logging output is in them."""
    import sys

    import diagnostics

    original = sys.stdout
    diagnostics.install_log_capture()
    try:
        monkeypatch.setenv("SPOOLER_LOG_LEVEL", "INFO")
        logs.setup()
        logging.getLogger("spooler.test").info("[Test] in the report")
        lines = diagnostics.recent_log_lines()
    finally:
        sys.stdout = original
    assert any("in the report" in line for line in lines)


def test_third_party_loggers_cannot_leak_urls_or_flood(monkeypatch):
    """urllib3 logs the full request URL at DEBUG; for Web Push that URL is the
    subscription (a secret). asyncio and websockets are noisy at DEBUG."""
    monkeypatch.setenv("SPOOLER_LOG_LEVEL", "DEBUG")
    logs.setup()
    for name in ("urllib3", "websockets"):
        assert logging.getLogger(name).level >= logging.WARNING, name
    assert logging.getLogger("asyncio").level >= logging.INFO
